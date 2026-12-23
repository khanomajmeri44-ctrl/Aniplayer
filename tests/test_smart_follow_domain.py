from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from threading import Barrier, Event

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.subscriptions.queue import CacheSmartFollowStore, SmartFollowQueueService
from runtime_test_support import graph_for
from smart_follow_parity_scenarios import QueueCache, observations


def test_queue_replays_original_results_submissions_and_writes():
    def make(cache, clock, subscribe, requirements, filters, begin):
        return SmartFollowQueueService(
            CacheSmartFollowStore(cache),
            subscribe=subscribe,
            requirements=requirements,
            filters=filters,
            begin_commit=begin,
            timestamp=clock.iso,
            clock=clock.epoch,
        )

    expected = json.loads((Path(__file__).parent / "fixtures/smart_follow_parity_transcript.json").read_text())
    assert observations(make) == expected





def service_for(cache, subscribe=lambda payload: {"waiting": False}, **options):
    return SmartFollowQueueService(
        CacheSmartFollowStore(cache),
        subscribe=subscribe,
        requirements=lambda: "1080p 中文",
        filters=lambda: ["720"],
        **options,
    )


def test_queue_independent_process_records_and_processes_real_sqlite_without_old_core(tmp_path):
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.subscriptions.queue import CacheSmartFollowStore,SmartFollowQueueService
repo=StateRepository(Path(sys.argv[1]));repo.initialize()
service=SmartFollowQueueService(CacheSmartFollowStore(SqliteCacheAdapter(repo)),subscribe=lambda p:{'waiting':True,'message':'wait'},requirements=lambda:'HD',filters=lambda:[])
service.add_smart_follow_wait({'id':7,'title':'title'},'HD',[],'wait')
assert service.process_smart_follow_queue()=={'checked':1,'submitted':0,'waiting':1,'errors':[]}
value=repo.get_cache_entry('smart_follow','queue')['value']
assert value['7']['attempts']==1 and value['7']['last_message']=='wait'
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
repo.engine.dispose()
"""
    subprocess.run(
        [sys.executable, "-c", program, str(tmp_path / "state.db")],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
        check=True,
    )


@pytest.mark.parametrize("fails", [False, True])
def test_queue_revoked_subscriber_does_not_rewrite_or_degrade_into_retry(fails):
    trace = []
    original = {"7": {"mikan_bangumi_id": 7, "attempts": 2}}
    cache = QueueCache(original, trace)
    active = [True]

    def subscribe(payload):
        active[0] = False
        if fails:
            raise OSError("late response error")
        return {"waiting": False}

    def check():
        if not active[0]:
            raise InterruptedError("queue execution lost")

    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - check inside active scope
        with pytest.raises(InterruptedError, match="queue execution lost"):
            service_for(cache, subscribe).process_smart_follow_queue()
    assert trace == [] and cache.rows[("smart_follow", "queue")] == original


def test_queue_interrupted_subscriber_is_not_stored_as_ordinary_error():
    trace = []
    cache = QueueCache({"7": {"mikan_bangumi_id": 7}}, trace)

    def stop(payload):
        raise InterruptedError("stop worker")

    with pytest.raises(InterruptedError, match="stop worker"):
        service_for(cache, stop).process_smart_follow_queue()
    assert trace == []


@pytest.mark.parametrize("result", [{"waiting": False}, {"waiting": True, "message": "old wait"}])
def test_queue_stale_result_preserves_replaced_same_entry_and_other_new_entry(tmp_path, result):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    cache = SqliteCacheAdapter(repo)
    original = {"7": {"mikan_bangumi_id": 7, "title": "old"}}
    repo.set_cache("smart_follow", "queue", original)
    successor = {
        "7": {"mikan_bangumi_id": 7, "title": "new", "created_at": "later"},
        "8": {"title": "other", "extension": True},
    }

    def subscribe(payload):
        cache.set("smart_follow", "queue", successor)
        return result

    try:
        service_for(cache, subscribe).process_smart_follow_queue()
        assert repo.get_cache_entry("smart_follow", "queue")["value"] == successor
    finally:
        repo.engine.dispose()


def test_queue_network_call_releases_store_lock_and_preserves_parallel_addition(tmp_path):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    processor = service_for(SqliteCacheAdapter(repo))
    writer = service_for(SqliteCacheAdapter(repo))
    processor.add_smart_follow_wait({"id": 7}, "HD", [], "wait")
    with ThreadPoolExecutor(max_workers=1) as pool:

        def subscribe(payload):
            # The second writer must complete while the network port is active.
            future = pool.submit(writer.add_smart_follow_wait, {"id": 8}, "HD", [], "new")
            future.result(timeout=2)
            return {"waiting": False}

        processor.subscribe = subscribe
        try:
            assert processor.process_smart_follow_queue()["submitted"] == 1
            stored = repo.get_cache_entry("smart_follow", "queue")["value"]
            assert set(stored) == {"8"} and stored["8"]["last_message"] == "new"
        finally:
            repo.engine.dispose()


def test_queue_rejected_commit_never_changes_storage():
    trace = []
    cache = QueueCache(None, trace)

    def reject(callback):
        raise InterruptedError("record belongs to successor")

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError, match="successor"):
        service_for(cache).add_smart_follow_wait({"id": 7}, "HD", [], "wait")
    assert trace == [] and cache.rows[("smart_follow", "queue")] is None


def test_queue_actual_cache_file_lock_wait_cancel_does_not_publish(tmp_path):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.services.locks import ProcessFileRLock

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    holder, writer = SqliteCacheAdapter(repo), SqliteCacheAdapter(repo)
    waiting, canceled = Event(), Event()

    class ObservedLock(ProcessFileRLock):
        def _acquire_file(self, handle, deadline):
            waiting.set()
            super()._acquire_file(handle, deadline)

    writer.process_lock = ObservedLock(writer.process_lock.path)

    def write():
        def check():
            if canceled.is_set():
                raise InterruptedError("queue lock wait canceled")

        with external_execution(check):
            service_for(writer).add_smart_follow_wait({"id": 7}, "HD", [], "wait")

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with holder.process_lock:
                pending = pool.submit(write)
                assert waiting.wait(2)
                assert not pending.done()
                canceled.set()
            with pytest.raises(InterruptedError, match="queue lock wait canceled"):
                pending.result(timeout=3)
        assert repo.get_cache_entry("smart_follow", "queue") is None
    finally:
        repo.engine.dispose()


def test_shared_queue_service_keeps_two_thread_clock_and_check_contexts(tmp_path):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    actor = ContextVar("queue_actor")
    start = Barrier(2)
    service = service_for(SqliteCacheAdapter(repo), timestamp=actor.get)

    def write(key):
        token = actor.set(str(key))

        def check():
            assert actor.get() == str(key)

        try:
            with external_execution(check):
                start.wait(timeout=2)
                service.add_smart_follow_wait({"id": key}, "HD", [], "wait")
        finally:
            actor.reset(token)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write, key) for key in [7, 8]]
            for future in futures:
                future.result(timeout=5)
        stored = repo.get_cache_entry("smart_follow", "queue")["value"]
        assert set(stored) == {"7", "8"}
        for key in stored:
            assert stored[key]["created_at"] == stored[key]["last_checked_at"] == key
    finally:
        repo.engine.dispose()


def test_runtime_queue_and_snapshot_use_one_new_owner_after_refresh(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.follow_queue
        monitor = graph_for(runtime)
        assert service is monitor.follow_queue
        runtime.refresh_clients()
        assert service is runtime.follow_queue is monitor.follow_queue
        service.add_smart_follow_wait({"id": 7}, "HD", [], "wait")
        assert not hasattr(runtime, "_monitor")
        assert runtime.catalog_snapshot.waiting_queue.__self__ is service
        assert runtime.catalog_snapshot.process_queue.__self__ is service
        assert runtime.catalog_snapshot.waiting_queue() == service.public_smart_follow_queue()
        assert runtime.catalog_snapshot.waiting_queue()[0]["mikan_bangumi_id"] == 7
        assert runtime.catalog_snapshot.process_queue(0) == {"checked": 0, "submitted": 0, "waiting": 0, "errors": []}
    finally:
        runtime.close()


def test_queue_actual_reclaimed_job_cannot_publish_after_token_replacement(tmp_path):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repo, tmp_path / "jobs.lock"))
    identifier = jobs.submit(JobSubmission("subscribe", "fixture", JobActor("owner"))).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    service = service_for(SqliteCacheAdapter(repo))

    def reclaim(callback):
        jobs.recover_after_restart(requeue=True)
        assert jobs.claim(identifier).ok
        return context.commit(callback)

    try:
        with pytest.raises(ExecutionLost), external_execution(context.checkpoint, reclaim):  # noqa: SIM117 - prove failure inside scope
            with pytest.raises(ExecutionLost):
                service.add_smart_follow_wait({"id": 7}, "HD", [], "wait")
        assert repo.get_cache_entry("smart_follow", "queue") is None
    finally:
        repo.engine.dispose()


def test_failed_queue_store_update_rechecks_execution_authority():
    active = [True]

    class Store:
        def read(self):
            return {}

        def replace(self, value):
            raise AssertionError("not replacing")

        def update(self, mutate):
            active[0] = False
            raise OSError("late store failure")

    def check():
        if not active[0]:
            raise InterruptedError("store lost queue authority")

    service = SmartFollowQueueService(Store(), subscribe=lambda p: {}, requirements=lambda: "", filters=lambda: [])
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - prove failure before exit
        with pytest.raises(InterruptedError, match="store lost queue authority"):
            service.add_smart_follow_wait({"id": 7}, "HD", [], "wait")


def test_queue_two_real_processes_do_not_lose_concurrent_additions(tmp_path):
    import time

    from ab_monitor.repositories.state import StateRepository

    root = Path(__file__).resolve().parents[1]
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    repo.set_cache("smart_follow", "queue", {"history": {"extension": True}})
    repo.set_cache("unrelated", "queue", {"keep": True})
    program = """
