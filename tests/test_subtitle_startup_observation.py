import json
import logging
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from ab_monitor import media_storage, subtitle_observation
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.playback.subtitles import SubtitleService
from test_matroska_text_extraction import fixture


def observations(caplog):
    return [json.loads(record.getMessage().removeprefix('SubtitleStartup '))
            for record in caplog.records if record.name == 'uvicorn.error.subtitle_startup']


def test_actual_native_flight_reports_whole_extraction_without_source_text(tmp_path, caplog):
    source = tmp_path / 'private-account-title.mkv'
    source.write_bytes(fixture(video_bytes=0))
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'):
        result = MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=5)
    assert b'later' in result.stdout
    rows = observations(caplog)
    assert [(r['stage'], r['status']) for r in rows] == [
        ('guarded_extraction', 'start'), ('native', 'start'), ('native', 'ok'), ('guarded_extraction', 'ok'),
    ]
    assert rows[2]['output_bytes'] == len(result.stdout)
    assert rows[2]['elapsed_ms'] >= 0
    assert len({r['source'] for r in rows}) == 1
    assert 'private-account-title' not in caplog.text and str(tmp_path) not in caplog.text
    assert 'later' not in caplog.text


def test_native_error_remains_identical_and_logs_safe_timeout_category(tmp_path, caplog, monkeypatch):
    source = tmp_path / 'private-title.mkv'
    source.write_bytes(b'source')
    error = ValueError('内封字幕提取超时 /private/token=must-not-log')
    def failed(*args, **kwargs):
        raise error
    monkeypatch.setattr(media_storage, 'extract_matroska_text', failed)
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'), pytest.raises(ValueError) as raised:
        MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=5)
    assert raised.value is error
    rows = observations(caplog)
    failed_rows = [r for r in rows if r['status'] == 'error']
    assert [r['stage'] for r in failed_rows] == ['native', 'guarded_extraction']
    assert all(r['error_type'] == 'ValueError' and r['reason'] == 'timeout' for r in failed_rows)
    assert 'must-not-log' not in caplog.text and 'private-title' not in caplog.text


def test_service_reports_miss_conversion_then_cache_hit_without_second_extraction(tmp_path, caplog):
    source = tmp_path / 'private-title.mkv'
    source.write_bytes(fixture(video_bytes=0))
    class Cache:
        def __init__(self): self.rows = {}
        def get(self, namespace, key, ttl): return self.rows.get((namespace, key))
        def set(self, namespace, key, value): self.rows[namespace, key] = value
    lock = threading.Lock()
    service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=Cache(),
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: lock, timestamp=lambda: 'test',
        commands=MediaStorageGuard())
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'):
        first = service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
        second = service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
    assert first == second and '00:10:02.125' in first
    rows = observations(caplog)
    assert len([r for r in rows if r['stage'] == 'native' and r['status'] == 'ok']) == 1
    assert len([r for r in rows if r['stage'] == 'convert' and r['status'] == 'ok']) == 1
    cache_rows = [r for r in rows if r['stage'] == 'cache' and r['status'] == 'ok']
    assert [r['cache_hit'] for r in cache_rows] == [False, False, True]
    assert 'private-title' not in caplog.text and '简中' not in caplog.text


def test_diagnostics_handler_failure_does_not_change_actual_media_result(tmp_path, monkeypatch):
    source = tmp_path / 'source.mkv'
    source.write_bytes(fixture(video_bytes=0))
    def failed(*args, **kwargs):
        raise OSError('handler failed')
    monkeypatch.setattr(logging.getLogger('uvicorn.error.subtitle_startup'), 'info', failed)
    result = MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=5)
    assert result.returncode == 0 and b'later' in result.stdout


def test_exception_formatting_failure_preserves_original_native_error(tmp_path, monkeypatch):
    class BrokenMessage(RuntimeError):
        def __str__(self):
            raise ValueError('formatting failed')
    error = BrokenMessage()
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'source')
    def failed(*args, **kwargs):
        raise error
    monkeypatch.setattr(media_storage, 'extract_matroska_text', failed)
    with pytest.raises(BrokenMessage) as raised:
        MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=5)
    assert raised.value is error


