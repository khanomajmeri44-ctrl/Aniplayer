from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.subscriptions.browse import SubscriptionBrowseService
from runtime_test_support import graph_for, install_catalog_transport
from subscription_browse_parity_scenarios import Inputs, observations


def make(inputs):
    catalog = SimpleNamespace(
        **{
            name: (lambda *a, _name=name, **k: inputs.call(_name, *a, **k))
            for name in [
                "detail",
                "calendar",
                "search",
                "hydrate_detail_bangumi_from_cache",
                "prefetch_cards",
                "prefetch_calendar_assets",
            ]
        }
    )
    return SubscriptionBrowseService(
        catalog=lambda: catalog,
        cache=inputs,
        selection=inputs.selection,
        feed=lambda *a, **k: inputs.call("feed_items", *a, **k),
        scheduler=inputs,
    )


def test_browse_matches_actual_unmigrated_owner():
    expected = json.loads((Path(__file__).parent / "fixtures/subscription_browse_parity_transcript.json").read_text())
    assert json.loads(json.dumps(observations(make), ensure_ascii=False)) == expected


@pytest.mark.parametrize("method", ["detail", "calendar", "search", "hydrate_detail_bangumi_from_cache", "feed_items"])
@pytest.mark.parametrize("fails", [False, True])
def test_late_results_and_errors_cannot_bypass_revocation(method, fails):
    inputs = Inputs({"cache": {"mikan_detail/7": {"bangumi": {"id": 9}}}})
    original = inputs.call
    active = [True]

    def callback(name, *a, **k):
        if name == method:
            active[0] = False
            if fails:
                raise OSError("late error")
        return original(name, *a, **k)

    inputs.call = callback
    owner = make(inputs)

    def check():
        if not active[0]:
            raise InterruptedError("revoked browse")

    calls = {
        "detail": lambda: owner.mikan_detail_payload(7),
        "calendar": owner.mikan_calendar_payload,
        "search": lambda: owner.mikan_search_payload("Show"),
        "hydrate_detail_bangumi_from_cache": lambda: owner.enrich_mikan_cards([{"id": 7}], network=False),
        "feed_items": lambda: owner.mikan_detail_payload(7, 2),
    }
    with pytest.raises(InterruptedError, match="revoked browse"), external_execution(check):  # noqa: SIM117
        with pytest.raises(InterruptedError, match="revoked browse"):
            calls[method]()
    assert not any(row[0] == "set" for row in inputs.trace)


def test_prefetch_duplicate_context_and_shutdown():
    inputs = Inputs()
    owner = make(inputs)
    checks = []
    with external_execution(lambda: checks.append("original")):
        assert owner.start_mikan_items_prefetch([{"id": 7}])
        assert not owner.start_mikan_items_prefetch([{"id": 7}])
    assert owner.prefetching_keys == {"items:7"}
    inputs.callbacks[0]()
    assert not owner.prefetching_keys
    assert "prefetch_cards" in [row[0] for row in inputs.trace]
    assert checks
    assert owner.start_mikan_items_prefetch([{"id": 7}])
    owner.close()
    before = len(inputs.trace)
    inputs.callbacks[1]()
    assert len(inputs.trace) == before
    assert not owner.prefetching_keys
    with pytest.raises(InterruptedError):
        owner.start_mikan_asset_prefetch()


def test_scheduling_failure_releases_reserved_key():
    inputs = Inputs()
    owner = make(inputs)

    def fails(callback):
        raise OSError("cannot start thread")

    inputs.start = fails
    with pytest.raises(OSError, match="cannot start"):
        owner.start_mikan_items_prefetch([{"id": 7}])
    assert not owner.prefetching_keys


@pytest.mark.parametrize("sink", ["detail", "hydrate_detail_bangumi_from_cache", "feed_items"])
def test_interrupt_is_propagated_instead_of_becoming_public_error(sink):
    inputs = Inputs({"cache": {"mikan_detail/7": {"bangumi": {"id": 9}}}})
    original = inputs.call

    def stop(method, *a, **k):
        if method == sink:
            raise InterruptedError("task stopped")
        return original(method, *a, **k)

    inputs.call = stop
    owner = make(inputs)
    with pytest.raises(InterruptedError, match="task stopped"):
        if sink == "hydrate_detail_bangumi_from_cache":
            owner.enrich_mikan_cards([{"id": 7}], network=False)
        else:
            owner.mikan_detail_payload(7, 2)


