"""Long full-track work must not block short playback filesystem operations."""
import builtins
import threading
import time

import pytest
from ab_monitor import media_storage as storage


def start_subtitle(guard, path, *, timeout=2):
    values, errors = [], []
    def run():
        try:
            values.append(guard.run_subtitle(path, index=1, format='srt', ffmpeg='unused', timeout=timeout))
        except BaseException as error:
            errors.append(error)
    caller = threading.Thread(target=run)
    caller.start()
    return caller, values, errors


def test_running_full_subtitle_does_not_serialize_stat_readability_or_resolution(tmp_path, monkeypatch):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'readable')
    entered, release = threading.Event(), threading.Event()
    def native(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return b'complete-track'
    monkeypatch.setattr(storage, 'extract_matroska_text', native)
    guard = storage.MediaStorageGuard()
    caller, values, errors = start_subtitle(guard, path)
    try:
        assert entered.wait(1)
        assert guard.stat_path(path, timeout=.1).st_size == 8
        assert guard.resolve_path(path, timeout=.1) == path.resolve()
        guard.probe_readable(path, timeout=.1)
        assert caller.is_alive(), 'The cheap reads must finish before full-track processing'
    finally:
        release.set()
        caller.join(3)
    assert not errors and values[0].stdout == b'complete-track'


def test_subtitle_deadline_retains_owner_without_poisoning_root(tmp_path, monkeypatch):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'readable')
    entered, release = threading.Event(), threading.Event()
    calls = []
    def native(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return b'complete-track'
    monkeypatch.setattr(storage, 'extract_matroska_text', native)
    guard = storage.MediaStorageGuard(root_cooldown=60)
    caller, _, errors = start_subtitle(guard, path, timeout=.05)
    try:
        assert entered.wait(1)
        caller.join(1)
        assert len(errors) == 1 and isinstance(errors[0], storage.MediaStorageHang)
        assert not guard.check_blocked(path), 'A full-track processing budget is not root I/O failure'
        with pytest.raises(storage.MediaStorageHang):
            guard.run_subtitle(path, index=1, format='srt', ffmpeg='unused', timeout=.05)
        assert calls == [1], 'Timed-out producer must retain its file until actual cleanup'
        assert guard.stat_path(path, timeout=.1).st_size == 8
    finally:
        release.set()
        caller.join(3)
        deadline = time.monotonic() + 2
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(.005)
    assert not guard._inflight and not guard.check_blocked(path)


def test_two_subtitle_producers_are_bounded_across_files_and_slots_recover(tmp_path, monkeypatch):
    release = threading.Event()
    entered = [threading.Event(), threading.Event()]
    calls = []
    lock = threading.Lock()
    def native(path, **kwargs):
        with lock:
            calls.append(path.name)
            index = len(calls) - 1
            if index < 2:
                entered[index].set()
        assert release.wait(3)
        return b'complete-track'
    monkeypatch.setattr(storage, 'extract_matroska_text', native)
    guard = storage.MediaStorageGuard()
    first = start_subtitle(guard, tmp_path / 'one.mkv')
    second = start_subtitle(guard, tmp_path / 'two.mkv')
    try:
        assert all(event.wait(1) for event in entered)
        with pytest.raises(storage.MediaStorageBusy):
            guard.run_subtitle(tmp_path / 'third.mkv', index=1, format='srt', ffmpeg='unused', timeout=.1)
        assert len(calls) == 2
    finally:
        release.set()
        first[0].join(3)
        second[0].join(3)
    assert not first[2] and not second[2]
    assert guard.run_subtitle(tmp_path / 'third.mkv', index=1, format='srt', ffmpeg='unused', timeout=1).stdout == b'complete-track'


def test_actual_short_read_hang_still_opens_root_and_blocks_new_work(tmp_path, monkeypatch):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'readable')
    release = threading.Event()
    original = builtins.open
    def blocked(file, *args, **kwargs):
        if str(file) == str(path):
            assert release.wait(3)
        return original(file, *args, **kwargs)
    monkeypatch.setattr(builtins, 'open', blocked)
    guard = storage.MediaStorageGuard(root_cooldown=60)
    try:
        with pytest.raises(storage.MediaStorageHang):
            guard.probe_readable(path, timeout=.03)
        assert guard.check_blocked(path)
        with pytest.raises(storage.MediaStorageHang):
            guard.run_subtitle(tmp_path / 'sibling.mkv', index=1, format='srt', ffmpeg='unused', timeout=.05)
    finally:
        release.set()


def test_cancelled_subtitles_retain_both_slots_until_timed_out_workers_finish(tmp_path, monkeypatch):
    release, cancel = threading.Event(), threading.Event()
    entered = [threading.Event(), threading.Event()]
    lock = threading.Lock()
    calls, errors, callers = [], [], []

    class Cancelled(Exception):
        pass

    class Execution:
        def checkpoint(self):
            if cancel.is_set():
                raise Cancelled()

    def native(path, **kwargs):
        with lock:
            calls.append(path.name)
            entered[len(calls) - 1].set()
        assert release.wait(4)
        return b'complete-track'

    def run(path):
        try:
            guard.run_subtitle(path, index=1, format='srt', ffmpeg='unused', timeout=.2, execution=Execution())
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(storage, 'extract_matroska_text', native)
    guard = storage.MediaStorageGuard(root_cooldown=60)
    try:
        for name in ('one.mkv', 'two.mkv'):
            caller = threading.Thread(target=run, args=(tmp_path / name,))
            callers.append(caller)
            caller.start()
        assert all(event.wait(1) for event in entered)
        cancel.set()
        for caller in callers:
            caller.join(1)
        assert len(errors) == 2 and all(isinstance(error, Cancelled) for error in errors)
        deadline = time.monotonic() + 2
        while not all(flight.timed_out for flight in guard._inflight.values()) and time.monotonic() < deadline:
            time.sleep(.005)
        assert len(guard._inflight) == 2 and all(flight.timed_out for flight in guard._inflight.values())
        assert not guard.check_blocked(tmp_path / 'one.mkv')
        probe = tmp_path / 'readable'
        probe.write_bytes(b'x')
        assert guard.stat_path(probe, timeout=.1).st_size == 1
        with pytest.raises(storage.MediaStorageHang):
            guard.run_subtitle(tmp_path / 'one.mkv', index=1, format='srt', ffmpeg='unused', timeout=.1)
        with pytest.raises(storage.MediaStorageBusy):
            guard.run_subtitle(tmp_path / 'third.mkv', index=1, format='srt', ffmpeg='unused', timeout=.1)
        assert len(calls) == 2
    finally:
        release.set()
        for caller in callers:
            caller.join(2)
        deadline = time.monotonic() + 2
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(.005)
    assert not guard._inflight
