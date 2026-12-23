import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path

import pytest
from ab_monitor.services.locks import ProcessFileRLock


@pytest.mark.parametrize("failure", ["parent", "open"])
def test_prepare_failure_releases_thread_lock_for_a_different_caller(tmp_path, failure):
    parent = tmp_path / "local-state"
    if failure == "parent":
        parent.write_bytes(b"owned obstruction")
    else:
        (parent / "state.lock").mkdir(parents=True)
    lock = ProcessFileRLock(parent / "state.lock", blocking=False)
    with pytest.raises(OSError), lock:
        pytest.fail("preparation must fail")
    if failure == "parent":
        parent.unlink()
    else:
        (parent / "state.lock").rmdir()
    entered, errors = [], []

    def caller():
        try:
            with lock:
                entered.append(True)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=caller)
    worker.start()
    worker.join(2)
    assert not worker.is_alive() and errors == [] and entered == [True]


def test_process_file_lock_is_reentrant_and_reusable(tmp_path: Path) -> None:
    lock = ProcessFileRLock(tmp_path / "state.lock", timeout=1)
    with lock, lock:
        assert (tmp_path / "state.lock").exists()
    with lock:
        assert (tmp_path / "state.lock").exists()


def _attempt(lock):
    started = time.monotonic()
    try:
        with lock:
            acquired = True
    except TimeoutError:
        acquired = False
    return acquired, time.monotonic() - started


@pytest.mark.parametrize("separate", [False, True], ids=["other-thread", "other-descriptor"])
@pytest.mark.parametrize("timeout", [0.0, 0.08])
def test_deadline_covers_thread_and_file_wait_without_poisoning_lock(tmp_path, separate, timeout):
    owner = ProcessFileRLock(tmp_path / "nested" / "data.lock", timeout=timeout)
    contender = ProcessFileRLock(owner.path, timeout=timeout) if separate else owner
    with ThreadPoolExecutor(max_workers=1) as pool:
        with owner, owner:
            future = pool.submit(_attempt, contender)
            acquired, elapsed = future.result(timeout=1.5)
            assert not acquired and elapsed >= timeout * 0.8
        assert pool.submit(_attempt, contender).result(timeout=2)[0]


def test_other_process_observes_contention_and_can_enter_after_release(tmp_path):
    path = tmp_path / "cross-process.lock"
    code = """
import sys, time
from pathlib import Path
from ab_monitor.services.locks import ProcessFileRLock
start = time.monotonic()
try:
    with ProcessFileRLock(Path(sys.argv[1]), timeout=0.08):
        print("entered")
except TimeoutError:
    print("timed out" if time.monotonic() - start >= 0.06 else "too early")
"""

    def run_child():
        return subprocess.run(
            [sys.executable, "-c", code, str(path)], text=True, capture_output=True, timeout=5, check=True,
            cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")},
        ).stdout.strip()

    lock = ProcessFileRLock(path)
    with lock:
        assert run_child() == "timed out"
    assert run_child() == "entered"


@pytest.mark.parametrize("separate", [False, True])
def test_waiter_wakes_after_outermost_release(tmp_path, separate):
    owner = ProcessFileRLock(tmp_path / "short.lock")
    contender = ProcessFileRLock(owner.path, timeout=3) if separate else owner
    started = threading.Event()

    def use_lock():
        started.set()
        return _attempt(contender)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with owner:
            with owner:
                f = pool.submit(use_lock)
                assert started.wait(2)
            assert not f.done()
        assert f.result(timeout=2)[0]


def test_nonblocking_context_preserves_owner_and_regular_policy(tmp_path):
    lock = ProcessFileRLock(tmp_path / "state.lock", timeout=3)
    other = ProcessFileRLock(lock.path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock, lock.nonblocking():
            assert not pool.submit(_attempt, lock.nonblocking()).result(timeout=1)[0]
            assert not _attempt(other.nonblocking())[0]
        with other:
            waiter = pool.submit(_attempt, lock)
            with pytest.raises(FuturesTimeout):
                waiter.result(timeout=0.05)
        assert waiter.result(timeout=2)[0]
    with pytest.raises(ValueError, match="raised inside"), lock.nonblocking():
        raise ValueError("raised inside")
    assert _attempt(other.nonblocking())[0]


def test_lock_compatibility_path_has_one_owner():
    from ab_monitor.persistence.locks import ProcessFileRLock as CurrentLock

    assert ProcessFileRLock is CurrentLock


@pytest.mark.parametrize("timeout", [float("inf"), float("nan"), -0.1, threading.TIMEOUT_MAX * 2])
def test_invalid_wait_cannot_turn_into_unbounded_lock(tmp_path, timeout):
    with pytest.raises(ValueError):
        ProcessFileRLock(tmp_path / "invalid.lock", timeout=timeout)


def test_acquisition_uses_one_deadline_and_releases_descriptors_after_failure(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace

    from ab_monitor.persistence import locks

    class DelayedGuard:
        held = False

        def acquire(self, *, timeout):
            assert timeout == 3.0
            now[0] += 2.7
            self.held = True
            return True

        def release(self):
            self.held = False

    guard = DelayedGuard()
    now = [10.0]
    attempts = []
    lock = ProcessFileRLock(tmp_path / "one-budget.lock", timeout=3)
    monkeypatch.setattr(lock, "_thread_lock", guard)
    monkeypatch.setattr(locks, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay),
    ))

    def fail(handle):
        attempts.append(handle)
        raise BlockingIOError(errno.EAGAIN, "held")

    monkeypatch.setattr(lock, "_try_file", fail)
    with pytest.raises(locks.LockBusy), lock:
        pytest.fail("entered while another owner held the lock")
    assert now[0] == pytest.approx(13) and not guard.held
    assert 1 < len(attempts) < 20 and all(handle.closed for handle in attempts)


def test_device_errors_propagate_without_retry_or_lost_handles(tmp_path, monkeypatch):
    import errno

    open_handles = []
    lock = ProcessFileRLock(tmp_path / "device.lock")

    def unavailable(handle):
        open_handles.append(handle)
        raise OSError(errno.EIO, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(lock, "_try_file", unavailable)
        with pytest.raises(OSError) as exc, lock:
            pytest.fail("I/O errors must not yield ownership")
    assert exc.value.errno == errno.EIO and len(open_handles) == 1 and open_handles[0].closed
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(_attempt, lock).result(timeout=1)[0]
