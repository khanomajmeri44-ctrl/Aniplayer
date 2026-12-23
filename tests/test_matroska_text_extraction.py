"""Full subtitle extraction must skip AV payload, preserve time, and release I/O."""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest
from ab_monitor.matroska_text import extract_matroska_text
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.playback.subtitle_rules import ass_to_vtt, srt_to_vtt


def element(identifier: int, value: bytes) -> bytes:
    tag = identifier.to_bytes((identifier.bit_length() + 7) // 8, 'big')
    width = next(n for n in range(1, 9) if len(value) < (1 << (7 * n)) - 1)
    return tag + ((1 << (7 * width)) | len(value)).to_bytes(width, 'big') + value


def integer(identifier: int, value: int) -> bytes:
    return element(identifier, value.to_bytes(max(1, (value.bit_length() + 7) // 8), 'big'))


def track(number: int, kind: int, codec: bytes, extra: bytes = b'') -> bytes:
    return element(0xAE, integer(0xD7, number) + integer(0x83, kind) + element(0x86, codec) + extra)


def block(number: int, timestamp: int, payload: bytes, duration: int) -> bytes:
    data = bytes([0x80 | number]) + timestamp.to_bytes(2, 'big', signed=True) + b'\x00' + payload
    return element(0xA0, element(0xA1, data) + integer(0x9B, duration))


def fixture(*, extra: bytes = b'', payload: bytes = b'\xe7\xae\x80\xe4\xb8\xad',
            video_bytes: int = 8 * 1024 * 1024) -> bytes:
    header = element(0x1A45DFA3, element(0x4282, b'matroska'))
    tracks = element(0x1654AE6B, track(1, 1, b'V_MPEG4/ISO/AVC') + track(2, 17, b'S_TEXT/UTF8', extra))
    video = element(0xA3, b'\x81\x00\x00\x80' + b'v' * video_bytes)
    first = element(0x1F43B675, integer(0xE7, 0) + video + block(2, 125, payload, 700))
    # Negative relative time and a later cluster exercise absolute coordinates.
    later = element(0x1F43B675, integer(0xE7, 600_000) + block(2, -125, b'later', 2250))
    return header + element(0x18538067, element(0x1549A966, integer(0x2AD7B1, 1_000_000)) + tracks + first + later)


def test_guard_reads_complete_subtitle_without_reading_video_or_launching_ffmpeg(tmp_path, monkeypatch):
    source = tmp_path / 'sparse.mkv'
    source.write_bytes(fixture())
    reads = []
    original = Path.open

    class Reader:
        def __init__(self, value):
            self.value = value
        def read(self, size=-1):
            data = self.value.read(size)
            reads.append(len(data))
            return data
        def __getattr__(self, name):
            return getattr(self.value, name)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.value.close()

    def open_source(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        return Reader(value) if path == source else value

    def forbidden(*args, **kwargs):
        raise AssertionError('supported text MKV must not launch whole-file FFmpeg')

    monkeypatch.setattr(Path, 'open', open_source)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    result = None
    error = None
    try:
        result = MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unavailable', timeout=3)
    except Exception as caught:
        error = caught
    assert error is None, repr(error)
    assert result is not None and result.returncode == 0
    text = srt_to_vtt(result.stdout.decode())
    assert '简中' in text and '00:00:00.125 --> 00:00:00.825' in text
    assert '00:09:59.875 --> 00:10:02.125' in text and 'later' in text
    assert sum(reads) < 64 * 1024


def make_multitrack_source(tmp_path, format):
    ffmpeg = shutil.which('ffmpeg')
    assert ffmpeg is not None, 'Real FFmpeg verification required for this module'
    selected = tmp_path / 'selected.srt'
    selected.write_text('1\n00:00:00,125 --> 00:00:02,830\n简中，first\nsecond line\n\n'
                        '2\n00:00:01,100 --> 00:00:03,850\n{\\an8}overlap\n\n'
                        '3\n00:00:11,250 --> 00:00:12,000\nlast cue\n', encoding='utf-8')
    other = tmp_path / 'other.srt'
    other.write_text('1\n00:00:00,000 --> 00:00:02,000\nwrong track\n')
    source = tmp_path / 'real.mkv'
    cmd = [ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=160x90:r=25:d=12',
           '-f', 'lavfi', '-i', 'sine=frequency=440:duration=12', '-i', str(other), '-i', str(selected),
           '-map', '0:v', '-map', '1:a', '-map', '2:s', '-map', '3:s', '-c:v', 'mpeg4', '-c:a', 'pcm_s16le',
           '-c:s', format, str(source)]
    subprocess.run(cmd, capture_output=True, check=True, timeout=30)
    return source, ffmpeg


@pytest.mark.parametrize('format', ['srt', 'ass'])
def test_real_multitrack_mkv_matches_ffmpeg_full_timeline(tmp_path, format):
    source, ffmpeg = make_multitrack_source(tmp_path, format)
    original = source.read_bytes()
    expected = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-i', str(source), '-map', '0:3',
                               '-c:s', 'copy', '-f', format, 'pipe:1'], capture_output=True, check=True, timeout=30).stdout
    value = extract_matroska_text(source, index=3, format=format, deadline=time.monotonic() + 10)
    assert value is not None, 'supported real Matroska file silently fell back'
    convert = ass_to_vtt if format == 'ass' else srt_to_vtt
    actual = convert(value.decode())
    assert actual == convert(expected.decode())
    assert '简中' in actual and 'last cue' in actual and 'wrong track' not in actual
    assert source.read_bytes() == original


@pytest.mark.parametrize('format', ['srt', 'ass'])
def test_runtime_native_extraction_cache_and_library_revocation(tmp_path, format, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.rules import video_cache_key
    from runtime_test_support import graph_for
    from test_media_library import root_values
    from test_metadata_callers import config_for

    source, _ = make_multitrack_source(tmp_path, format)
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    graph_for(runtime).settings.downloads_host = tmp_path / 'downloads'
    root = runtime.media_library.repository.create_root(root_values(tmp_path, name='Fixture'))
    stream = {'stream_index': 3, 'codec': format}
    def forbidden(*args, **kwargs):
        raise AssertionError('Supported native extraction and cached reads must not launch FFmpeg')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    try:
        text = runtime.subtitles.embedded_subtitle_vtt(source, stream)
        assert 'last cue' in text and 'wrong track' not in text and '简中' in text
        key = f'{video_cache_key(source)}:3:{format}:vtt-v4'
        assert runtime.repository.get_cache_entry('embedded_subtitle_vtt', key) is not None
        assert runtime.subtitles.embedded_subtitle_vtt(source, stream) == text
        runtime.media_library.repository.patch_root(root['id'], {'enabled': False})
        with pytest.raises(ValueError):
            runtime.subtitles.embedded_subtitle_vtt(source, stream)
    finally:
        runtime.close()


@pytest.mark.parametrize('damage', ['truncated', 'encodings', 'scale', 'codec', 'unknown_size'])
def test_unsupported_structure_never_returns_partial_subtitle(tmp_path, damage):
    source = tmp_path / 'unsupported.mkv'
    data = fixture(video_bytes=0, extra=element(0x6D80, b'') if damage == 'encodings' else b'')
    if damage == 'truncated':
        data = data[:-4]
    elif damage == 'scale':
        data = data.replace(b'\x0f\x42\x40', b'\x00\x03\xe8')
    elif damage == 'codec':
        data = data.replace(b'S_TEXT/UTF8', b'S_TEXT/FAIL')
    elif damage == 'unknown_size':
        data = data.replace(element(0xE7, b'\x00'), b'\xe7\xff', 1)
    source.write_bytes(data)
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2) is None


def test_cancellation_and_deadline_propagate_and_close_source(tmp_path, monkeypatch):
    source = tmp_path / 'cancel.mkv'
    source.write_bytes(fixture(video_bytes=0))
    original = Path.open
    handles = []

    def opened(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        handles.append(value)
        return value

    monkeypatch.setattr(Path, 'open', opened)
    class Cancelled(RuntimeError):
        pass
    def cancel():
        raise Cancelled('stop')
    with pytest.raises(Cancelled):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3, checkpoint=cancel)
    assert all(h.closed for h in handles)
    with pytest.raises(ValueError, match='超时'):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() - 1)
    assert all(h.closed for h in handles)


def test_read_error_is_not_swallowed_as_format_fallback(tmp_path, monkeypatch):
    source = tmp_path / 'denied.mkv'
    def denied(*args, **kwargs):
        raise PermissionError('read denied')
    monkeypatch.setattr(Path, 'open', denied)
    with pytest.raises(PermissionError):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 1)


def document(tracks: bytes, clusters: bytes) -> bytes:
    return element(0x1A45DFA3, element(0x4282, b'matroska')) + element(
        0x18538067, element(0x1549A966, integer(0x2AD7B1, 1_000_000))
        + element(0x1654AE6B, tracks) + clusters)


@pytest.mark.parametrize('preceding', [track(1, 1, b'S_TEXT/UTF8'), track(1, 1, b'')])
def test_skipped_ffmpeg_track_uses_real_fallback_without_selecting_wrong_subtitle(tmp_path, preceding):
    ffmpeg = shutil.which('ffmpeg')
    assert ffmpeg is not None
    source = tmp_path / 'ambiguous.mkv'
    source.write_bytes(document(preceding + track(2, 17, b'S_TEXT/UTF8') + track(3, 17, b'S_TEXT/UTF8'),
        element(0x1F43B675, integer(0xE7, 0) + block(2, 100, b'WRONG_TRACK', 2000)
                + block(3, 200, b'EXPECTED_TRACK', 2000))))
    expected = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-i', str(source), '-map', '0:1',
                               '-c:s', 'copy', '-f', 'srt', 'pipe:1'], capture_output=True, check=True, timeout=10)
    assert b'EXPECTED_TRACK' in expected.stdout and b'WRONG_TRACK' not in expected.stdout
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2) is None
    actual = MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg=ffmpeg, timeout=10)
    assert actual.returncode == 0 and actual.stdout == expected.stdout


