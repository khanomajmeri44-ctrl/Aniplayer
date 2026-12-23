"""Slow real file reads must overlap without weakening complete-track ownership."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from ab_monitor.matroska_text import extract_matroska_text
from test_matroska_text_extraction import block, document, element, integer, make_multitrack_source, track


def source_with_clusters(tmp_path: Path, *, count: int = 12) -> Path:
    source = tmp_path / 'clusters.mkv'
    clusters = b''.join(element(0x1F43B675, integer(0xE7, i * 1000)
        + element(0xA3, b'\x81\x00\x00\x80' + b'v' * 8192)
        + block(2, 125, f'cue-{i}'.encode(), 700)) for i in range(count))
    source.write_bytes(document(track(1, 1, b'V_MPEG4/ISO/AVC')
        + track(2, 17, b'S_TEXT/UTF8'), clusters))
    return source


class DelayedReads:
    """Keep actual bytes/fds; inject only the storage wait at the I/O boundary."""
    def __init__(self, source: Path, monkeypatch):
        self.source, self.lock = source, threading.Lock()
        self.active = self.peak = 0
        self.handles = []
        self.all_entered = threading.Event()
        self.worker_entered = threading.Event()
        self.release_workers = threading.Event()
        self.block_workers = False
        self.fail_workers = False
        self.first_reads = set()
        original = Path.open
        owner = self

        class Observed:
            def __init__(self, handle):
                self.handle = handle
            def read(self, size=-1):
                with owner.lock:
                    owner.active += 1
                    owner.peak = max(owner.peak, owner.active)
                    if owner.active >= 4:
                        owner.all_entered.set()
                    first = threading.get_ident() not in owner.first_reads
                    owner.first_reads.add(threading.get_ident())
                try:
                    if threading.current_thread().name.startswith('mkv-subtitle'):
                        owner.worker_entered.set()
                        if owner.block_workers:
                            assert owner.release_workers.wait(3)
                        if owner.fail_workers:
                            raise OSError('storage disconnected')
                    if first:
                        owner.all_entered.wait(.25)
                    time.sleep(.001)
                    return self.handle.read(size)
                finally:
                    with owner.lock:
                        owner.active -= 1
            def __getattr__(self, name):
                return getattr(self.handle, name)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.handle.close()

        def opened(path, *args, **kwargs):
            handle = original(path, *args, **kwargs)
            if path != source:
                return handle
            self.handles.append(handle)
            return Observed(handle)
        monkeypatch.setattr(Path, 'open', opened)


def test_slow_reads_overlap_and_complete_cues_stay_in_source_order(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    expected = source.read_bytes()
    io = DelayedReads(source, monkeypatch)
    raw = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 5)
    assert raw is not None
    assert io.peak >= 2, 'All cluster I/O still waits on one serial reader'
    assert io.peak <= 4, 'A file created unbounded concurrent I/O'
    assert [line for line in raw.decode().splitlines() if line.startswith('cue-')] == [
        'cue-0', 'cue-1', 'cue-2', 'cue-3', 'cue-4', 'cue-5',
        'cue-6', 'cue-7', 'cue-8', 'cue-9', 'cue-10', 'cue-11']
    assert b'00:00:11,125 --> 00:00:11,825' in raw
    assert all(h.closed for h in io.handles) and io.active == 0
    assert source.read_bytes() == expected


def test_cancel_during_parallel_io_retains_handles_until_readers_finish(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    io.block_workers = True
    cancel = threading.Event()
    errors = []

    class Canceled(RuntimeError):
        pass
    def checkpoint():
        if cancel.is_set():
            raise Canceled('owner canceled')
    def extract():
        try:
            extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 5,
                                  checkpoint=checkpoint)
        except BaseException as error:
            errors.append(error)
    caller = threading.Thread(target=extract)
    caller.start()
    try:
        assert io.worker_entered.wait(1), 'Extraction never started parallel storage reads'
        cancel.set()
        caller.join(.15)
        assert caller.is_alive(), 'File ownership ended while a reader still holds its fd'
    finally:
        io.release_workers.set()
        caller.join(5)
    assert not caller.is_alive() and len(errors) == 1 and isinstance(errors[0], Canceled)
    assert all(h.closed for h in io.handles) and io.active == 0


def test_parallel_read_error_propagates_and_later_attempt_can_run(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    io.fail_workers = True
    with pytest.raises(OSError, match='storage disconnected'):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 5)
    assert all(h.closed for h in io.handles) and io.active == 0
    io.fail_workers = False
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 5)
    assert all(h.closed for h in io.handles)


def test_busy_reader_slots_use_serial_path_without_waiting_for_other_file(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    io.block_workers = True
    values, errors = [], []
    def extract():
        try:
            values.append(extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 5))
        except BaseException as error:
            errors.append(error)
    caller = threading.Thread(target=extract)
    caller.start()
    try:
        assert io.all_entered.wait(2), 'Expected bounded readers to enter actual I/O'
        # Direct extraction of another caller is safe here: the storage guard's
        # per-file flight is tested separately. All extra slots remain occupied.
        value = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2)
        assert value is not None and b'cue-11' in value
        assert caller.is_alive(), 'Busy readers were unexpectedly displaced'
    finally:
        io.release_workers.set()
        caller.join(5)
    assert not errors and values == [value]
    assert all(h.closed for h in io.handles) and io.active == 0


def test_parallel_deadline_keeps_storage_ownership_until_blocked_reads_end(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    io.block_workers = True
    errors = []
    deadline = time.monotonic() + .8
    def extract():
        try:
            extract_matroska_text(source, index=1, format='srt', deadline=deadline)
        except BaseException as error:
            errors.append(error)
    caller = threading.Thread(target=extract)
    caller.start()
    try:
        assert io.worker_entered.wait(1)
        while time.monotonic() < deadline + .05:
            time.sleep(.01)
        assert caller.is_alive() and any(not h.closed for h in io.handles)
    finally:
        io.release_workers.set()
        caller.join(5)
    assert len(errors) == 1 and isinstance(errors[0], ValueError) and '超时' in str(errors[0])
    assert all(h.closed for h in io.handles) and io.active == 0


def test_later_unsupported_cluster_discards_all_parallel_results(tmp_path):
    source = source_with_clusters(tmp_path)
    data = source.read_bytes()
    # Replace a complete duration field with a non-duration field of equal size.
    damaged = data.rsplit(integer(0x9B, 700), 1)
    assert len(damaged) == 2
    source.write_bytes(damaged[0] + integer(0x75, 700) + damaged[1])
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2) is None


def test_parallel_total_text_limit_applies_across_all_clusters(tmp_path, monkeypatch):
    import ab_monitor.matroska_text as demux
    source = tmp_path / 'limit.mkv'
    clusters = b''.join(element(0x1F43B675, integer(0xE7, i * 1000)
        + block(2, 125, b'c' * 80, 700)) for i in range(12))
    source.write_bytes(document(track(1, 1, b'V_MPEG4/ISO/AVC')
        + track(2, 17, b'S_TEXT/UTF8'), clusters))
    monkeypatch.setattr(demux, 'MAX_TEXT', 512)
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 2) is None


def test_worker_start_failure_closes_started_readers_and_releases_admission(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    start = threading.Thread.start
    starts = 0
    def fail_second(thread):
        nonlocal starts
        if thread.name.startswith('mkv-subtitle'):
            starts += 1
            if starts == 2:
                raise RuntimeError('thread admission failed')
        return start(thread)
    monkeypatch.setattr(threading.Thread, 'start', fail_second)
    with pytest.raises(RuntimeError, match='thread admission failed'):
        extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert all(h.closed for h in io.handles)
    monkeypatch.setattr(threading.Thread, 'start', start)
    io.first_reads.clear()
    io.peak = 0
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert io.peak == 4 and all(h.closed for h in io.handles)


@pytest.mark.parametrize('format', ['srt', 'ass'])
def test_real_many_cluster_subtitles_equal_ffmpeg(tmp_path, format):
    from ab_monitor.playback.subtitle_rules import ass_to_vtt, srt_to_vtt
    original, ffmpeg = make_multitrack_source(tmp_path, format)
    source = tmp_path / 'many-clusters.mkv'
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-i', str(original), '-map', '0',
                    '-c', 'copy', '-cluster_time_limit', '250', str(source)],
                   capture_output=True, check=True, timeout=30)
    # Require the real muxer to exercise the parallel threshold; don't rely on
    # a tiny single-cluster parity fixture for the new production path.
    assert source.read_bytes().count(b'\x1f\x43\xb6\x75') >= 8
    raw = extract_matroska_text(source, index=3, format=format, deadline=time.monotonic() + 5)
    expected = subprocess.run([shutil.which('ffmpeg'), '-nostdin', '-v', 'error', '-i', str(source),
        '-map', '0:3', '-c:s', 'copy', '-f', format, 'pipe:1'], capture_output=True, check=True, timeout=30).stdout
    convert = ass_to_vtt if format == 'ass' else srt_to_vtt
    assert raw is not None and convert(raw.decode()) == convert(expected.decode())


@pytest.mark.parametrize('limit,value', [('MAX_NODES', 30), ('MAX_CUES', 8)])
def test_parallel_node_and_cue_limits_cover_the_entire_track(tmp_path, monkeypatch, limit, value):
    import ab_monitor.matroska_text as demux
    source = source_with_clusters(tmp_path)
    monkeypatch.setattr(demux, limit, value, raising=False)
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3) is None


def test_actual_guard_timeout_keeps_flight_and_does_not_admit_duplicate_readers(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    source = source_with_clusters(tmp_path)
    io = DelayedReads(source, monkeypatch)
    io.block_workers = True
    guard = MediaStorageGuard(root_cooldown=.01)
    errors = []
    def extract():
        try:
            guard.run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=1.1)
        except BaseException as error:
            errors.append(error)
    caller = threading.Thread(target=extract)
    caller.start()
    try:
        assert io.worker_entered.wait(1)
        caller.join(2)
        assert not caller.is_alive() and len(errors) == 1 and isinstance(errors[0], MediaStorageHang)
        assert guard._inflight and any(not h.closed for h in io.handles)
        opened = len(io.handles)
        with pytest.raises(MediaStorageHang):
            guard.run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=1.1)
        assert len(io.handles) == opened, 'Timed-out flight admitted another I/O owner'
    finally:
        io.release_workers.set()
        caller.join(5)
        deadline = time.monotonic() + 3
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(.01)
    assert not guard._inflight and all(h.closed for h in io.handles)
    io.block_workers = False
    io.first_reads.clear()
    io.peak = 0
    result = guard.run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=3)
    assert result.returncode == 0 and b'cue-11' in result.stdout
    assert io.peak == 4 and all(h.closed for h in io.handles)