@pytest.mark.parametrize('failed', [False, True])
def test_initial_identity_stat_is_timed_and_required_before_extraction(tmp_path, caplog, failed):
    source = tmp_path / 'source.mkv'
    source.write_bytes(fixture(video_bytes=0))
    calls = 0
    def stat(path):
        nonlocal calls
        calls += 1
        if calls == 1:
            time.sleep(0.03)
            if failed:
                raise OSError('private path must not log')
        return path.stat()
    service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(),
        timestamp=lambda: 'test', commands=MediaStorageGuard(),
        files=SimpleNamespace(stat=stat, resolve=lambda path, **kwargs: path.resolve(**kwargs)))
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'):
        if failed:
            with pytest.raises(OSError):
                service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
        else:
            result = service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
            assert '00:10:02.125' in result
    assert calls == (1 if failed else 2)
    rows = [r for r in observations(caplog) if r['stage'] == 'identity' and r['status'] != 'start']
    assert len(rows) == 1 and rows[0]['elapsed_ms'] >= 25
    assert rows[0]['status'] == ('error' if failed else 'ok')
    assert 'private path must not log' not in caplog.text


def test_failed_actual_fallback_reports_returncode_without_stderr(tmp_path, caplog):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'not-matroska')
    executable = tmp_path / 'controlled-ffmpeg'
    executable.write_text(f'#!{sys.executable}\nimport sys\nsys.stderr.write("private-error")\nsys.exit(7)\n')
    executable.chmod(0o700)
    service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path=str(executable)), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(),
        timestamp=lambda: 'test', commands=MediaStorageGuard())
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'), pytest.raises(ValueError):
        service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
    rows = observations(caplog)
    assert [r['fallback'] for r in rows if r['stage'] == 'native' and r['status'] == 'ok'] == [True]
    completed = [r for r in rows if r['stage'] in {'guarded_extraction', 'extract'} and r['status'] == 'ok']
    assert len(completed) == 2 and all(r['returncode'] == 7 for r in completed)
    assert 'private-error' not in caplog.text


def test_broken_diagnostic_clock_does_not_prevent_media_operation(tmp_path, monkeypatch):
    source = tmp_path / 'source.mkv'
    source.write_bytes(fixture(video_bytes=0))
    def broken(): raise OSError('clock failure')
    monkeypatch.setattr(subtitle_observation, 'time', SimpleNamespace(monotonic=broken))
    result = MediaStorageGuard().run_subtitle(source, index=1, format='srt', ffmpeg='unused', timeout=5)
    assert result.returncode == 0 and b'later' in result.stdout


def test_lock_wait_is_visible_and_cancellation_releases_acquired_lock(tmp_path, caplog):
    source = tmp_path / 'source.mkv'
    source.write_bytes(fixture(video_bytes=0))
    lock = threading.Lock()
    lock.acquire()
    waiting = threading.Event()
    error = RuntimeError('canceled')
    class Execution:
        def checkpoint(self):
            if waiting.is_set() and not lock.locked():
                return
            if waiting.is_set() and acquired.is_set():
                raise error
        def commit(self, operation): return operation()
    acquired = threading.Event()
    class WaitLock:
        def acquire(self, timeout):
            waiting.set()
            result = lock.acquire(timeout=timeout)
            if result:
                acquired.set()
            return result
        def release(self): lock.release()
    service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: WaitLock(),
        timestamp=lambda: 'test', commands=MediaStorageGuard(), execution=Execution())
    errors = []
    def run():
        try:
            service.embedded_subtitle_vtt(source, {'stream_index': 1, 'codec': 'srt'})
        except RuntimeError as exc:
            errors.append(exc)
    with caplog.at_level(logging.INFO, logger='uvicorn.error.subtitle_startup'):
        worker = threading.Thread(target=run)
        worker.start()
        try:
            assert waiting.wait(2)
            time.sleep(0.03)
        finally:
            lock.release()
            worker.join(2)
    assert not worker.is_alive() and errors == [error]
    assert not lock.locked()
    rows = [r for r in observations(caplog) if r['stage'] == 'lock' and r['status'] != 'start']
    assert len(rows) == 1 and rows[0]['elapsed_ms'] >= 25
