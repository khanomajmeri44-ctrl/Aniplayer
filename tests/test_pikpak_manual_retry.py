"""A retry belongs to one failed offload, never to a displayed hash prefix or a delete."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from ab_monitor.services.pikpak import PikPakService
from ab_monitor.worker import Worker
from job_domain_test_support import read_job_rows
from test_pikpak import HASH_A, NOW, complete_item, refresh_response, service, torrent
from test_pikpak_rolling import Drive

CFG = {"pikpak_enabled": True, "pikpak_refresh_token": "R"}


def failed_transfer(app, **patch):
    complete_item(app, extra={
        "name": "Show", "task_id": "T", "file_id": "video", "retrieve_attempts": 3,
        "retrieve_failed": True, "retrieve_error": "<urlopen error connection reset>",
        "retrieve_bytes": 5, "retrieve_total": 15, **patch,
    })


def retry_id(app):
    report = app.rescue_tasks()
    return (report["items"] + report["failures"])[0]["retry_id"]


@pytest.mark.parametrize("rolling", [False, True])
@pytest.mark.parametrize("recovered", [False, True])
def test_exhausted_legacy_transfer_can_resume_after_restart_without_new_cloud_task_or_delete(
    tmp_path, monkeypatch, rolling, recovered,
):
    monkeypatch.setattr("ab_monitor.agents.network.pinned_public_target", lambda url: ("cdn.example", "93.184.216.34"))
    drive = Drive(tmp_path)
    app = drive.service
    drive.settings.services["pikpak_rolling_enabled"] = rolling
    failed_transfer(app, recovery_attempted=recovered)
    drive.qb.items = []
    app.run_offload_cycle()
    assert not read_job_rows(app.jobs)
    token = retry_id(app)
    app.request_retry(token)
    app.request_retry(token)
    assert app.rescue_tasks()["items"][0]["retry_pending"]
    assert not drive.calls
    app.runtime.pikpak = app.capabilities  # Preserve the simulated drive across worker instances.
    drive.service = worker = PikPakService(app.runtime, clock=lambda: NOW + 1)
    worker.run_offload_cycle()
    job = drive.job("pikpak_retrieve")
    assert drive.item["retrieve_attempts"] == 0 and drive.item["retrieve_job_id"] == job
    assert drive.item["recovery_attempted"] is recovered
    worker.run_offload_cycle()
    assert drive.job("pikpak_retrieve") == job
    worker.run_retrieve_job(job)
    assert (tmp_path / "Show" / "episode.mkv").read_bytes() == drive.payloads["video"]
    assert drive.item["phase"] == "retrieved" and drive.item["cleanup"] == "retained"
    worker.run_offload_cycle()
    assert not drive.released and ("POST", "/drive/v1/files") not in drive.calls
    assert not worker.rescue_tasks()["items"]


def test_manual_retry_restores_a_bounded_budget_and_is_available_again_after_another_outage(tmp_path, monkeypatch):
    drive = Drive(tmp_path)
    app = drive.service
    failed_transfer(app)
    monkeypatch.setattr(app, "_collect_task_files", lambda *_: (_ for _ in ()).throw(TimeoutError()))
    for cycle in range(2):
        app.request_retry(retry_id(app))
        for attempt in range(1, 4):
            app.clock = lambda now=NOW + 10 * cycle + attempt: now
            app.run_offload_cycle()
            app.run_retrieve_job(drive.job("pikpak_retrieve"))
            assert drive.item["retrieve_attempts"] == attempt
        app.run_offload_cycle()
        assert drive.item["retrieve_failed"]
        assert not any(j["status"] == "queued" for j in read_job_rows(app.jobs).values())
    assert len(read_job_rows(app.jobs)) == 6


@pytest.mark.parametrize("stage", ["submit", "cloud"])
@pytest.mark.parametrize("key", [HASH_A, "c" * 64])
def test_cooldown_can_be_retried_only_from_a_fresh_qb_row(stage, key):
    from ab_monitor.rules.sources import magnet_from_source

    app, qb, repo, _, client = service(
        services=CFG, torrents=[torrent(key, "metaDL", name="Current", last_activity=1)],
        responses=[refresh_response(), {"task": {"id": "accepted"}}],
    )
    app.capabilities = replace(app.capabilities, magnet=magnet_from_source)
    row = {"name": "Old", "phase": "failed", "attempts": 3, "updated_at": NOW - 100,
           "task_id": "prior" if stage == "cloud" else "", "magnet": "magnet:?stale",
           "failure_stage": stage, "error": "Insufficient storage"}
    repo.set_cache(app.namespace, app.state_key, {"version": 1, "items": {key: row}})
    assert app.run_offload_cycle()["submitted_now"] == 0
    app.request_retry(retry_id(app))
    assert not client.requests
    assert app.run_offload_cycle()["submitted_now"] == 1
    current = app._load_state()["items"][key]
    assert current["attempts"] == 1 and current["task_id"] == "accepted"
    assert current["name"] == "Current" and key in current["magnet"]
    assert not current["rolling"] and not current["created_by_project"]
    assert qb.items[0]["state"] == "metaDL"


def test_failed_poll_reuses_existing_task_instead_of_submitting_again():
    app, _, _, _, client = service(services=CFG, responses=[
        refresh_response(), {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 42}},
    ])
    complete_item(app, extra={"phase": "failed", "poll_errors": 3, "progress": 21,
                              "failure_stage": "poll", "error": "timeout"})
    app.request_retry(retry_id(app))
    app.run_offload_cycle()
    assert client.requests[-1].full_url.split("?")[0].endswith("/tasks/T1")
    assert client.requests[-1].get_method() == "GET"
    row = app.rescue_tasks()["items"][0]
    assert row["phase"] == "running" and not row["failure"] and row["progress"] == 42


@pytest.mark.parametrize("patch", [
    {"phase": "retrieved", "cleanup": "uncertain", "cleanup_intent": {"id": "video"}},
    {"phase": "retrieved", "cleanup": "blocked"}, {"phase": "exists"},
    {"retrieve": "queued", "retrieve_job_id": "in-flight"}, {"retrieve": "running"},
    {"retrieve_deferred": "2026-10-01"}, {"task_id": ""}, {"file_id": "../wrong"},
])
def test_ineligible_rows_have_no_retry_action(patch):
    app, *_ = service(services=CFG)
    failed_transfer(app, **patch)
    payload = app.rescue_tasks()
    assert not any(row.get("retry_id") for row in payload["items"] + payload["failures"])


@pytest.mark.parametrize("changed", ["task", "account", "success", "new_failure"])
def test_queue_cannot_reopen_a_replaced_or_already_completed_row(changed):
    app, _, _, settings, opener = service(services=CFG)
    failed_transfer(app)
    token = retry_id(app)
    app.request_retry(token)
    if changed == "account":
        settings.patch_services({"pikpak_account_epoch": "changed"})
    else:
        patch = {"task": {"task_id": "other"}, "success": {"phase": "retrieved"},
                 "new_failure": {"updated_at": NOW - 1}}[changed]
        failed_transfer(app, **patch)
    app.run_offload_cycle()
    assert not read_job_rows(app.jobs) and not opener.requests


def test_manual_retry_wakes_worker_before_idle_interval_and_keeps_lease(monkeypatch):
    app, *_ = service(services=CFG)
    failed_transfer(app)
    app.request_retry(retry_id(app))
    worker = Worker.__new__(Worker)
    worker.owner = "worker"
    worker.pikpak = app
    worker.last_pikpak_offload = NOW - 10
    leased = []
    worker.runtime = SimpleNamespace(repository=SimpleNamespace(
        acquire_lease=lambda *args: leased.append(args) or True,
        release_lease=lambda *args: leased.append(args),
    ))
    monkeypatch.setattr("ab_monitor.worker.time.time", lambda: NOW + 2)
    worker.schedule_pikpak_offload()
    worker.schedule_pikpak_offload()
    assert len(leased) == 2
    assert app.rescue_tasks()["items"][0]["retrieve"] == "queued"


@pytest.mark.parametrize(("change", "reason"), [
    ([], "not_stalled"), ([torrent(HASH_A, "pausedDL", last_activity=1)], "qb_paused"),
    ([torrent(HASH_A, "uploading", progress=1)], "not_stalled"),
    ([torrent(HASH_A, "stalledDL", last_activity=1, dlspeed=100)], "not_stalled"),
    ([torrent(HASH_A, "metaDL", last_activity=1)] * 2, "not_stalled"),
    (RuntimeError("secret"), "qb_unavailable"),
])
def test_submission_preflight_cannot_bypass_local_download_state(change, reason):
    app, _, _, _, client = service(services=CFG, torrents=change)
    complete_item(app, extra={"phase": "failed", "task_id": "", "error": "storage full"})
    with pytest.raises(ValueError, match=reason):
        app.request_retry(retry_id(app))
    assert not client.requests and not app.rescue_tasks()["failures"][0].get("retry_pending")


@pytest.mark.parametrize("gate", ["quota", "proxy", "unbound", "disabled"])
def test_request_cannot_override_service_gates(gate):
    app, _, _, settings, client = service(services=CFG, proxy_enabled=gate != "proxy")
    failed_transfer(app)
    token = retry_id(app)
    if gate == "quota":
        settings.patch_services({"pikpak_daily_traffic_gb": 1})
        app._record_traffic(2 * 1024 ** 3, force=True)
    if gate == "unbound":
        settings.patch_services({"pikpak_refresh_token": ""})
    if gate == "disabled":
        settings.patch_services({"pikpak_enabled": False})
    with pytest.raises(ValueError):
        app.request_retry(token)
    assert not client.requests and not read_job_rows(app.jobs)


def test_submit_rechecks_inventory_at_dispatch_even_if_preflight_passed():
    app, qb, _, _, client = service(services=CFG, torrents=[torrent(HASH_A, "stalledDL", last_activity=1)])
    complete_item(app, extra={"phase": "failed", "task_id": "", "error": "storage full"})
    app.request_retry(retry_id(app))
    qb.items[0]["state"] = "pausedDL"
    app.run_offload_cycle()
    assert not client.requests
    assert not app.rescue_tasks()["failures"][0].get("retry_pending")


def test_multiple_manual_transfers_wait_for_a_rolling_slot_and_dispatch_one_per_cycle():
    app, _, repo, *_ = service(services=CFG)
    failed_transfer(app)
    original = app._load_state()["items"][HASH_A]
    rows = {letter * 40: {**original, "task_id": "task" + letter, "name": letter} for letter in "abc"}
    repo.set_cache(app.namespace, app.state_key, {"version": 1, "items": rows})
    for row in app.rescue_tasks()["items"]:
        app.request_retry(row["retry_id"])
    app.run_offload_cycle()
    assert len(read_job_rows(app.jobs)) == 1
    assert sum(bool(r.get("retry_pending")) for r in app.rescue_tasks()["items"]) == 1
    app.run_offload_cycle()
    app.run_offload_cycle()
    assert len(read_job_rows(app.jobs)) == 2
    waiting = [r for r in app.rescue_tasks()["items"] if r.get("retry_pending")]
    assert len(waiting) == 1
    app._update_item(HASH_A, phase="retrieved", retrieve="", retrieve_job_id="")
    app.run_offload_cycle()
    assert len(read_job_rows(app.jobs)) == 3
    assert not any(r.get("retry_pending") for r in app.rescue_tasks()["items"])


def test_request_mid_cycle_survives_snapshot_write_and_does_not_mutate_other_failure():
    app, _, repo, *_ = service(services=CFG)
    failed_transfer(app)
    state = app._load_state()
    state["items"]["f" * 40] = {**state["items"][HASH_A], "name": "Other", "task_id": "OtherTask"}
    repo.set_cache(app.namespace, app.state_key, state)
    token = retry_id(app)
    original = app.capabilities

    def click_while_reading_qb():
        app.request_retry(token)
        return []

    app.capabilities = replace(original, torrents=click_while_reading_qb)
    app.run_offload_cycle()
    assert app.rescue_tasks()["items"][0]["retry_pending"]
    app.capabilities = original
    app.run_offload_cycle()
    a, b = app.rescue_tasks()["items"]
    assert a["retrieve"] == "queued" and b["failure"]["retry"] == "manual"
    assert not b["retry_pending"] and len(read_job_rows(app.jobs)) == 1


def test_early_worker_wakeup_does_not_advance_unrelated_downloads_or_defer_the_normal_tick(monkeypatch):
    other = "f" * 40
    app, qb, _, _, client = service(
        services=CFG, torrents=[torrent(other, "stalledDL", last_activity=1)],
        responses=[refresh_response(), {"task": {"id": "unrelated"}}],
    )
    failed_transfer(app)
    app.request_retry(retry_id(app))
    worker = Worker.__new__(Worker)
    worker.owner = "worker"
    worker.pikpak = app
    worker.last_pikpak_offload = NOW - 295
    worker.runtime = SimpleNamespace(repository=SimpleNamespace(
        acquire_lease=lambda *_: True, release_lease=lambda *_: None,
    ))
    monkeypatch.setattr("ab_monitor.worker.time.time", lambda: NOW + 1)
    worker.schedule_pikpak_offload()
    assert app._load_state()["items"][HASH_A]["retrieve"] == "queued"
    assert not qb.calls and not client.requests
    monkeypatch.setattr("ab_monitor.worker.time.time", lambda: NOW + 5)
    worker.schedule_pikpak_offload()
    assert app._load_state()["items"][other]["phase"] == "submitted"
