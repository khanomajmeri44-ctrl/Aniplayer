"""Regression tests for execution generations, cancellation, and retention."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.jobs.execution import ExecutionScope, dispatch_scope
from ab_monitor.repositories.state import StateRepository
from job_domain_test_support import legacy_job_update, read_job_rows, seed_job_store

ACTOR = JobActor(user_id="owner", display_name="Owner")


def test_deferred_execution_rotates_token_and_retains_owned_record(tmp_path):
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs, kind="quality_analysis")
    ports = jobs.domain_ports(frozenset({"quality_analysis"}))
    claim = ports.execution.claim(identifier, "quality_analysis")
    before = ports.queries.get(identifier)
    assert ports.execution.defer(identifier, token=claim.token, delay_seconds=30,
                                 message="已让出播放资源").ok
    after = ports.queries.get(identifier)
    assert after["status"] == "queued" and after["exec_token"] != claim.token
    assert after["owner_id"] == before["owner_id"] and after["created_at"] == before["created_at"]
    assert after["retry_not_before"] >= time.time() + 29
    assert not ports.execution.complete(identifier, token=claim.token).ok
    assert not ports.execution.defer(identifier, token=claim.token, delay_seconds=30).ok
    new_claim = ports.execution.claim(identifier)
    assert new_claim.ok and new_claim.token != claim.token


def test_defer_cannot_hide_accepted_cancellation_or_change_foreign_type(tmp_path):
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs, kind="quality_analysis")
    ports = jobs.domain_ports(frozenset({"quality_analysis"}))
    claim = ports.execution.claim(identifier)
    assert jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)["ok"]
    before = jobs.get(identifier)
    assert not ports.execution.defer(identifier, token=claim.token, delay_seconds=30).ok
    assert jobs.get(identifier) == before
    foreign = create_job(jobs, job_id="foreign", kind="quark_fetch")
    foreign_claim = jobs.claim(foreign)
    assert not ports.execution.defer(foreign, token=foreign_claim.token, delay_seconds=30).ok


@pytest.mark.parametrize("delay", [True, -1, 0, float("inf"), float("nan"), 3601])
def test_defer_rejects_unbounded_or_invalid_retry_delay(tmp_path, delay):
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs, kind="quality_analysis")
    claim = jobs.claim(identifier)
    with pytest.raises(ValueError):
        jobs.domain_ports(frozenset({"quality_analysis"})).execution.defer(
            identifier, token=claim.token, delay_seconds=delay)


def make_jobs(tmp_path: Path) -> BackgroundJobService:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    from job_domain_test_support import register_job_store
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    return register_job_store(BackgroundJobService(store), store)


def create_job(jobs: BackgroundJobService, job_id: str = "one", kind: str = "quark_fetch") -> str:
    return jobs.submit(JobSubmission(job_type=kind, title="test", actor=ACTOR, job_id=job_id)).job["id"]


@pytest.mark.parametrize("kind,lease_prefix", [("media_scan", "media-scan"), ("quark_fetch", "job-run")])
@pytest.mark.parametrize("canceling", [False, True])
def test_upgrade_keeps_live_legacy_executor_then_recovers_on_lease_expiry(
    tmp_path: Path, kind: str, lease_prefix: str, canceling: bool,
) -> None:
    """Old records have no lease_bound field; startup must retain lease ownership."""
    from ab_monitor.jobs.contracts import now_iso

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs = BackgroundJobService(store, lease_alive=lambda identifier: repository.lease_active(f"{lease_prefix}:{identifier}"))
    timestamp = now_iso()
    legacy = {"id": "old", "type": kind, "status": "canceling" if canceling else "running",
              "created_at": timestamp, "updated_at": timestamp, "owner_id": "owner",
              "exec_token": "legacy-generation", "unknown_extension": {"keep": True}}
    repository.set_cache("background_jobs", "items", {"old": legacy})
    assert repository.acquire_lease(f"{lease_prefix}:old", "old-worker", 180)
    assert jobs.recover_after_restart(requeue=True) == {"requeued": 0, "canceled": 0, "failed": 0}
    live = jobs.get("old")
    assert live["status"] == legacy["status"] and live["exec_token"] == "legacy-generation"
    assert live["updated_at"] == timestamp and live["unknown_extension"] == {"keep": True}
    assert repository.acquire_lease(f"{lease_prefix}:old", "old-worker", 0)
    result = jobs.recover_stale()
    assert result == {"recovered": 0 if canceling else 1, "canceled": 1 if canceling else 0, "failed": 0}
    assert jobs.get("old")["status"] == ("canceled" if canceling else "queued")
    assert not jobs.complete("old", token="legacy-generation").ok
    assert jobs.get("old")["unknown_extension"] == {"keep": True}


def test_upgrade_does_not_bypass_stale_delay_for_unbound_jobs(tmp_path: Path) -> None:
    from ab_monitor.jobs.contracts import now_iso

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"), lease_alive=lambda identifier: False)
    timestamp = now_iso()
    repository.set_cache("background_jobs", "items", {"unbound": {
        "id": "unbound", "type": "subscribe", "status": "running", "created_at": timestamp, "updated_at": timestamp,
    }})
    # A Web-only restart must leave the active executor untouched.
    assert jobs.recover_after_restart(requeue=False) == {"requeued": 0, "canceled": 0}
    assert jobs.recover_stale() == {"recovered": 0, "canceled": 0, "failed": 0}
    assert jobs.get("unbound")["status"] == "running"


@pytest.mark.parametrize("atomic", [False, True])
@pytest.mark.parametrize("field,value", [
    ("owner_id", "intruder"), ("id", "forged"), ("type", "subscribe"),
    ("status", "running"), ("exec_token", "forged"), ("cancel_requested", True),
    ("created_at", "forged"), ("payload", {"forged": True}),
])
def test_submission_extension_cannot_override_service_fields(
    tmp_path: Path, atomic: bool, field: str, value: object,
) -> None:
    jobs = make_jobs(tmp_path)
    submission = JobSubmission("quark_fetch", "test", ACTOR, job_id="one", extra={field: value})
    with pytest.raises(ValueError, match="service-owned"):
        if atomic:
            jobs.submit_atomic("quark_fetch", lambda rows: submission)
        else:
            jobs.submit(submission)
    assert jobs.get("one") is None


@pytest.mark.parametrize("operation", ["claim", "progress", "complete", "fail", "commit"])
@pytest.mark.parametrize("field,value", [("owner_id", "intruder"), ("exec_token", "forged"), ("cancel_requested", False)])
def test_executor_extensions_cannot_rewrite_identity_or_control(
    tmp_path: Path, operation: str, field: str, value: object,
) -> None:
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    effects: list[str] = []
    claim = None if operation == "claim" else jobs.claim(identifier)
    before = jobs.get(identifier)
    with pytest.raises(ValueError, match="service-owned"):
        if operation == "claim":
            jobs.claim(identifier, initial={field: value})
        elif operation == "commit":
            jobs.commit_execution(identifier, token=claim.token, updates={field: value},
                                  commit=lambda: effects.append("write"))
        else:
            getattr(jobs, operation)(identifier, token=claim.token, extra={field: value})
    assert effects == [] and jobs.get(identifier) == before


def test_terminal_reuse_cannot_take_another_owners_record(tmp_path: Path) -> None:
    from ab_monitor.jobs import DedupePolicy

    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    claim = jobs.claim(identifier)
    assert jobs.complete(identifier, token=claim.token).ok
    result = jobs.submit(JobSubmission("quark_fetch", "another", JobActor("another")),
                         dedupe=DedupePolicy(match=lambda row: True, reuse_terminal=True))
    assert result.created and result.job["id"] != identifier
    assert jobs.get(identifier)["owner_id"] == ACTOR.user_id


@pytest.mark.parametrize("field", ["id", "owner_id", "type", "exec_token", "cancel_requested", "status"])
@pytest.mark.parametrize("reset", [False, True])
def test_terminal_reuse_extension_cannot_rewrite_service_fields(
    tmp_path: Path, field: str, reset: bool,
) -> None:
    from ab_monitor.jobs import DedupePolicy

    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    claim = jobs.claim(identifier)
    assert jobs.complete(identifier, token=claim.token).ok
    before = jobs.get(identifier)
    # Resetting cancel_requested belongs to the declared terminal reset, but
    # setting it through reuse_updates is forbidden.
    if reset and field == "cancel_requested":
        result = jobs.submit(JobSubmission("quark_fetch", "again", ACTOR),
                             dedupe=DedupePolicy(match=lambda row: True, reuse_terminal=True,
                                                  reuse_reset_fields=(field,)))
        assert result.reused and result.job["id"] == identifier
        assert result.job["status"] == "queued" and result.job["exec_token"] != claim.token
        return
    policy = DedupePolicy(match=lambda row: True, reuse_terminal=True,
                          reuse_updates={} if reset else {field: "forged"},
                          reuse_reset_fields=(field,) if reset else ())
    with pytest.raises(ValueError, match="service-owned"):
        jobs.submit(JobSubmission("quark_fetch", "again", ACTOR), dedupe=policy)
    assert jobs.get(identifier) == before


@pytest.mark.parametrize("operation", ["progress", "complete", "fail"])
def test_executor_extension_cannot_override_declared_terminal_transition(tmp_path: Path, operation: str) -> None:
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    claim = jobs.claim(identifier)
    before = jobs.get(identifier)
    with pytest.raises(ValueError, match="service-owned"):
        getattr(jobs, operation)(identifier, token=claim.token, extra={"status": "queued"})
    assert jobs.get(identifier) == before


def test_submission_retains_business_extensions_and_valid_system_identity(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    result = jobs.submit(JobSubmission("media_scan", "scan", JobActor.system(),
        extra={"system_task": True, "cancelable": False, "domain_extension": {"preserve": True}}))
    assert result.job["system_task"] and not result.job["cancelable"]
    assert result.job["domain_extension"] == {"preserve": True}
    with pytest.raises(ValueError, match="service-owned"):
        jobs.submit(JobSubmission("quark_fetch", "test", ACTOR, extra={"system_task": True}))


def test_business_commit_refuses_accepted_cancel_even_with_current_token(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    claim = jobs.claim(identifier)
    jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
    effects: list[str] = []
    outcome = jobs.commit_execution(identifier, token=claim.token, updates={}, commit=lambda: effects.append("write"))
    assert not outcome.ok and outcome.reason == "cancel-requested"
    assert effects == []
    assert jobs.get(identifier)["status"] == "canceling"


@pytest.mark.parametrize("recovery", ["stale", "restart"])
def test_recovery_revokes_old_executor_before_any_new_claim(tmp_path: Path, recovery: str) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id, "quark_fetch")
    if recovery == "stale":
        row = jobs.get(job_id)
        assert row is not None
        row["updated_at"] = "2000-01-01T00:00:00"
        seed_job_store(jobs, {job_id: row})
        assert jobs.recover_stale()["recovered"] == 1
    else:
        assert jobs.recover_after_restart(requeue=True)["requeued"] == 1
    assert not jobs.progress(job_id, token=claim.token, percent=80).ok
    assert not jobs.complete(job_id, token=claim.token).ok
    assert not jobs.fail(job_id, token=claim.token, error="late").ok
    assert jobs.get(job_id)["status"] == "queued"


@pytest.mark.parametrize("operation", ["complete", "fail", "raw_update", "finish_canceled"])
def test_claimed_job_refuses_tokenless_executor_writes(tmp_path: Path, operation: str) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    assert jobs.claim(job_id, "quark_fetch").ok
    if operation == "raw_update":
        legacy_job_update(jobs, job_id, {"status": "failed", "error": "unowned"})
    else:
        getattr(jobs, operation)(job_id)
    assert jobs.get(job_id)["status"] == "running"


@pytest.mark.parametrize("operation", ["progress", "complete", "fail"])
def test_terminal_record_cannot_be_rewritten_by_its_previous_executor(tmp_path: Path, operation: str) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    assert jobs.complete(job_id, token=claim.token, message="final").ok
    original = jobs.get(job_id)
    result = getattr(jobs, operation)(job_id, token=claim.token)
    assert not result.ok
    assert jobs.get(job_id) == original


@pytest.mark.parametrize("operation", ["complete", "fail"])
def test_accepted_cancel_cannot_be_overwritten_by_execution_result(tmp_path: Path, operation: str) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    assert jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)["ok"]
    result = getattr(jobs, operation)(job_id, token=claim.token)
    assert not result.ok
    row = jobs.get(job_id)
    assert row["status"] == "canceling" and row["cancel_requested"] is True


def test_cancel_finish_requires_the_current_execution_generation(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    old = jobs.claim(job_id)
    jobs.recover_after_restart(requeue=True)
    current = jobs.claim(job_id)
    jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
    jobs.finish_canceled(job_id, token=old.token)
    assert jobs.get(job_id)["status"] == "canceling"
    jobs.finish_canceled(job_id, token=current.token)
    assert jobs.get(job_id)["status"] == "canceled"


def test_background_retention_keeps_canceling_record_and_stop_signal(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    row = {"id": "canceling", "type": "quark_fetch", "status": "canceling", "cancel_requested": True,
           "owner_id": "owner", "updated_at": "2000-01-01T00:00:00"}
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    data = {"canceling": row}
    for index in range(81):
        job_id = f"done-{index:03d}"
        data[job_id] = {"id": job_id, "type": "quark_fetch", "status": "succeeded", "owner_id": "owner",
                        "completed_at": now, "updated_at": now}
    seed_job_store(jobs, data)
    jobs.list_for_user(ACTOR)
    deadline = time.monotonic() + 3
    while jobs.cleanup_scheduled and time.monotonic() < deadline:
        time.sleep(0.01)
    assert jobs.get("canceling") is not None
    assert jobs.cancel_requested("canceling")
    assert len(read_job_rows(jobs)) == 81  # active cancellation + newest 80 terminal


def test_revocation_blocks_writes_and_reconciles_without_stale_timeout(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    assert jobs.invalidate_execution(job_id, claim.token)
    assert not jobs.progress(job_id, token=claim.token, percent=50).ok
    assert jobs.recover_stale()["recovered"] == 1
    assert jobs.get(job_id)["status"] == "queued"


def test_old_decision_cannot_write_business_cache_after_reclaim(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs, kind="series_review")
    old = jobs.claim(job_id)
    jobs.recover_after_restart(requeue=True)
    current = jobs.claim(job_id)
    decisions: list[str] = []
    updates = {"status": "succeeded", "percent": 100}
    late = jobs.commit_execution(job_id, token=old.token, updates=updates, commit=lambda: decisions.append("old"))
    assert not late.ok and decisions == []
    result = jobs.commit_execution(job_id, token=current.token, updates=updates, commit=lambda: decisions.append("new"))
    assert result.ok and decisions == ["new"]


def test_execution_context_stops_at_accepted_cancel(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    context = jobs.execution_context(job_id, claim.token)
    context.checkpoint()
    jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
    assert context.is_set()
    with pytest.raises(InterruptedError):
        context.checkpoint()


def test_live_dispatch_lease_prevents_restart_and_stale_recovery(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    from job_domain_test_support import register_job_store
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs = register_job_store(BackgroundJobService(store,
                                lease_alive=lambda job_id: repository.lease_active(f"job-run:{job_id}")), store)
    job_id = create_job(jobs)
    assert repository.acquire_lease(f"job-run:{job_id}", "worker", 60)
    with dispatch_scope(ExecutionScope(job_id)):
        claim = jobs.claim(job_id)
    row = jobs.get(job_id)
    row["updated_at"] = "2000-01-01T00:00:00"
    seed_job_store(jobs, {job_id: row})
    assert jobs.recover_after_restart(requeue=True)["requeued"] == 0
    assert jobs.recover_stale()["recovered"] == 0
    assert jobs.progress(job_id, token=claim.token, percent=20).ok
    assert repository.acquire_lease(f"job-run:{job_id}", "worker", 0)
    assert jobs.recover_stale()["recovered"] == 1


def test_queue_expiry_only_changes_currently_queued_records_including_recovered(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    recovered = create_job(jobs, "recovered")
    original = jobs.claim(recovered)
    jobs.recover_after_restart(requeue=True)
    fresh = create_job(jobs, "fresh")
    running = create_job(jobs, "running")
    claim = jobs.claim(running)
    waiting = create_job(jobs, "waiting")
    waiting_claim = jobs.claim(waiting)
    jobs.progress(waiting, token=waiting_claim.token, extra={"status": "waiting_input"})
    assert jobs.expire_queued([recovered, fresh, running, waiting], error="expired", message="expired") == 2
    assert jobs.get(recovered)["status"] == jobs.get(fresh)["status"] == "failed"
    assert jobs.get(running)["status"] == "running"
    assert jobs.get(waiting)["status"] == "waiting_input"
    assert not jobs.complete(recovered, token=original.token).ok
    assert jobs.complete(running, token=claim.token).ok


def test_restart_recovery_obeys_the_shared_retry_limit(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    for _ in range(2):
        assert jobs.claim(job_id).ok
        assert jobs.recover_after_restart(requeue=True)["requeued"] == 1
    claim = jobs.claim(job_id)
    assert jobs.recover_after_restart(requeue=True)["failed"] == 1
    assert jobs.get(job_id)["status"] == "failed"
    assert not jobs.complete(job_id, token=claim.token).ok


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_reconcile_plan_cannot_overwrite_an_active_execution(tmp_path: Path, operation: str) -> None:
    from ab_monitor.jobs import InsertOp, UpdateOp

    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    if operation == "update":
        plan = [UpdateOp(job_id, {"status": "succeeded", "percent": 100})]
    else:
        plan = [InsertOp({"id": job_id, "type": "quark_fetch", "status": "queued", "title": "replacement"})]
    assert jobs.reconcile("quark_fetch", ACTOR, lambda snapshot: plan) == 0
    assert jobs.get(job_id)["status"] == "running"
    assert jobs.get(job_id)["exec_token"] == claim.token


@pytest.mark.parametrize("canceling", [False, True])
def test_reconciliation_cannot_delete_active_executor(tmp_path: Path, canceling: bool) -> None:
    from ab_monitor.jobs import DeleteOp

    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    if canceling:
        assert jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)["ok"]
    assert jobs.reconcile("quark_fetch", ACTOR, lambda _rows: [DeleteOp(job_id)]) == 0
    assert jobs.get(job_id)["status"] == ("canceling" if canceling else "running")
    if canceling:
        assert jobs.finish_canceled(job_id, token=claim.token).ok
    else:
        assert jobs.complete(job_id, token=claim.token).ok


def test_worker_queue_query_returns_only_detached_queued_records(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    queued = create_job(jobs, "queued")
    running = create_job(jobs, "running")
    assert jobs.claim(running).ok
    assert not hasattr(jobs, "snapshot")
    rows = jobs.queued_jobs()
    assert [row["id"] for row in rows] == [queued]
    rows[0]["status"] = "failed"
    assert jobs.get(queued)["status"] == "queued"


@pytest.mark.parametrize("name", ["snapshot", "replace_all", "raw_update", "sync", "lock"])
def test_business_job_service_does_not_expose_compatibility_storage(tmp_path: Path, name: str) -> None:
    jobs = make_jobs(tmp_path)
    assert not hasattr(jobs, name)


def test_legacy_storage_is_injected_separately_and_writes_cannot_bypass_claim(tmp_path: Path) -> None:
    from ab_monitor.jobs import MonitorJobsBridgeMixin

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs = BackgroundJobService(store)
    bridge = MonitorJobsBridgeMixin()
    bridge.background_jobs = jobs
    bridge._background_job_store = store
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    bridge._set_background_job(job_id, status="succeeded")
    assert jobs.get(job_id)["status"] == "running"
    rows = bridge._background_jobs_unlocked()
    rows[job_id]["percent"] = 97
    assert jobs.get(job_id)["percent"] != 97
    # Historical records and unknown fields stay in the declared storage port.
    store.replace_all({"historical": {"id": "historical", "status": "queued", "extension": {"v": 7}}})
    assert bridge._background_jobs_unlocked()["historical"]["extension"] == {"v": 7}
    bridge._save_background_jobs_unlocked(rows)
    assert jobs.get(job_id)["exec_token"] == claim.token


def test_reconcile_is_scoped_to_the_declared_type_and_owner(tmp_path: Path) -> None:
    from ab_monitor.jobs import DeleteOp, InsertOp, UpdateOp

    jobs = make_jobs(tmp_path)
    own = create_job(jobs, "own")
    foreign_type = create_job(jobs, "other-type", "subscribe")
    foreign_owner = jobs.submit(JobSubmission(job_type="quark_fetch", title="private", actor=JobActor(user_id="other"), job_id="other-owner")).job["id"]
    observed = []
    def plan(rows):
        observed.extend(rows)
        return [UpdateOp(own, {"title": "changed"}), DeleteOp(foreign_type), DeleteOp(foreign_owner),
                InsertOp({"id": foreign_type, "type": "quark_fetch", "owner_id": "owner", "status": "queued"}),
                InsertOp({"id": "spoofed", "type": "quark_fetch", "owner_id": "other", "status": "queued"}),
                UpdateOp(own, {"owner_id": "other", "exec_token": "forged"})]
    assert jobs.reconcile("quark_fetch", ACTOR, plan) == 1
    assert observed == [own]
    assert jobs.get(own)["title"] == "changed"
    assert jobs.get(own)["owner_id"] == "owner" and "exec_token" not in jobs.get(own)
    assert jobs.get(foreign_type)["type"] == "subscribe"
    assert jobs.get(foreign_owner)["owner_id"] == "other"
    assert jobs.get("spoofed") is None


@pytest.mark.parametrize("atomic", [False, True])
def test_submission_cannot_overwrite_an_existing_claim(tmp_path: Path, atomic: bool) -> None:
    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    claim = jobs.claim(job_id)
    submission = JobSubmission(job_type="quark_fetch", title="replacement", actor=ACTOR, job_id=job_id)
    with pytest.raises(ValueError):
        if atomic:
            jobs.submit_atomic("quark_fetch", lambda _rows: submission)
        else:
            jobs.submit(submission)
    assert jobs.get(job_id)["exec_token"] == claim.token and jobs.get(job_id)["status"] == "running"


def test_atomic_planner_sees_only_its_type_and_cannot_forge_existing_row(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    own = create_job(jobs)
    create_job(jobs, "foreign", "subscribe")
    seen = []
    def plan(rows):
        seen.extend(rows)
        return {**rows[own], "status": "succeeded", "title": "forged"}
    result = jobs.submit_atomic("quark_fetch", plan)
    assert seen == [own]
    assert result.job == jobs.get(own) and not result.created


def test_terminal_reuse_cannot_requeue_a_canceling_execution(tmp_path: Path) -> None:
    from ab_monitor.jobs import DedupePolicy

    jobs = make_jobs(tmp_path)
    job_id = create_job(jobs)
    old = jobs.claim(job_id)
    jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
    result = jobs.submit(JobSubmission(job_type="quark_fetch", title="new", actor=ACTOR),
                         dedupe=DedupePolicy(match=lambda row: True, reuse_terminal=True))
    assert result.job["id"] != job_id and not result.reused
    assert jobs.get(job_id)["status"] == "canceling" and jobs.get(job_id)["exec_token"] == old.token


@pytest.mark.parametrize("field", ["id", "type", "owner_id", "owner_name", "system_task", "exec_token",
                                    "cancel_requested", "cancelable", "recovery_count", "created_at", "updated_at"])
def test_compatibility_setter_cannot_override_service_identity(tmp_path: Path, field: str) -> None:
    from ab_monitor.jobs import MonitorJobsBridgeMixin

    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    before = jobs.get(identifier)
    bridge = MonitorJobsBridgeMixin()
    bridge.background_jobs = jobs
    with pytest.raises(ValueError, match="service-owned"):
        bridge._set_background_job(identifier, **{field: "forged"})
    assert jobs.get(identifier) == before


@pytest.mark.parametrize("field", ["created_at", "updated_at", "recovery_count", "payload", "action_key"])
def test_reconcile_update_cannot_override_control_fields(tmp_path: Path, field: str) -> None:
    from ab_monitor.jobs import UpdateOp

    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    before = jobs.get(identifier)
    assert jobs.reconcile("quark_fetch", ACTOR, lambda rows: [UpdateOp(identifier, {field: "forged"})]) == 0
    assert jobs.get(identifier) == before


def test_reconcile_insert_service_owns_display_identity_and_timestamps(tmp_path: Path) -> None:
    from ab_monitor.jobs import InsertOp

    jobs = make_jobs(tmp_path)
    fields = {"id": "review", "type": "scrape_review", "owner_id": ACTOR.user_id,
              "owner_name": "forged", "system_task": True, "status": "waiting_input",
              "created_at": "forged", "updated_at": "forged", "extension": {"kept": True}}
    assert jobs.reconcile("scrape_review", ACTOR, lambda rows: [InsertOp(fields)]) == 1
    row = jobs.get("review")
    assert row["owner_name"] == ACTOR.display_name and row["system_task"] is False
    assert row["created_at"] != "forged" and row["updated_at"] != "forged"
    assert row["extension"] == {"kept": True}


@pytest.mark.parametrize("status", ["imaginary", "running", "canceling"])
def test_reconcile_cannot_install_unknown_or_execution_status(tmp_path: Path, status: str) -> None:
    from ab_monitor.jobs import UpdateOp

    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    assert jobs.reconcile("quark_fetch", ACTOR, lambda rows: [UpdateOp(identifier, {"status": status})]) == 0
    assert jobs.get(identifier)["status"] == "queued"


def test_execution_context_cannot_expose_service_or_retarget_its_job(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    first = create_job(jobs, "first")
    other = create_job(jobs, "other")
    claim = jobs.claim(first)
    context = jobs.execution_context(first, claim.token)
    assert not hasattr(context, "jobs")
    for field, value in (("job_id", other), ("token", "forged")):
        with pytest.raises(AttributeError):
            setattr(context, field, value)
    effects: list[str] = []
    assert context.commit(lambda: effects.append("current") or 7) == 7
    assert effects == ["current"] and jobs.get(other)["status"] == "queued"
    jobs.recover_after_restart(requeue=True)
    with pytest.raises(InterruptedError):
        context.commit(lambda: effects.append("stale"))
    assert effects == ["current"]


def test_domain_role_ports_reject_foreign_tasks_and_maintenance_access(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    assert hasattr(jobs, "domain_ports")
    ports = jobs.domain_ports(frozenset({"quark_fetch"}))
    own = create_job(jobs, "own")
    foreign = create_job(jobs, "foreign", "subscribe")
    foreign_claim = jobs.claim(foreign)
    assert not hasattr(ports.queries, "claim") and not hasattr(ports.queries, "recover_stale")
    assert not hasattr(ports.submission, "complete") and not hasattr(ports.submission, "get")
    assert not hasattr(ports.execution, "submit") and not hasattr(ports.execution, "recover_after_restart")
    assert ports.queries.get(foreign) is None
    assert [row["id"] for row in ports.queries.find(lambda row: True)] == [own]
    observed: list[str] = []
    def predicate(row: object) -> bool:
        observed.append(row["id"])
        return True
    ports.queries.find(predicate)
    assert observed == [own]
    assert not ports.execution.claim(foreign).ok
    writes: list[str] = []
    assert not ports.execution.complete(foreign, token=foreign_claim.token).ok
    assert not ports.execution.commit_execution(foreign, token=foreign_claim.token, updates={},
                                               commit=lambda: writes.append("foreign")).ok
    assert not ports.execution.invalidate_execution(foreign, foreign_claim.token)
    assert ports.execution.execution_state(foreign, foreign_claim.token) == "lost"
    with pytest.raises(InterruptedError):
        ports.execution.execution_context(foreign, foreign_claim.token)
    with pytest.raises(ValueError, match="type"):
        ports.submission.submit(JobSubmission("subscribe", "foreign", ACTOR))
    with pytest.raises(ValueError, match="type"):
        ports.submission.submit_atomic("subscribe", lambda rows: JobSubmission("subscribe", "foreign", ACTOR))
    assert writes == [] and jobs.get(foreign)["status"] == "running"
    claim = ports.execution.claim(own)
    assert claim.ok
    assert ports.execution.execution_context(own, claim.token).commit(lambda: 9) == 9
    assert ports.execution.complete(own, token=claim.token).ok
    assert jobs.get(own)["status"] == "succeeded"


def test_public_and_maintenance_job_ports_own_separate_roles(tmp_path: Path) -> None:
    jobs = make_jobs(tmp_path)
    assert hasattr(jobs, "capabilities")
    ports = jobs.capabilities()
    own = create_job(jobs, "own")
    other = jobs.submit(JobSubmission("subscribe", "other", JobActor("other"))).job["id"]
    assert not hasattr(ports.web.queries, "get") and not hasattr(ports.web.control, "claim")
    assert not hasattr(ports.maintenance, "claim") and not hasattr(ports.maintenance, "submit")
    assert [row["id"] for row in ports.web.queries.list_for_user(ACTOR)["jobs"]] == [own]
    with pytest.raises(ValueError):
        ports.web.control.job_action({"job_id": other, "action": "cancel"}, ACTOR)
    assert ports.web.control.job_action({"job_id": own, "action": "cancel"}, ACTOR)["ok"]
    assert jobs.get(own)["status"] == "canceled"
    assert [row["id"] for row in ports.maintenance.queued_jobs()] == [other]
    assert ports.maintenance.expire_queued([other], error="test", message="expired") == 1
    assert jobs.get(other)["status"] == "failed"
    for name in ("agent", "media", "quark", "pikpak", "legacy"):
        profile = getattr(ports, name)
        assert not hasattr(profile, "recover_stale") and not hasattr(profile, "_store")
    assert ports.quark.coordination is None
    assert ports.media.coordination is not None
    with pytest.raises(ValueError, match="type"):
        ports.media.coordination.reconcile("media_scan", ACTOR, lambda rows: [])