def test_two_concurrent_prefetches_keep_their_execution_contexts():
    from contextvars import ContextVar

    identity = ContextVar("browse-test-identity", default="")
    seen = []
    inputs = Inputs()
    owner = make(inputs)
    original = inputs.call
    barrier = threading.Barrier(2)

    def traced(method, *a, **k):
        if method == "prefetch_cards":
            barrier.wait(timeout=3)
            seen.append((a[0][0]["id"], identity.get()))
        return original(method, *a, **k)

    inputs.call = traced
    for number in [1, 2]:
        token = identity.set(str(number))
        try:
            with external_execution(
                lambda n=str(number): pytest.fail("context leaked") if identity.get() != n else None
            ):
                assert owner.start_mikan_items_prefetch([{"id": number}])
        finally:
            identity.reset(token)
    workers = [threading.Thread(target=callback) for callback in inputs.callbacks]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=4)
        assert not worker.is_alive()
    assert sorted(seen) == [(1, "1"), (2, "2")]
    assert not owner.prefetching_keys


def test_runtime_uses_fixed_new_browse_owner_and_fresh_provider(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = runtime.subscription_browse
        monitor = graph_for(runtime)
        assert owner is monitor.subscription_browse
        assert owner.selection is runtime.subscription_selection
        first = owner.catalog()
        runtime.refresh_clients()
        assert runtime.subscription_browse is owner
        assert owner.catalog() is monitor.clients.catalog
        assert owner.catalog() is not first
        assert not hasattr(runtime, "_monitor")
        assert type(owner.catalog()).__module__ == "ab_monitor.mikan.service"
        scheduled = []
        monkeypatch.setattr(owner.scheduler, "start", scheduled.append)
        monkeypatch.setattr(monitor.clients.catalog, "search", lambda *a, **k: {"items": [{"id": 7}]})
        assert owner.mikan_search_payload("Show")["fast_results"]
        assert len(scheduled) == 1
        runtime.close()
        scheduled[0]()
        assert not owner.prefetching_keys
    finally:
        runtime.close()


def test_independent_child_reads_actual_sqlite_without_old_core(tmp_path):
    root = Path(__file__).resolve().parents[1]
    program = r"""
import hashlib,sys
from types import SimpleNamespace
from typing import ClassVar
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions.browse import SubscriptionBrowseService
path=Path(sys.argv[1])/'state.db';repo=StateRepository(path);repo.initialize()
repo.set_cache('mikan_detail','7',{'bangumi':{'id':9,'rating_score':8},'groups':[{}]})
class Cache:
 def get_any(self,n,k):return repo.get_cache_entry(n,k)['value'] if repo.get_cache_entry(n,k) else None
 def set(self,*args):raise AssertionError('read path wrote')
class Scheduler:
 def start(self,*args):raise AssertionError('unexpected prefetch')
catalog=SimpleNamespace(hydrate_detail_bangumi_from_cache=lambda d:d)
selection=SimpleNamespace()
owner=SubscriptionBrowseService(catalog=lambda:catalog,cache=Cache(),selection=selection,feed=lambda *a,**k:[],scheduler=Scheduler())
before=hashlib.sha256(path.read_bytes()).hexdigest()
for _ in range(100):assert owner.enrich_mikan_cards([{'id':7}],network=False)[0]['rating_state']=='ready'
assert hashlib.sha256(path.read_bytes()).hexdigest()==before
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
owner.close()
"""
    subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
        check=True,
    )


