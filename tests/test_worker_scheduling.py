"""Bounded Worker control paths, independent from network and production data."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.integrations.capabilities import LegacyStatusRefreshAdapter
from ab_monitor.repositories.state import StateRepository
from ab_monitor.worker_scheduling import MaintenanceLane, PeriodicSpec, RefreshController


def wait_for(predicate, timeout=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


def repository(tmp_path):
    store = StateRepository(tmp_path / "test.db")
    store.initialize()
    return store


def test_agent_followup_retry_enqueues_missing_and_skips_existing():
    from ab_monitor.worker import Worker

    row = {
        "id": "fetch-1",
        "status": "succeeded",
        # 真实 job 存储使用 ISO 字符串; 旧测试只覆盖数字时间戳。
        "completed_at": "2026-11-07T01:00:00+00:00",
        "payload": {"agent_followup": {"owner_id": "owner", "thread_id": "thread"}},
    }

    class Queries:
        @staticmethod
        def find(_predicate, **_kwargs):
            return [row]

    worker = Worker.__new__(Worker)
    worker.last_agent_followup_retry = 0.0
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=Queries()))
    worker.agent = SimpleNamespace(
        repository=SimpleNamespace(get_agent_run_by_action=lambda *_args: None)
    )
    calls: list[tuple[str, int]] = []
    worker._enqueue_agent_fetch_followup = (  # type: ignore[method-assign]
        lambda job_id, _row, **kwargs: calls.append((job_id, int(kwargs.get("attempt") or 0)))
    )
    Worker.retry_agent_fetch_followups(worker)
    assert calls == [("fetch-1", 0)]

    worker.last_agent_followup_retry = 0.0
    worker.agent.repository.get_agent_run_by_action = lambda *_args: {"status": "completed"}  # type: ignore[attr-defined]
    Worker.retry_agent_fetch_followups(worker)
    assert calls == [("fetch-1", 0)]

    worker.last_agent_followup_retry = 0.0

    def failed_then_missing(_owner, key):
        return {"status": "failed"} if key == "agent-followup:fetch-1" else None

    worker.agent.repository.get_agent_run_by_action = failed_then_missing  # type: ignore[attr-defined]
    Worker.retry_agent_fetch_followups(worker)
    assert calls[-1] == ("fetch-1", 1)


def test_agent_followup_retry_batches_pending_not_newest_processed():
    from ab_monitor.worker import Worker

    rows = []
    for index in range(51):
        rows.append({
            "id": f"fetch-{index}",
            "status": "succeeded",
            "completed_at": f"2026-11-07T01:{index:02d}:00+00:00",
            "payload": {"agent_followup": {"owner_id": "owner", "thread_id": "thread"}},
        })

    class Queries:
        @staticmethod
        def find(_predicate, **_kwargs):
            return rows

    worker = Worker.__new__(Worker)
    worker.last_agent_followup_retry = 0.0
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=Queries()))

    def existing(_owner, key):
        return None if key == "agent-followup:fetch-0" else {"status": "completed"}

    worker.agent = SimpleNamespace(
        repository=SimpleNamespace(get_agent_run_by_action=existing)
    )
    calls: list[tuple[str, int]] = []
    worker._enqueue_agent_fetch_followup = (  # type: ignore[method-assign]
        lambda job_id, _row, **kwargs: calls.append((job_id, int(kwargs.get("attempt") or 0)))
    )

    Worker.retry_agent_fetch_followups(worker)

    assert calls == [("fetch-0", 0)]


def test_refresh_tick_returns_without_waiting_and_timeout_is_final(tmp_path):
    repo = repository(tmp_path)
    release, entered = threading.Event(), threading.Event()
    checks = ContextExternalExecution()
    published = []
    calls = []
    def run():
        entered.set()
        release.wait(5)
        checks.commit(lambda: published.append("late"))
    refresh = LegacyStatusRefreshAdapter(lambda: 10, lambda: calls.append("begin"), run, lambda: None)
    stop = threading.Event()
    control = RefreshController(refresh, repo, stop, deadline_seconds=0.05)
    try:
        before = time.monotonic()
        control.tick()
        assert time.monotonic() - before < 0.25
        assert entered.wait(1)
        time.sleep(0.06)
        control.tick()
        state = json.loads(repo.get_meta("refresh_state"))
        assert state["timed_out"] and not state["ok"]
        control.tick()
        assert calls == ["begin"]
        release.set()
        wait_for(lambda: not control.alive())
        control.tick()
        assert published == []
        assert json.loads(repo.get_meta("refresh_state")) == state
    finally:
        release.set()
        control.stop()
        control.join(1)


def test_refresh_direct_exception_is_failure_not_success(tmp_path):
    repo = repository(tmp_path)
    def run():
        raise RuntimeError("private credential should not be logged")
    refresh = LegacyStatusRefreshAdapter(lambda: 10, lambda: True, run, lambda: None)
    control = RefreshController(refresh, repo, threading.Event())
    control.tick()
    wait_for(lambda: not control.alive())
    control.tick()
    record = json.loads(repo.get_meta("refresh_state"))
    assert not record["ok"] and not record["timed_out"]
    assert "RuntimeError" in record["error"]
    assert "credential" not in record["error"]


def test_qb_completion_requests_a_refresh_without_waiting_for_periodic_interval(tmp_path):
    from ab_monitor.worker import Worker

    repo = repository(tmp_path)
    calls = []
    refresh = LegacyStatusRefreshAdapter(lambda: 3600, lambda: True, lambda: calls.append("published"), lambda: None)
    control = RefreshController(refresh, repo, threading.Event(), clock=lambda: 100)
    control.last_refresh = 100
    worker = Worker.__new__(Worker)
    worker.qb_completion_scans = SimpleNamespace(run_once=lambda: {"newly": 1})
    worker.refresh_controller = control

    control.tick()
    assert not calls
    worker.schedule_qb_completion_scans()
    control.tick()
    wait_for(lambda: not control.alive())
    assert calls == ["published"]
    control.tick()
    assert calls == ["published"]


def test_qb_completion_detection_runs_while_other_maintenance_is_blocked(tmp_path):
    from ab_monitor.services.qb_scan_bridge import CompletionScanTracker
    from ab_monitor.worker import Worker

    repo = repository(tmp_path)
    entered, release, seeded, refresh = (threading.Event() for _ in range(4))
    stop = threading.Event()
    worker = Worker.__new__(Worker)
    worker.stop_event = stop
    worker.QB_COMPLETION_POLL_SECONDS = 0.01
    scan_roots = []

    def block_maintenance():
        entered.set()
        release.wait(5)

    rows = [{"hash": "a" * 40, "state": "downloading", "save_path": "/downloads/Show"}]

    def list_torrents():
        snapshot = [dict(row) for row in rows]
        seeded.set()
        return snapshot

    worker.qb_completion_scans = CompletionScanTracker(
        list_torrents, lambda: [{"id": 1, "downloader_path": "/downloads"}], scan_roots.append,
        min_interval_seconds=worker.QB_COMPLETION_POLL_SECONDS,
    )
    worker.refresh_controller = SimpleNamespace(request_soon=refresh.set)
    worker.media_watcher = SimpleNamespace(start=lambda: None)
    lane = MaintenanceLane(repo, "worker", stop, (PeriodicSpec("blocked-provider", block_maintenance),))
    try:
        assert lane.tick()
        assert entered.wait(1)
        worker._start_media_watchers()
        assert seeded.wait(1)
        rows[0]["state"] = "pausedUP"
        assert refresh.wait(1)
        assert scan_roots == [[1]]
        assert lane.alive()
    finally:
        release.set()
        stop.set()
        lane.join(1)
        thread = getattr(worker, "qb_completion_thread", None)
        if thread is not None:
            thread.join(1)
            assert not thread.is_alive()


def test_lane_single_flight_keeps_order_and_never_queues_rounds(tmp_path):
    repo = repository(tmp_path)
    entered, release = threading.Event(), threading.Event()
    order = []
    def first():
        order.append("first")
        entered.set()
        release.wait(5)
    lane = MaintenanceLane(repo, "worker", threading.Event(), (
        PeriodicSpec("first", first), PeriodicSpec("second", lambda: order.append("second")),
    ))
    try:
        assert lane.tick()
        assert entered.wait(1)
        for _ in range(100):
            before = time.monotonic()
            assert not lane.tick()
            assert time.monotonic() - before < 0.25
        release.set()
        wait_for(lambda: not lane.alive())
        assert order == ["first", "second"]
    finally:
        release.set()
        lane.stop()
        lane.join(1)


@pytest.mark.parametrize("stop_kind", ["worker", "lease"])
def test_lane_stop_or_lease_loss_rejects_raw_sqlite_write_and_next_phase(tmp_path, stop_kind):
    repo = repository(tmp_path)
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()
    after = []
    def late():
        entered.set()
        release.wait(5)
        # Raw repository writes must be fenced too, not only external adapters.
        repo.set_meta("late-business-write", "bad")
    lane = MaintenanceLane(repo, "worker", stop, (
        PeriodicSpec("late", late), PeriodicSpec("after", lambda: after.append(True)),
    ))
    try:
        lane.tick()
        assert entered.wait(1)
        if stop_kind == "worker":
            stop.set()
        else:
            repo.release_lease(lane.lease_key, lane.lease_owner)
            assert repo.acquire_lease(lane.lease_key, "new-worker", 120)
        release.set()
        wait_for(lambda: not lane.alive())
        assert repo.get_meta("late-business-write") == ""
        assert after == []
    finally:
        release.set()
        lane.stop()
        lane.join(1)


def test_lane_contends_across_workers_and_continues_after_plain_error(tmp_path):
    repo = repository(tmp_path)
    entered, release = threading.Event(), threading.Event()
    after = []
    def fail():
        raise ValueError("test")
    def block():
        entered.set()
        release.wait(5)
    a = MaintenanceLane(repo, "a", threading.Event(), (
        PeriodicSpec("fail", fail), PeriodicSpec("block", block),
        PeriodicSpec("after", lambda: after.append("a")),
    ))
    b = MaintenanceLane(repo, "b", threading.Event(), (PeriodicSpec("b", lambda: after.append("b")),))
    try:
        assert a.tick()
        assert entered.wait(1)
        assert not b.tick()
        release.set()
        wait_for(lambda: not a.alive())
        assert after == ["a"]
    finally:
        release.set()
        a.stop()
        b.stop()
        a.join(1)
        b.join(1)


def test_periodic_policies_reject_duplicate_or_invalid_specs(tmp_path):
    repo = repository(tmp_path)
    with pytest.raises(ValueError):
        MaintenanceLane(repo, "a", threading.Event(), (PeriodicSpec("a", lambda: None), PeriodicSpec("a", lambda: None)))
    with pytest.raises(ValueError):
        PeriodicSpec("", lambda: None)


PERIODIC_NAMES = (
    'proxy_config', 'proxy_core_health', 'prefetch', 'credits_prefetch', 'media_cover_prefetch',
    'media_scan_schedule', 'media_fetch_scan_retry', 'quality_analysis_schedule', 'agent_follow_schedule', 'agent_followup_retry', 'scrape_review_dispatch',
    'cache_cleanup', 'upload_recovery', 'uploads_cleanup',
    'pikpak_offload', 'episode_backfill', 'subscription_engine', 'episode_queue_priority', 'duplicate_cleanup',
    'seeded_media', 'acoustic_scan', 'series_review', 'series_relations',
)


def worker_with_queue(repo):
    from job_domain_test_support import build_job_service
    from test_job_dispatch import _queue_worker
    worker, _, _ = _queue_worker({}, 2)
    worker.runtime.jobs = build_job_service(seed={
        'new': {'id': 'new', 'type': 'agent_search', 'status': 'queued'},
    }).capabilities()
    worker.runtime.repository = repo
    worker.runtime.quality_jobs = None
    worker.refresh_controller = RefreshController(
        LegacyStatusRefreshAdapter(lambda: 10, lambda: True, lambda: None, lambda: None),
        repo, worker.stop_event,
    )
    worker.last_refresh = 0
    worker._phase_name, worker._phase_started_at = 'startup', time.time()
    worker.last_queue_stats = {}
    worker.HEARTBEAT_INTERVAL_SECONDS = 0.02
    worker.runtime.refresh_proxy = lambda: None
    worker.proxy_core = SimpleNamespace(ensure_healthy=lambda: None)
    worker.schedule_scrape_review_dispatch = lambda: None
    worker.runtime.media_library = SimpleNamespace(series_review_maintenance=lambda: None, series_relations_maintenance=lambda: None)
    for method in ('prefetch', 'prefetch_credits', 'prefetch_media_cover', 'schedule_media_scans', 'retry_media_fetch_scans',
                   'schedule_agent_follows', 'retry_agent_fetch_followups', 'cleanup_cache', 'recover_pending_upload', 'cleanup_uploads', 'schedule_pikpak_offload',
                   'schedule_episode_backfill', 'schedule_subscription_engine', 'prioritize_episode_queue',
                   'cleanup_duplicate_episodes', 'optimize_seeded_media'):
        setattr(worker, method, lambda: None)
    return worker


def test_subscription_engine_schedule_is_disabled_by_default_and_throttled(tmp_path):
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    worker.schedule_subscription_engine = type(worker).schedule_subscription_engine.__get__(worker)
    worker.last_subscription_engine_schedule = 0.0
    calls = []
    state = {"enabled": False}
    worker.runtime.subscription_engine = SimpleNamespace(
        enabled=lambda: state["enabled"],
        poll_interval_seconds=lambda: 600,
        run_once=lambda: calls.append("run") or {"status": "shadow"},
    )
    worker.schedule_subscription_engine()
    assert calls == []
    state["enabled"] = True
    worker.schedule_subscription_engine()
    assert calls == ["run"]
    worker.schedule_subscription_engine()
    assert calls == ["run"]
    worker.last_subscription_engine_schedule = 0
    worker.schedule_subscription_engine()
    assert calls == ["run", "run"]


@pytest.mark.parametrize('blocked_phase', PERIODIC_NAMES)
def test_each_actual_worker_maintenance_stage_is_off_loop_and_does_not_delay_dispatch(tmp_path, blocked_phase):
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    release, entered, began = threading.Event(), threading.Event(), threading.Event()
    identities = []
    control_thread = threading.get_ident()
    def block():
        identities.append(threading.get_ident())
        entered.set()
        release.wait(5)
    worker.maintenance_lane = MaintenanceLane(repo, worker.owner, worker.stop_event, tuple(
        PeriodicSpec(spec.name, block if spec.name == blocked_phase else spec.handler)
        for spec in worker._build_periodic_specs()
    ))
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    handlers = JobHandlerRegistry()
    handlers.register('agent_search', lambda job_id, job: (identities.append(threading.get_ident()), began.set()))
    worker.job_handlers = handlers
    heartbeat = threading.Thread(target=worker._heartbeat_loop, daemon=True)
    try:
        assert tuple(s.name for s in worker.maintenance_lane.specs) == PERIODIC_NAMES
        assert worker.maintenance_lane.tick()
        assert entered.wait(1)
        heartbeat.start()
        started = time.monotonic()
        for _ in range(10):
            for name, phase in worker.CYCLE_PHASES:
                worker._enter_phase(name)
                before = time.monotonic()
                phase(worker)
                assert time.monotonic() - before < .25, (blocked_phase, name)
            worker._enter_phase('idle')
        assert began.wait(max(0, 1 - (time.monotonic() - started)))
        wait_for(lambda: bool(repo.get_meta('worker_heartbeat')))
        assert identities and all(identity != control_thread for identity in identities)
        assert len([t for t in threading.enumerate() if t.name == 'worker-maintenance']) == 1
    finally:
        worker.stop_event.set()
        release.set()
        worker.maintenance_lane.stop()
        worker.refresh_controller.stop()
        worker.maintenance_lane.join(1)
        worker.refresh_controller.join(1)
        worker.job_dispatcher.join_idle(1)
        heartbeat.join(1)


def test_worker_shutdown_shares_one_budget_and_closes_admission(tmp_path):
    from ab_monitor.worker import Worker
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    release = threading.Event()
    worker.maintenance_lane = MaintenanceLane(repo, worker.owner, worker.stop_event, (PeriodicSpec('slow', lambda: release.wait(5)),))
    worker.maintenance_lane.tick()
    worker.seeded_media_thread = threading.Thread(target=lambda: release.wait(5), daemon=True)
    worker.media_scan_thread = threading.Thread(target=lambda: release.wait(5), daemon=True)
    worker.heartbeat_thread = None
    worker.acoustic_scan_thread = None
    worker.seeded_media_thread.start()
    worker.media_scan_thread.start()
    try:
        before = time.monotonic()
        Worker.shutdown(worker, budget_seconds=.04)
        assert .035 <= time.monotonic() - before < .15
        assert worker.stop_event.is_set()
        assert not worker.maintenance_lane.tick()
        worker.refresh_controller.tick()
        assert worker.refresh_controller.thread is None
        assert repo.get_meta('schema_version') == '2'  # repository not prematurely disposed
    finally:
        release.set()
        worker.maintenance_lane.join(1)
        worker.seeded_media_thread.join(1)
        worker.media_scan_thread.join(1)


def test_lane_renews_and_never_resurrects_expired_owner(tmp_path):
    repo = repository(tmp_path)
    entered, release = threading.Event(), threading.Event()
    lane = MaintenanceLane(repo, 'renew', threading.Event(), (PeriodicSpec('slow', lambda: (entered.set(), release.wait(2))),),
                           lease_seconds=.15, keepalive_seconds=.03)
    try:
        assert lane.tick() and entered.wait(1)
        time.sleep(.2)
        assert repo.lease_owned(lane.lease_key, lane.lease_owner)
        repo.acquire_lease(lane.lease_key, lane.lease_owner, 0)
        time.sleep(.06)
        assert not repo.lease_owned(lane.lease_key, lane.lease_owner)
        assert repo.acquire_lease(lane.lease_key, 'successor', 120)
    finally:
        release.set()
        lane.stop()
        lane.join(1)


def test_lane_thread_launch_failure_releases_reservation(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    lane = MaintenanceLane(repo, 'start', threading.Event(), (PeriodicSpec('phase', lambda: None),))
    monkeypatch.setattr(threading.Thread, 'start', lambda self: (_ for _ in ()).throw(RuntimeError('start')))
    with pytest.raises(RuntimeError):
        lane.tick()
    assert not repo.lease_active(lane.lease_key)
    assert not lane.alive()


def test_completed_external_receipt_survives_stop_without_business_write(tmp_path):
    import io

    from ab_monitor.integrations.qb import QbClient, QbCredentialsFile
    from ab_monitor.integrations.qb_paths import QbPathAliases
    from qb_parity_scenarios import configuration
    repo = repository(tmp_path)
    stop = threading.Event()
    entered, release = threading.Event(), threading.Event()
    config = configuration(tmp_path)
    class Response(io.BytesIO):
        def read(self, *args):
            entered.set()
            assert release.wait(2)
            return super().read(*args)
    class Transport:
        def open(self, request, timeout):
            return Response(b'')
    client = QbClient(configuration=config, credentials=QbCredentialsFile(config), save_paths=QbPathAliases(config), transport=Transport())
    client.authed_at = time.time()
    def operation():
        client.top_priority('a' * 40)
        repo.set_meta('after-external', 'invalid')
    lane = MaintenanceLane(repo, 'receipts', stop, (PeriodicSpec('queue', operation),))
    try:
        lane.tick()
        assert entered.wait(1)
        stop.set()
        release.set()
        wait_for(lambda: not lane.alive())
        assert repo.get_meta('after-external') == ''
        events = [v for v in repo.audit_events() if v['action'] == 'worker.external.accepted']
        assert len(events) == 1
        assert events[0]["details"]['provider'] == 'qb'
        assert events[0]["details"]['identity'] == 'a' * 40
    finally:
        release.set()
        lane.stop()
        lane.join(1)


@pytest.mark.parametrize('code', [
    'from ab_monitor.services.stalled_downloads import StalledDownloadScheduler as Old\nOld(runtime)',
    'runtime.stalled_downloads.run_once()',
    'getattr(runtime, "stalled_downloads").run_once()',
])
def test_boundary_gate_rejects_retired_scheduler_reentry(tmp_path, code):
    import runpy
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    backend = tmp_path / 'backend/ab_monitor'
    backend.mkdir(parents=True)
    (backend / 'worker.py').write_text(code)
    gate = runpy.run_path(str(root / 'tools/worker_scheduling_boundary_rules.py'))
    assert gate['worker_scheduling_violations'](tmp_path)


def test_blocked_refresh_does_not_delay_worker_dispatch(tmp_path):
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    release, entered, began = threading.Event(), threading.Event(), threading.Event()
    def refresh():
        entered.set()
        release.wait(3)
    worker.refresh_controller = RefreshController(
        LegacyStatusRefreshAdapter(lambda: 10, lambda: True, refresh, lambda: None), repo, worker.stop_event,
    )
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    handlers = JobHandlerRegistry()
    handlers.register('agent_search', lambda job_id, job: began.set())
    worker.job_handlers = handlers
    try:
        worker.refresh_status()
        assert entered.wait(1)
        before = time.monotonic()
        worker.refresh_status()
        worker.process_jobs()
        assert time.monotonic() - before < .25
        assert began.wait(1)
    finally:
        worker.stop_event.set()
        release.set()
        worker.refresh_controller.join(1)
        worker.job_dispatcher.join_idle(1)


def test_blocked_quark_netdisk_leaves_free_slot_for_new_job(tmp_path):
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    from job_domain_test_support import build_job_service
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    release, entered, began = threading.Event(), threading.Event(), threading.Event()
    worker.runtime.jobs = build_job_service(seed={
        'netdisk': {'id': 'netdisk', 'type': 'quark_netdisk_fetch', 'status': 'queued'},
    }).capabilities()
    identities = []
    handlers = JobHandlerRegistry()
    def block(job_id, job):
        identities.append(threading.get_ident())
        entered.set()
        release.wait(3)
    handlers.register('quark_netdisk_fetch', block)
    handlers.register('agent_search', lambda job_id, job: (identities.append(threading.get_ident()), began.set()))
    worker.job_handlers = handlers
    try:
        before = time.monotonic()
        worker.process_jobs()
        assert time.monotonic() - before < .25 and entered.wait(1)
        # New arrival after the netdisk task has occupied its shared batch slot.
        service = build_job_service(seed={
            'netdisk': {'id': 'netdisk', 'type': 'quark_netdisk_fetch', 'status': 'queued'},
            'new': {'id': 'new', 'type': 'agent_search', 'status': 'queued'},
        })
        worker.runtime.jobs = service.capabilities()
        for _ in range(10):
            before = time.monotonic()
            worker.process_jobs()
            assert time.monotonic() - before < .25
        assert began.wait(1)
        assert all(identity != threading.get_ident() for identity in identities)
        assert len(worker.job_dispatcher.inflight()) <= 2
    finally:
        release.set()
        worker.stop_event.set()
        worker.job_dispatcher.join_idle(1)


def test_renewal_waiting_for_sqlite_writer_cannot_resurrect_expired_lease(tmp_path):
    import sqlite3
    repo = repository(tmp_path)
    assert repo.acquire_lease('blocked-renew', 'old', .05)
    blocker = sqlite3.connect(repo.path, isolation_level=None)
    blocker.execute('BEGIN IMMEDIATE')
    results = []
    started = threading.Event()
    def renew():
        started.set()
        results.append(repo.renew_lease('blocked-renew', 'old', 120))
    thread = threading.Thread(target=renew)
    try:
        thread.start()
        assert started.wait(1)
        time.sleep(.08)
        assert not repo.lease_owned('blocked-renew', 'old')
        blocker.execute('ROLLBACK')
        thread.join(1)
        assert results == [False]
        assert repo.acquire_lease('blocked-renew', 'new', 120)
        assert not repo.renew_lease('blocked-renew', 'old', 120)
    finally:
        blocker.close()
        thread.join(1)


@pytest.mark.parametrize('style', ['orm', 'raw'])
@pytest.mark.parametrize('loss', ['stop', 'lease'])
def test_transaction_losing_execution_during_statement_cannot_commit(tmp_path, style, loss):
    from ab_monitor.persistence.execution import background_write_control
    from ab_monitor.repositories.models import MetaEntry
    from sqlalchemy import event, text
    repo = repository(tmp_path)
    stop = threading.Event()
    repo.set_meta('guarded-update', 'old')
    lane = None
    def lose_after_admission(connection, cursor, statement, parameters, context, many):
        if not statement.startswith('UPDATE meta_entries'):
            return
        if loss == 'stop':
            stop.set()
        else:
            # Use the same write transaction: release then a successor claim.
            with background_write_control(None):
                repo.release_lease(lane.lease_key, lane.lease_owner)
                assert repo.acquire_lease(lane.lease_key, 'successor', 120)
    event.listen(repo.engine, 'before_cursor_execute', lose_after_admission)
    def late():
        with repo.session() as db, db.begin():
            if style == 'orm':
                db.get(MetaEntry, 'guarded-update').value = 'late'
            else:
                db.execute(text("UPDATE meta_entries SET value='late' WHERE key='guarded-update'"))
    lane = MaintenanceLane(repo, 'statement', stop, (PeriodicSpec('write', late),))
    try:
        lane.tick()
        wait_for(lambda: not lane.alive())
        assert repo.get_meta('guarded-update') == 'old'
    finally:
        event.remove(repo.engine, 'before_cursor_execute', lose_after_admission)
        lane.stop()
        lane.join(1)


@pytest.mark.parametrize("published", [True, False])
def test_index_scan_publication_requests_qb_catalog_refresh(tmp_path, published):
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    requested = []
    worker.runtime.media_library = SimpleNamespace(run_scan_job=lambda _job_id, _stop: published)
    worker.refresh_controller = SimpleNamespace(request_soon=lambda: requested.append(True))
    worker.start_media_scan("scan")
    worker.media_scan_thread.join(1)
    assert not worker.media_scan_thread.is_alive()
    assert requested == ([True] if published else [])


def test_media_scan_renewal_error_revokes_claim_and_rejects_late_completion(tmp_path):
    from job_domain_test_support import build_job_service
    repo = repository(tmp_path)
    worker = worker_with_queue(repo)
    service = build_job_service(seed={'scan': {'id': 'scan', 'type': 'media_scan', 'status': 'queued'}})
    entered, release = threading.Event(), threading.Event()
    outcomes = []
    def scan(job_id, stop):
        claim = service.claim(job_id)
        assert claim.ok
        entered.set()
        assert release.wait(2)
        outcomes.append(service.complete(job_id, token=claim.token).ok)
    def fail(*args):
        raise OSError('temporary lease database failure')
    worker.runtime.media_library = SimpleNamespace(run_scan_job=scan)
    worker.MEDIA_SCAN_KEEPALIVE_SECONDS = .01
    repo.renew_lease = fail
    try:
        worker.start_media_scan('scan')
        assert entered.wait(1)
        wait_for(lambda: worker._media_scan_stop.is_set())
        release.set()
        worker.media_scan_thread.join(1)
        assert outcomes == [False]
        assert worker._media_scan_scope.stopped.is_set()
        assert not repo.lease_active('media-scan:scan')
    finally:
        release.set()
        worker.stop_event.set()
        worker.media_scan_thread.join(1)


def test_upload_cleanup_stops_before_deleting_another_file(tmp_path):
    from ab_monitor.persistence.execution import background_write_control
    from ab_monitor.services.uploads import ResumableUploadService
    part = tmp_path / 'kept.part'
    part.write_bytes(b'pending upload')
    stop = threading.Event()
    def rows(cutoff):
        stop.set()  # database/listing returned after execution was stopped
        return [{'id': 'kept', 'temp_path': str(part)}]
    repo = SimpleNamespace(stale_uploading_uploads=rows, expire_upload=lambda identifier: True)
    def checkpoint():
        if stop.is_set():
            raise InterruptedError('stopped cleanup')
    service = ResumableUploadService(repo, tmp_path)
    with background_write_control(checkpoint), pytest.raises(InterruptedError):
        service.cleanup_stale_uploads()
    assert part.read_bytes() == b'pending upload'


def test_only_one_hardsub_occupies_batch_slots(tmp_path):
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    from job_domain_test_support import build_job_service

    worker = worker_with_queue(repository(tmp_path))
    worker.config.worker_concurrency = 3
    worker.runtime.jobs = build_job_service(seed={
        "first": {"id": "first", "type": "hardsub", "status": "queued"},
        "second": {"id": "second", "type": "hardsub", "status": "queued"},
        "normal": {"id": "normal", "type": "quark_netdisk_fetch", "status": "queued"},
    }).capabilities()
    release, normal_started, hardsub_started = (threading.Event() for _ in range(3))
    entered: list[str] = []

    def block(job_id, _job):
        entered.append(job_id)
        hardsub_started.set()
        release.wait(2)

    handlers = JobHandlerRegistry()
    handlers.register("hardsub", block)
    handlers.register("quark_netdisk_fetch", lambda _job_id, _job: normal_started.set())
    worker.job_handlers = handlers
    try:
        worker.process_jobs()
        assert normal_started.wait(1) and hardsub_started.wait(1)
        assert entered == ["first"]
    finally:
        release.set()
        worker.stop_event.set()
        worker.job_dispatcher.join_idle(1)