@pytest.mark.parametrize('order', ['²', '9' * 5000], ids=['unicode', 'oversized'])
def test_non_ascii_or_unbounded_ass_order_falls_back(tmp_path, order):
    header = b'[Script Info]\nScriptType: v4.00+\n[V4+ Styles]\n'
    source = tmp_path / 'order.mkv'
    source.write_bytes(document(track(1, 1, b'V_MPEG4/ISO/AVC')
        + track(2, 17, b'S_TEXT/ASS', element(0x63A2, header)),
        element(0x1F43B675, integer(0xE7, 0)
                + block(2, 100, f'{order},0,Default,,0,0,0,,cue'.encode(), 2000))))
    assert extract_matroska_text(source, index=1, format='ass', deadline=time.monotonic() + 2) is None


def test_growing_source_cannot_publish_a_partial_complete_track(tmp_path):
    source = tmp_path / 'growing.mkv'
    tracks = track(1, 1, b'V_MPEG4/ISO/AVC') + track(2, 17, b'S_TEXT/UTF8')
    first = element(0x1F43B675, integer(0xE7, 0) + block(2, 100, b'FIRST_CUE', 2000))
    later = element(0x1F43B675, integer(0xE7, 10_000) + block(2, 100, b'LATER_CUE', 2000))
    source.write_bytes(document(tracks, first))
    changed = False
    def grow():
        nonlocal changed
        if not changed:
            changed = True
            source.write_bytes(document(tracks, first + later))
    with pytest.raises(OSError, match='changed'):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2, checkpoint=grow)
    complete = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2)
    assert complete is not None and b'FIRST_CUE' in complete and b'LATER_CUE' in complete


