"""Metadata cache writes must be fenced by the domain execution capability."""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.jobs.execution import ExecutionScope, dispatch_scope
from ab_monitor.metadata import BangumiMetadataService
from ab_monitor.repositories.state import StateRepository
from test_metadata_domain import StaticConfiguration, wait_until


class PersistentCache:
    """Ordinary cache port: no implicit task knowledge or contextvar protection."""

    def __init__(self, repository: StateRepository) -> None:
        self.repository = repository

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        entry = self.repository.get_cache_entry(section, key)
        if entry is None or time.time() - entry["ts"] > ttl:
            return None
        return entry["value"]

    def get_any(self, section: str, key: str) -> Any | None:
        entry = self.repository.get_cache_entry(section, key)
        return entry["value"] if entry else None

    def set(self, section: str, key: str, value: Any) -> None:
        self.repository.set_cache(section, key, value)


OPERATIONS = [
    ("search_subject", ("query",), "search", "query", {"data": []}),
    ("search_subjects_by_tag", ("query", ["tag"]), "search_by_tag",
     '{"from": null, "keyword": "query", "tags": ["tag"], "to": null}', {"data": []}),
    ("search_persons", ("person",), "person_search", "person", {"data": []}),
    ("calendar", (), "bgm_calendar", "home", []),
    ("subject", (7,), "subjects", "7", {"id": 7}),
    ("episodes", (7,), "episodes", "7", {"data": [], "total": 0}),
    ("related_subjects", (7,), "related_subjects", "7", []),
    ("characters", (7,), "bangumi_characters", "7", []),
    ("subject_persons", (7,), "bangumi_subject_persons", "7", []),
    ("person", (7,), "bangumi_person", "7", {"id": 7}),
    ("person_subjects", (7,), "bangumi_person_subjects", "7", []),
    ("person_characters", (7,), "bangumi_person_characters", "7", []),
]


@pytest.mark.parametrize("operation,args,namespace,key,payload", OPERATIONS)
@pytest.mark.parametrize("stop_kind", ["cancel", "recover", "worker_stop"])
def test_stop_after_response_checkpoint_cannot_persist_metadata(
    tmp_path: Path, operation: str, args: tuple[Any, ...], namespace: str,
    key: str, payload: Any, stop_kind: str,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner", display_name="Owner")
    identifier = jobs.submit(JobSubmission("agent_search", "test", actor)).job["id"]
    scope = ExecutionScope(identifier)

    def stop() -> None:
        if stop_kind == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
        elif stop_kind == "recover":
            jobs.recover_after_restart(requeue=True)
        else:
            scope.revoke()

    class ResponseBytes(bytes):
        def decode(self, *values: Any, **options: Any) -> str:
            # Deterministically stop AFTER the post-read checkpoint, before
            # parsing and persistence. A transport check alone cannot fence it.
            stop()
            return super().decode(*values, **options)

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *values: Any) -> None:
            pass

        def read(self, size: int = -1) -> bytes:
            return ResponseBytes(json.dumps(payload).encode())

    class Network:
        timeout_seconds = 1.0

        def open(self, request: Any, *, purpose: str, timeout: float) -> Response:
            assert purpose == "bangumi"
            return Response()

    with dispatch_scope(scope):
        claim = jobs.claim(identifier)
        assert claim.ok
        context = jobs.execution_context(identifier, claim.token)

        class Execution:
            def checkpoint(self) -> None:
                context.checkpoint()

            def wait(self, seconds: float) -> None:
                context.checkpoint()

            def commit(self, callback: Callable[[], None]) -> None:
                context.commit(callback)

        service = BangumiMetadataService(cache=PersistentCache(repository),
            configuration=StaticConfiguration(), network=Network(), execution=Execution())
        with pytest.raises(InterruptedError):
            getattr(service, operation)(*args)

    assert repository.get_cache_entry(namespace, key) is None


def test_legacy_facade_uses_atomic_execution_commit_for_plain_cache(tmp_path: Path, monkeypatch) -> None:
    import ab_bangumi_monitor as core

    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner", display_name="Owner")
    identifier = jobs.submit(JobSubmission("agent_search", "test", actor)).job["id"]
    cache = core.JsonCache(tmp_path / "cache.json")
    client = core.BangumiClient(core.Settings.from_env(), cache)
    from test_bgm_stale_while_revalidate import StubOpener, StubResponse
    client.opener = StubOpener(lambda: StubResponse(b'{"id": 7}'), [])
    scope = ExecutionScope(identifier)
    with dispatch_scope(scope):
        claim = jobs.claim(identifier)
        assert claim.ok
        context = jobs.execution_context(identifier, claim.token)

        def commit_after_lease_loss(callback: Callable[[], None]) -> None:
            # Lose ownership precisely when the commit boundary is entered.
            scope.revoke()
            context.commit(callback)

        with pytest.raises(InterruptedError), external_execution(context.checkpoint, commit_after_lease_loss):
            client.person(7)
    assert cache.get_any("bangumi_person", "7") is None


@pytest.mark.parametrize("attempts", [1, 2])
@pytest.mark.parametrize("stop_kind", ["cancel", "recover", "worker_stop"])
def test_last_failed_attempt_cannot_mark_canceled_refresh_as_provider_failure(
    tmp_path: Path, attempts: int, stop_kind: str,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner", display_name="Owner")
    identifier = jobs.submit(JobSubmission("agent_search", "test", actor)).job["id"]
    scope = ExecutionScope(identifier)
    cache = PersistentCache(repository)
    repository.set_cache("subjects", "7", {"id": 7, "name": "old"}, ts=time.time() - 30 * 24 * 3600)
    entered = threading.Event()
    calls: list[int] = []

    class Network:
        timeout_seconds = 1.0

        def open(self, request: Any, *, purpose: str, timeout: float) -> Any:
            calls.append(1)
            if len(calls) == attempts:
                if stop_kind == "cancel":
                    jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
                elif stop_kind == "recover":
                    jobs.recover_after_restart(requeue=True)
                else:
                    scope.revoke()
                entered.set()
            raise TimeoutError("failed final attempt")

    with dispatch_scope(scope):
        claim = jobs.claim(identifier)
        assert claim.ok
        context = jobs.execution_context(identifier, claim.token)

        class Execution:
            def checkpoint(self) -> None:
                context.checkpoint()

            def wait(self, seconds: float) -> None:
                context.checkpoint()

            def commit(self, callback: Callable[[], None]) -> None:
                context.commit(callback)

        service = BangumiMetadataService(cache=cache, configuration=StaticConfiguration(retries=attempts),
            network=Network(), execution=Execution())
        assert service.subject(7) == {"id": 7, "name": "old"}
        assert entered.wait(5)
        assert wait_until(lambda: "subjects:7" not in service._swr_inflight)
    assert len(calls) == attempts
    assert cache.get_any("subjects", "7") == {"id": 7, "name": "old"}
    assert "subjects:7" not in service._swr_failed_at
