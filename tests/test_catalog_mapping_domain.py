from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.catalog.episode_mapping import EpisodeMappingService
from catalog_mapping_parity_scenarios import MappingCache, MappingModel, observations
from runtime_test_support import graph_for


def test_mapping_replays_twenty_two_genuine_old_cache_and_model_traces() -> None:
    fixture = Path(__file__).parent / "fixtures/catalog_mapping_parity_transcript.json"

    def make(cache, settings, factory):
        return EpisodeMappingService(
            cache, lambda: settings().get("ai") or {}, factory
        ).resolve_low_confidence_episode_mappings

    assert observations(make) == json.loads(fixture.read_text())


def test_mapping_import_and_actual_call_do_not_load_old_modules() -> None:
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from ab_monitor.catalog.episode_mapping import EpisodeMappingService
class Cache:
    def get(self, *args): raise AssertionError('disabled should not read')
    def set(self, *args): raise AssertionError('disabled should not write')
service = EpisodeMappingService(Cache(), lambda: {'episode_mapping_enabled': False}, lambda: None)
service.resolve_low_confidence_episode_mappings({'files': []}, [], [], {})
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", program],
        cwd=root,
        env={"PYTHONPATH": str(root / "backend")},
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("fails", [False, True])
def test_mapping_expired_model_cannot_write_cache_or_local_assignment(fails: bool) -> None:
    trace = []
    cache = MappingCache({}, trace)
    active = [True]

    class Model(MappingModel):
        def chat_json(self, *args, **kwargs):
            active[0] = False
            if fails:
                raise OSError("late model failure")
            return {"mappings": [{"filename": "file", "kind": "tv", "episode": 1, "confidence": 0.99}]}

    model = Model(trace, True, {})
    service = EpisodeMappingService(cache, lambda: {}, lambda: model)
    local = {"files": [{"kind": "video", "name": "file"}]}
    original = copy.deepcopy(local)

    def check():
        if not active[0]:
            raise InterruptedError("mapping execution expired")

    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - assert inside active scope before exit
        with pytest.raises(InterruptedError, match="mapping execution expired"):
            service.resolve_low_confidence_episode_mappings(local, [{"sort": 1}], [], {"id": 9})
    assert cache.rows == {} and not any(row[0] == "set" for row in trace)
    assert local == original


def test_mapping_scope_commit_can_reject_both_cache_and_local_mutation() -> None:
    trace = []
    cache = MappingCache({}, trace)
    response = {"mappings": [{"filename": "file", "kind": "tv", "episode": 1, "confidence": 0.99}]}
    service = EpisodeMappingService(cache, lambda: {}, lambda: MappingModel(trace, True, response))
    local = {"files": [{"kind": "video", "name": "file"}]}

    def reject(callback):
        raise InterruptedError("lease commit rejected")

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError, match="lease commit rejected"):
        service.resolve_low_confidence_episode_mappings(local, [{"sort": 1}], [], {"id": 9})
    assert cache.rows == {} and "episode" not in local["files"][0]


@pytest.mark.parametrize("score", [0.5, 0.72, 1.0])
def test_runtime_mapping_cache_reads_keep_one_service_and_do_not_persist(tmp_path: Path, score: float) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from catalog_mapping_parity_scenarios import key
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.episode_mapping
        assert service is graph_for(runtime).episode_mapping
        runtime.refresh_clients()
        assert service is runtime.episode_mapping
        runtime.repository.set_cache("episode_ai_mapping", key("file"), {"kind": "tv", "episode": 1, "confidence": score})
        writes = []

        def observe(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
                writes.append(statement)

        event.listen(runtime.repository.engine, "before_cursor_execute", observe)
        for _ in range(100):
            local = {"files": [{"kind": "video", "name": "file", "extra": "retained"}]}
            service.resolve_low_confidence_episode_mappings(local, [{"sort": 1}], [], {"id": 9})
            if score < 0.72:
                assert local["files"] == [{"kind": "video", "name": "file", "extra": "retained"}]
                continue
            assert local["files"][0]["episode_mapping_rule"] == "ai-cache"
            assert local["files"][0]["episode"] == 1 and local["files"][0]["extra"] == "retained"
        assert writes == []
    finally:
        runtime.close()


def test_mapping_waiting_on_model_lock_observes_cancellation() -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    waiting = threading.Event()
    stop = threading.Event()
    trace = []
    cache = MappingCache({}, trace)
    from ab_monitor.capabilities.external import ContextExternalExecution

    class LockWaitExecution(ContextExternalExecution):
        def wait(self, seconds):
            waiting.set()
            super().wait(seconds)

    service = EpisodeMappingService(
        cache, lambda: {}, lambda: MappingModel(trace, True, {}), execution=LockWaitExecution()
    )
    service.lock.acquire()

    def check():
        if stop.is_set():
            raise InterruptedError("cancel lock wait")

    def work():
        with external_execution(check):
            service.resolve_low_confidence_episode_mappings(
                {"files": [{"kind": "video", "name": "file"}]}, [{"sort": 1}], [], {"id": 9}
            )

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        future = pool.submit(work)
        assert waiting.wait(2)
        stop.set()
        with pytest.raises(InterruptedError, match="cancel lock wait"):
            future.result(timeout=2)
    finally:
        stop.set()
        service.lock.release()
        pool.shutdown(wait=True)
    assert not any(row[0] in {"set", "chat_json"} for row in trace)


def test_shared_mapping_service_keeps_thread_model_contexts_separate() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import ContextVar
    from threading import Barrier

    actor = ContextVar("mapping_test_actor")
    barrier = Barrier(2)
    trace = []
    cache = MappingCache({}, trace)

    def settings():
        barrier.wait(timeout=2)
        return {}

    def factory():
        name = actor.get()
        return MappingModel(
            [],
            True,
            {"mappings": [{"filename": name, "kind": "tv", "episode": 1 if name == "left" else 2, "confidence": 0.9}]},
        )

    service = EpisodeMappingService(cache, settings, factory)

    def work(name):
        actor.set(name)

        def check():
            assert actor.get() == name

        local = {"files": [{"kind": "video", "name": name}]}
        with external_execution(check):
            service.resolve_low_confidence_episode_mappings(local, [{"sort": 1}, {"sort": 2}], [], {"id": 9})
        return local["files"][0]["episode"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(work, "left")
        right = pool.submit(work, "right")
        assert (left.result(timeout=3), right.result(timeout=3)) == (1, 2)
    assert len(cache.rows) == 2


def test_mapping_capture_refuses_facades_and_remote_archive_contains_real_tool(tmp_path: Path) -> None:
    import importlib.util
    import os
    import tarfile

    root = Path(__file__).resolve().parents[1]
    tool = root / "tools/catalog_mapping_parity_capture.py"
    result = subprocess.run(
        [sys.executable, str(tool), "--source-root", str(root), "--output", str(tmp_path / "invalid.json")],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0 and not (tmp_path / "invalid.json").exists()
    spec = importlib.util.spec_from_file_location("mapping_archive_runner", root / "tools/run_remote_backend_tests.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    archive = tmp_path / "snapshot.tar.gz"
    runner.build_archive(archive)
    with tarfile.open(archive) as package:
        actual = package.extractfile("tools/catalog_mapping_parity_capture.py")
        assert actual is not None and actual.read() == tool.read_bytes()
