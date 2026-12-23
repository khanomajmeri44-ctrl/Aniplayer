"""Exercise real SQLite lock admission without timing the duration of a database write."""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.repositories import state
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.job_dispatch import JobHandlerRegistry, ThreadedJobDispatcher
from sqlalchemy import event
from test_worker_scheduling import worker_with_queue


@pytest.fixture
def repository(tmp_path: Path):
    repo = StateRepository(tmp_path / "leases.db")
    repo.initialize()
    try:
        yield repo
    finally:
        repo.engine.dispose()


@contextmanager
def writer(repo: StateRepository):
    connection = sqlite3.connect(repo.path, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield
    finally:
        connection.close()


@pytest.mark.parametrize("existing", [None, "other", "worker"])
@pytest.mark.parametrize("key", ["background", "status-refresh"])
def test_lease_clock_starts_after_writer_admission(repository, monkeypatch, key, existing):
    # Move only the repository clock while SQLite's actual writer lock is held.
    now = [1000.0]
    monkeypatch.setattr(state, "time", SimpleNamespace(time=lambda: now[0]))
    if existing:
        assert repository.acquire_lease(key, existing, 5)
    waiting = threading.Event()

    @event.listens_for(repository.engine, "before_cursor_execute")
    def on_statement(_conn, _cursor, statement, _params, _context, _many):
        if statement.startswith(("BEGIN IMMEDIATE", "UPDATE worker_leases", "INSERT INTO worker_leases")):
            waiting.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with writer(repository):
            claim = pool.submit(repository.acquire_lease, key, "worker", 5)
            assert waiting.wait(2)
            assert not claim.done()
            now[0] += 20
        assert claim.result(timeout=2)
    assert repository.lease_owned(key, "worker")
    assert not repository.acquire_lease(key, "competitor", 5)
    now[0] += 4.9
    assert repository.lease_owned(key, "worker")
    now[0] += 0.2
    assert not repository.lease_owned(key, "worker")
    assert repository.acquire_lease(key, "competitor", 5)


@pytest.mark.parametrize("path", ["queue", "handler", "media", "acoustic"])
def test_control_thread_defers_instead_of_waiting_for_a_database_writer(repository, path):
    worker = worker_with_queue(repository)
    worker.runtime.acoustic = SimpleNamespace()
    calls = []
    registry = JobHandlerRegistry()
    registry.register("agent_search", lambda identifier, _: calls.append(identifier))
    worker.job_handlers = registry
    dispatcher = ThreadedJobDispatcher(repository, "worker")
    worker.job_dispatcher = dispatcher
    job = {"id": "new", "type": "agent_search"}
    phase = {
        "queue": worker.process_jobs,
        "handler": lambda: dispatcher.dispatch(registry, job),
        "media": lambda: worker.start_media_scan("queued"),
        "acoustic": lambda: worker.start_acoustic_scan("queued"),
    }[path]
    try:
        with ThreadPoolExecutor(max_workers=1) as pool, writer(repository):
            assert pool.submit(phase).result(timeout=0.25) in (False, None)
            assert not calls and dispatcher.inflight() == ()
            assert worker.media_scan_thread is None
            assert getattr(worker, "acoustic_scan_thread", None) is None
        assert worker.jobs.queued_jobs()[0]["id"] == "new"
        worker.process_jobs()
        dispatcher.join_idle(1)
        assert calls == ["new"]
    finally:
        worker.stop_event.set()
        dispatcher.stop()
        dispatcher.join_idle(2)


def test_busy_dispatch_restores_the_pooled_connection_timeout(repository):
    with repository.engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA busy_timeout = 2345")
    for blocked in (True, False):
        if blocked:
            with writer(repository):
                assert not repository.try_acquire_lease("scope", "a", 60)
        else:
            assert repository.try_acquire_lease("scope", "a", 60)
        with repository.engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 2345
    assert not repository.try_acquire_lease("scope", "b", 60)
    assert repository.try_acquire_lease("scope", "a", 0)
    assert repository.try_acquire_lease("scope", "b", 60)
    repository.release_lease("scope", "a")
    assert repository.lease_owned("scope", "b")


def test_try_acquire_propagates_storage_damage(tmp_path):
    repo = StateRepository(tmp_path / "uninitialized.db")
    try:
        from sqlalchemy.exc import OperationalError

        with pytest.raises(OperationalError, match="no such table"):
            repo.try_acquire_lease("dispatch", "worker", 10)
    finally:
        repo.engine.dispose()


@pytest.mark.parametrize("sibling", [False, True])
def test_status_refresh_try_does_not_wait_for_commit_callback(repository, sibling):
    # A callback may hold just the file lock with no open SQLite transaction.
    # A second repository instance simulates the other process' file descriptor.
    key = "status-refresh"
    contender = StateRepository(repository.path) if sibling else repository
    assert repository.acquire_lease(key, "owner", 60)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            def during_publish():
                assert not pool.submit(contender.try_acquire_lease, key, "owner", 60).result(timeout=1)
                assert not pool.submit(contender.try_acquire_lease, key, "other", 60).result(timeout=1)
                assert pool.submit(contender.try_acquire_lease, "independent", "observer", 60).result(timeout=1)

            assert repository.commit_status_refresh("owner", during_publish)
        assert contender.try_acquire_lease(key, "owner", 60)
        assert not contender.try_acquire_lease(key, "other", 60)
    finally:
        if sibling:
            contender.engine.dispose()


def test_status_try_propagates_real_storage_timeouts(repository, monkeypatch):
    def unavailable():
        raise TimeoutError("session unavailable")

    monkeypatch.setattr(repository, "session", unavailable)
    with pytest.raises(TimeoutError, match="session unavailable"):
        repository.try_acquire_lease("status-refresh", "owner", 60)
