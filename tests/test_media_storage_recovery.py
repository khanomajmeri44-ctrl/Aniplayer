"""Half-open recovery must stay bounded and retain actual hung producers."""
import threading
import time

import pytest
from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang


def cooled_root(tmp_path, monkeypatch):
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_DELAY', 0)
    guard = MediaStorageGuard(root_cooldown=300)
    finish = threading.Event()
    def abandoned():
        assert finish.wait(2)
        raise ValueError('abandoned after storage returned')
    try:
        with pytest.raises(MediaStorageHang):
            guard._run(tmp_path / 'old-status', ('transcode-status-write',), 0.01, abandoned)
        flight = guard._inflight[str(tmp_path / 'old-status')]
        finish.set()
        assert flight.done.wait(1)
    finally:
        finish.set()
    assert guard.check_blocked(tmp_path)
    return guard


def test_one_recovery_per_root_coalesces_same_operation_and_refuses_siblings(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls, values = [], []
    def read():
        calls.append(1)
        entered.set()
        assert release.wait(2)
        return 42
    def caller():
        values.append(guard._run(tmp_path / 'recovery', ('stat',), 1, read))
    first, waiter = threading.Thread(target=caller), threading.Thread(target=caller)
    first.start()
    assert entered.wait(1)
    waiter.start()
    try:
        for n in range(20):
            with pytest.raises(MediaStorageHang):
                guard._run(tmp_path / str(n), ('stat',), 1, lambda: pytest.fail('duplicate recovery'))
        assert len(calls) == 1
    finally:
        release.set()
        first.join(2)
        waiter.join(2)
    assert values == [42, 42] and not guard.check_blocked(tmp_path)
    assert not guard._recovering


def test_failed_recovery_keeps_circuit_and_applies_backoff(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_DELAY', 0.05)
    def missing():
        raise FileNotFoundError('private/path must not enter logs')
    with pytest.raises(FileNotFoundError):
        guard._run(tmp_path / 'missing', ('stat',), 1, missing)
    assert guard.check_blocked(tmp_path) and not guard._recovering
    target = tmp_path / 'healthy'
    target.write_bytes(b'ok')
    with pytest.raises(MediaStorageHang):
        guard.probe_readable(target)
    threading.Event().wait(0.06)
    guard.probe_readable(target)
    assert not guard.check_blocked(tmp_path)


def test_hung_recovery_is_single_flight_even_after_the_old_cooldown_expires(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_TIMEOUT', 0.03)
    release = threading.Event()
    calls = []
    def stalled():
        calls.append(1)
        assert release.wait(2)
        return b'ok'
    try:
        with pytest.raises(MediaStorageHang):
            guard._run(tmp_path / 'recovering', ('read',), 10, stalled)
        root = guard.root_key(tmp_path)
        with guard._lock:
            guard._blocked_until[root] = time.monotonic() - 1
        assert guard.check_blocked(tmp_path)
        for n in range(10):
            with pytest.raises(MediaStorageHang):
                guard._run(tmp_path / str(n), ('stat',), 1, lambda: pytest.fail('hung root spawned another producer'))
        assert len(calls) == 1
    finally:
        release.set()
        deadline = time.monotonic() + 1
        while guard._recovering and time.monotonic() < deadline:
            threading.Event().wait(0.005)
    assert not guard.check_blocked(tmp_path)


def test_recovery_cancellation_before_launch_releases_its_reservation(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    checks = []
    def check():
        checks.append(1)
        if len(checks) == 2:
            raise InterruptedError('canceled')
    with pytest.raises(InterruptedError):
        guard._run(tmp_path / 'recovering', ('stat',), 1, lambda: pytest.fail('canceled probe ran'), check)
    assert not guard._recovering and not guard._metadata_inflight
    target = tmp_path / 'healthy'
    target.write_bytes(b'ok')
    guard.probe_readable(target)
    assert not guard.check_blocked(tmp_path)


def test_recovery_launch_failure_releases_its_reservation(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    original = threading.Thread.start
    def start(thread):
        if thread.name == 'media-storage-probe':
            raise RuntimeError('thread launch failed')
        return original(thread)
    monkeypatch.setattr(threading.Thread, 'start', start)
    with pytest.raises(RuntimeError):
        guard.stat_path(tmp_path)
    assert not guard._recovering
    monkeypatch.setattr(threading.Thread, 'start', original)
    guard.stat_path(tmp_path)
    assert not guard.check_blocked(tmp_path)


@pytest.mark.parametrize("operation", [("command", "native"), ("transcode-cache-size",)])
def test_short_probe_cannot_adopt_existing_normal_work_as_recovery(tmp_path, monkeypatch, operation):
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_DELAY', 0)
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_TIMEOUT', 0.03)
    guard = MediaStorageGuard()
    native_entered, native_release, old_release = threading.Event(), threading.Event(), threading.Event()
    def native():
        native_entered.set()
        assert native_release.wait(2)
        return 'not filesystem evidence'
    owner = threading.Thread(target=lambda: guard._run(tmp_path / 'native', operation, 1, native))
    owner.start()
    assert native_entered.wait(1)
    def old():
        assert old_release.wait(2)
        raise ValueError('abandoned')
    try:
        with pytest.raises(MediaStorageHang):
            guard._run(tmp_path / 'old', ('transcode-status-write',), 0.01, old)
        flight = guard._inflight[str(tmp_path / 'old')]
        old_release.set()
        assert flight.done.wait(1)
        with pytest.raises(MediaStorageHang):
            guard._run(tmp_path / 'native', ('transcode-cache-resolve',), 1, lambda: pytest.fail('borrowed native result'))
        assert not guard._recovering
    finally:
        old_release.set()
        native_release.set()
        owner.join(2)


def test_canceled_recovery_keeps_its_producer_and_independent_deadline(tmp_path, monkeypatch):
    guard = cooled_root(tmp_path, monkeypatch)
    monkeypatch.setattr(MediaStorageGuard, 'RECOVERY_TIMEOUT', 0.03)
    entered, canceled, release = threading.Event(), threading.Event(), threading.Event()
    errors = []
    def execute():
        entered.set()
        assert release.wait(2)
        return b'ok'
    def checkpoint():
        if canceled.is_set():
            raise InterruptedError('canceled')
    def caller():
        try:
            guard._run(tmp_path / 'recovering', ('read',), 10, execute, checkpoint)
        except BaseException as error:
            errors.append(error)
    worker = threading.Thread(target=caller)
    worker.start()
    try:
        assert entered.wait(1)
        canceled.set()
        worker.join(1)
        assert errors and isinstance(errors[0], InterruptedError)
        deadline = time.monotonic() + 1
        flight = guard._metadata_inflight[str(tmp_path / 'recovering')]
        while not flight.timed_out and time.monotonic() < deadline:
            threading.Event().wait(0.005)
        assert flight.timed_out and not flight.done.is_set()
        with pytest.raises(MediaStorageHang):
            guard.stat_path(tmp_path / 'other')
    finally:
        release.set()
        worker.join(1)
        deadline = time.monotonic() + 1
        while guard._recovering and time.monotonic() < deadline:
            threading.Event().wait(0.005)
    assert not guard.check_blocked(tmp_path)


def test_actual_transcode_foreground_path_validation_recovers_before_status_enumeration(tmp_path, monkeypatch):
    import json

    from ab_monitor.playback.transcode_files import GuardedTranscodeCacheFiles
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    guard = cooled_root(tmp_path, monkeypatch)
    cache = tmp_path / 'cache'
    key = 'a' * 64
    (cache / key).mkdir(parents=True)
    (cache / key / 'status.json').write_text(json.dumps({'status': 'ready'}))
    store = TranscodeSessionStore(directory=lambda: cache, files=GuardedTranscodeCacheFiles(guard=guard))
    assert store.transcode_paths(key)[0] == cache / key
    assert not guard.check_blocked(cache)
    assert store.active_keys() == set()


def test_circuit_logs_have_operation_and_recovery_but_no_paths_or_error_messages(tmp_path, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger='uvicorn.error.media_storage')
    guard = cooled_root(tmp_path, monkeypatch)
    def denied():
        raise PermissionError('private/path credential=never-log')
    with pytest.raises(PermissionError):
        guard._run(tmp_path / 'denied', ('stat',), 1, denied)
    guard.stat_path(tmp_path)
    messages = [record.getMessage() for record in caplog.records]
    assert any('circuit opened' in value and 'transcode-status-write' in value for value in messages)
    assert any('recovery deferred' in value and 'PermissionError' in value for value in messages)
    assert any('circuit recovered' in value for value in messages)
    assert not any(str(tmp_path) in value or 'credential=' in value or 'private/path' in value for value in messages)