def test_capture_refuses_migrated_facade_and_is_in_remote_archive(tmp_path):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "tools/subscription_browse_parity_capture.py"),
            "--source-root",
            str(root),
            "--output",
            str(tmp_path / "capture.json"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and "Refuse migrated facade" in result.stderr
    import runpy

    runner = runpy.run_path(str(root / "tools/run_remote_backend_tests.py"))
    assert "tools/subscription_browse_parity_capture.py" in runner["ARCHIVE_FILES"]


@pytest.mark.parametrize("loss", ["cancel", "recover", "shutdown"])
def test_real_prefetch_fences_cache_after_cancel_reclaim_or_shutdown(tmp_path, monkeypatch, loss):
    import io
    import time

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    role = runtime.jobs.legacy
    actor = JobActor("owner")
    row = role.submission.submit(JobSubmission("subscribe", "fixture", actor)).job
    claim = role.execution.claim(row["id"])
    context = role.execution.execution_context(row["id"], claim.token)
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    remote = "https://mikanani.me/browse-test.png"
    original = graph_for(runtime).clients.catalog.prefetch_cards

    def tracked(*a, **k):
        try:
            return original(*a, **k)
        finally:
            done.set()

    class Response(io.BytesIO):
        headers: ClassVar[dict[str, str]] = {"Content-Type": "image/png"}

        def read(self, *a):
            entered.set()
            assert release.wait(3)
            return super().read(*a)

    monkeypatch.setattr(graph_for(runtime).clients.catalog, "prefetch_cards", tracked)
    install_catalog_transport(runtime, SimpleNamespace(open=lambda *a, **k: Response(b'image bytes')))
    try:
        with external_execution(context.checkpoint, context.commit):
            assert runtime.subscription_browse.start_mikan_items_prefetch(
                [{"id": 7, "cover": remote}], include_details=False
            )
        assert entered.wait(3)
        if loss == "cancel":
            runtime.jobs.web.control.job_action({"job_id": row["id"], "action": "cancel"}, actor)
        elif loss == "recover":
            role.execution.invalidate_execution(row["id"], claim.token)
            runtime.jobs.maintenance.recover_stale()
            replacement = role.execution.claim(row["id"])
            assert replacement.ok and replacement.token != claim.token
        else:
            runtime.subscription_browse.close()
        release.set()
        assert done.wait(3)
        deadline = time.monotonic() + 1
        while runtime.subscription_browse.prefetching_keys and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not runtime.subscription_browse.prefetching_keys
        assert not graph_for(runtime).clients.covers.image_cache_path(remote).exists()
        assert runtime.repository.get_cache_entry("mikan_detail", "7") is None
    finally:
        release.set()
        runtime.close()


def test_actual_reclaimed_execution_rejects_hydration_cache_write(tmp_path):
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    cache = SqliteCacheAdapter(repo)
    cache.set("mikan_detail", "7", {"bangumi": {"id": 9}})
    jobs = BackgroundJobService(SqliteJobStore(repo, tmp_path / "jobs.lock"))
    row = jobs.submit(JobSubmission("subscribe", "fixture", JobActor("owner"))).job
    claim = jobs.claim(row["id"])
    context = jobs.execution_context(row["id"], claim.token)
    owner = make(Inputs({"hydrated": {"bangumi": {"id": 9, "rating_score": 8}}}))
    owner.cache = cache

    def reclaim(callback):
        jobs.recover_after_restart(requeue=True)
        assert jobs.claim(row["id"]).ok
        return context.commit(callback)

    try:
        with pytest.raises(ExecutionLost), external_execution(context.checkpoint, reclaim):  # noqa: SIM117
            with pytest.raises(ExecutionLost):
                owner.enrich_mikan_cards([{"id": 7}], network=False)
        assert repo.get_cache_entry("mikan_detail", "7")["value"] == {"bangumi": {"id": 9}}
    finally:
        repo.engine.dispose()


class _SyncRatingScheduler:
    """同步记录并执行回调的调度器, 便于断言单飞键与回调内容。"""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.callbacks: list = []

    def start(self, callback):
        self.callbacks.append(callback)
        callback()
        return True


def test_calendar_payload_schedules_rating_refresh_when_due():
    from ab_monitor.subscriptions.browse import SubscriptionBrowseService

    runs: list[dict] = []

    class FakeRefresher:
        def __init__(self) -> None:
            self.is_due = True

        def due(self) -> bool:
            return self.is_due

        def run_pass(self):
            runs.append({"ok": True})
            return {"refreshed": 1}

    catalog = SimpleNamespace(
        calendar=lambda **k: {"ok": True, "items": [{"id": 5, "title": "番剧"}]},
        hydrate_detail_bangumi_from_cache=lambda payload: payload,
        prefetch_calendar_assets=lambda **k: {"covers": 0, "details": 0},
    )
    scheduler = _SyncRatingScheduler()
    refresher = FakeRefresher()
    owner = SubscriptionBrowseService(
        catalog=lambda: catalog,
        cache=SimpleNamespace(get_any=lambda *_a: None, set=lambda *_a: None),
        selection=SimpleNamespace(default_rss_filters=lambda: [], follow_requirements_default=lambda: ""),
        feed=lambda *a, **k: [],
        scheduler=scheduler,
        rating_refresh=refresher,
    )

    owner.mikan_calendar_payload(day="Mon")

    assert runs == [{"ok": True}], "冷却到期时日历载荷应触发一轮评分刷新(后台线程内执行)"
    assert owner.prefetching_keys == set(), "同步调度器执行完后单飞键应释放"

    refresher.is_due = False
    owner.mikan_calendar_payload(day="Mon")
    assert len(runs) == 1, "冷却期内不得重复调度"


def test_calendar_payload_without_refresher_keeps_legacy_behavior():
    from ab_monitor.subscriptions.browse import SubscriptionBrowseService

    catalog = SimpleNamespace(
        calendar=lambda **k: {"ok": True, "items": [{"id": 5, "title": "番剧"}]},
        hydrate_detail_bangumi_from_cache=lambda payload: payload,
        prefetch_calendar_assets=lambda **k: {"covers": 0, "details": 0},
    )
    scheduler = _SyncRatingScheduler()
    owner = SubscriptionBrowseService(
        catalog=lambda: catalog,
        cache=SimpleNamespace(get_any=lambda *_a: None, set=lambda *_a: None),
        selection=SimpleNamespace(default_rss_filters=lambda: [], follow_requirements_default=lambda: ""),
        feed=lambda *a, **k: [],
        scheduler=scheduler,
    )

    payload = owner.mikan_calendar_payload(day="Mon")

    assert payload["items"][0]["rating_state"] == "pending", "未注入刷新器时行为与旧版完全一致(parity 安全)"
    assert len(scheduler.callbacks) == 1, "只有既有的资源预取被调度"