def test_guard_cancellation_does_not_cancel_shared_native_producer(tmp_path, monkeypatch):
    import threading

    import ab_monitor.media_storage as storage
    from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled

    source = tmp_path / 'shared.mkv'
    source.write_bytes(fixture(video_bytes=0))
    entered, release, cancel, joined = (threading.Event() for _ in range(4))
    native = storage.extract_matroska_text
    calls, values, errors = [], [], []
    def delayed(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return native(*args, **kwargs)
    monkeypatch.setattr(storage, 'extract_matroska_text', delayed)
    guard = MediaStorageGuard()
    def check():
        if cancel.is_set():
            raise ExecutionCanceled('caller canceled')
    def run(canceled):
        try:
            with external_execution(check if canceled else lambda: None):
                values.append(guard.run_subtitle(source, index=1, format='srt', ffmpeg='unused',
                    timeout=5, execution=ContextExternalExecution()))
        except Exception as error:
            errors.append(error)
    first, second = threading.Thread(target=run, args=(True,)), threading.Thread(target=run, args=(False,))
    first.start()
    try:
        assert entered.wait(2)
        # Observe the second caller entering the actual shared flight wait,
        # rather than merely reaching a checkpoint before selecting its flight.
        flight = guard._inflight[str(source)]
        wait = flight.done.wait
        def wait_for_flight(timeout=None):
            if threading.current_thread() is second:
                joined.set()
            return wait(timeout)
        monkeypatch.setattr(flight.done, 'wait', wait_for_flight)
        second.start()
        assert joined.wait(2)
        cancel.set()
        first.join(2)
        assert not first.is_alive() and len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not second.is_alive() and calls == [1] and len(values) == 1
    assert b'later' in values[0].stdout and not guard._inflight and not guard.check_blocked(source)