import sys,time
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.subscriptions.queue import CacheSmartFollowStore,SmartFollowQueueService
folder=Path(sys.argv[1]);actor=sys.argv[2]
repo=StateRepository(folder/'state.db');repo.initialize()
service=SmartFollowQueueService(CacheSmartFollowStore(SqliteCacheAdapter(repo)),subscribe=lambda p:{},requirements=lambda:'HD',filters=lambda:[])
(folder/('ready-'+actor)).write_text('ready');deadline=time.monotonic()+10
while not (folder/'start').exists():
    assert time.monotonic()<deadline
    time.sleep(.01)
offset=0 if actor=='left' else 100
for n in range(1,16):service.add_smart_follow_wait({'id':n+offset,'title':actor},'HD',[],'wait')
repo.engine.dispose()
"""
    children = [
        subprocess.Popen(
            [sys.executable, "-c", program, str(tmp_path), actor],
            cwd=root,
            env=dict(os.environ, PYTHONPATH=str(root / "backend")),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for actor in ["left", "right"]
    ]
    try:
        deadline = time.monotonic() + 10
        while not all((tmp_path / ("ready-" + actor)).exists() for actor in ["left", "right"]):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        (tmp_path / "start").write_text("start")
        for child in children:
            output, error = child.communicate(timeout=15)
            assert child.returncode == 0, (output, error)
        stored = repo.get_cache_entry("smart_follow", "queue")["value"]
        assert set(stored) == {"history", *(str(n) for n in [*range(1, 16), *range(101, 116)])}
        assert stored["history"] == {"extension": True}
        assert repo.get_cache_entry("unrelated", "queue")["value"] == {"keep": True}
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.communicate()
        repo.engine.dispose()


def test_runtime_queue_read_paths_execute_zero_sql_writes(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        repo = runtime.repository
        original = {"7": {"mikan_bangumi_id": 7, "title": "old", "extension": {"keep": True}}}
        repo.set_cache("smart_follow", "queue", original)
        writes = []

        def observe(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
                writes.append(statement)

        event.listen(repo.engine, "before_cursor_execute", observe)
        try:
            for _ in range(100):
                value = runtime.follow_queue.smart_follow_queue()
                value["7"]["extension"]["keep"] = False
                runtime.follow_queue.public_smart_follow_queue()
                result = runtime.follow_queue.waiting_follow_response({"id": 7}, "HD", [], [], True, "wait")
                assert not result["queued"]
        finally:
            event.remove(repo.engine, "before_cursor_execute", observe)
        assert writes == [] and repo.get_cache_entry("smart_follow", "queue")["value"] == original
    finally:
        runtime.close()


def test_queue_capture_rejects_migrated_facade_and_archive_contains_tool(tmp_path):
    import runpy
    import tarfile

    root = Path(__file__).resolve().parents[1]
    tool = root / "tools/smart_follow_parity_capture.py"
    result = subprocess.run(
        [sys.executable, str(tool), "--source-root", str(root), "--output", str(tmp_path / "invalid.json")],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
    )
    assert result.returncode != 0 and not (tmp_path / "invalid.json").exists()
    assert b"Refuse migrated facade" in result.stderr
    runner = runpy.run_path(str(root / "tools/run_remote_backend_tests.py"))
    archive = tmp_path / "snapshot.tar.gz"
    runner["build_archive"](archive)
    with tarfile.open(archive) as package:
        actual = package.extractfile("tools/smart_follow_parity_capture.py")
        assert actual is not None and actual.read() == tool.read_bytes()
