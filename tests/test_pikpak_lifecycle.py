"""Safety and liveness across worker ticks, account changes and interrupted transfers."""
from __future__ import annotations

import os
import urllib.error
from dataclasses import replace

import pytest
from ab_monitor.domain.pikpak_failures import reason_code
from ab_monitor.jobs import JobActor
from ab_monitor.services import pikpak_verification
from ab_monitor.services.pikpak_cleanup import JOB_TYPE, queue_cleanup
from job_domain_test_support import read_job_rows
from test_pikpak import HASH_A, HASH_B, NOW, complete_item, refresh_response, service
from test_pikpak_rolling import Drive

CFG = {"pikpak_enabled": True, "pikpak_refresh_token": "R"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr("ab_monitor.agents.network.pinned_public_target", lambda url: ("cdn.example", "93.184.216.34"))
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)


@pytest.mark.parametrize(("message", "expected"), [
    ("No permission to use cloud storage", "cloud_access"),
    ("No such file in storage", "missing_source"),
    ("no free space left", "storage_full"),
    ("storage quota exceeded", "storage_full"),
    ("Storage service temporarily unavailable", "unavailable"),
    ("cloud_space_not_enough", "storage_full"),
    ("storage access not allowed", "cloud_access"),
    ("HTTP 507", "storage_full"),
    ("No space left on device", "local_full"),
    (urllib.error.URLError(TimeoutError()), "timeout"),
    ({"error": "NO_STORAGE_SPACE"}, "storage_full"),
])
def test_storage_diagnosis_needs_capacity_evidence(message, expected):
    assert reason_code(message) == expected


@pytest.mark.parametrize("reason", ["network", "timeout", "integrity", "missing_source", "stopped", "disabled",
                                   "already_tried", "early", "no_proof", "wrong_magnet", "cloud_error"])
def test_exhausted_transfers_have_at_most_one_delayed_transient_recovery(tmp_path, reason):
    drive = Drive(tmp_path)
    app = drive.service
    instant = NOW - 3600 * (1 if reason == "early" else 7)
    app.clock = lambda: instant - 600
    drive.settings.services["pikpak_stalled_hours"] = 1
    enabled = reason != "disabled"
    drive.settings.services["pikpak_rolling_enabled"] = enabled
    code = reason if reason in {"timeout", "integrity", "missing_source", "stopped"} else "network"
    app.run_offload_cycle()
    origin = drive.item
    complete_item(app, extra={
        **origin, "task_id": "T", "file_id": "" if reason == "no_proof" else "video",
        "magnet": "magnet:?xt=urn:btih:" + (HASH_B if reason == "wrong_magnet" else HASH_A),
        "phase": "failed" if reason == "cloud_error" else "complete",
        "updated_at": instant, "submitted_at": instant - 600, "retrieve_failed": True,
        "retrieve_attempts": 3, "recovery_attempted": reason == "already_tried",
        "retrieve_error": "<urlopen error 响应读取失败>", "retrieve_error_code": "" if reason == "network" else code,
    })
    app.clock = lambda: NOW
    drive.qb.items = []
    assert not read_job_rows(app.jobs)
    app.run_offload_cycle()
    if reason not in {"network", "timeout"}:
        assert not read_job_rows(app.jobs)
        return
    assert drive.item["recovery_attempted"]
    job = drive.job("pikpak_retrieve")
    app._collect_task_files = lambda *_: (_ for _ in ()).throw(TimeoutError())
    app.run_retrieve_job(job)
    assert drive.item["retrieve_failed"]
    assert not drive.released
    app.clock = lambda: NOW + 86400
    app.run_offload_cycle()
    assert not any(j["status"] == "queued" for j in read_job_rows(app.jobs).values())


@pytest.mark.parametrize("field", ["task_id", "submitted_at", "retrieve_job_id"])
def test_old_transfer_cannot_overwrite_superseding_job(tmp_path, field):
    drive = Drive(tmp_path)
    app = drive.service
    app.run_offload_cycle()
    app.run_offload_cycle()
    job = drive.job("pikpak_retrieve")
    substitute = NOW + 55 if field == "submitted_at" else "different"
    first = app._collect_task_files

    def change_source(fid):
        result = first(fid)
        app._update_item(HASH_A, **{field: substitute, "retrieve_bytes": 17, "retrieve": "queued"})
        return result

    app._collect_task_files = change_source
    app.run_retrieve_job(job)
    assert drive.item[field] == substitute
    assert drive.item["phase"] == "complete" and drive.item["retrieve_bytes"] == 17
    assert read_job_rows(app.jobs)[job]["status"] == "failed"
    assert not list(tmp_path.rglob("*.mkv"))
    assert not drive.released


def test_queued_cleanup_cancellation_is_not_undone_on_next_tick(tmp_path):
    drive = Drive(tmp_path)
    assert drive.retrieve()["status"] == "succeeded"
    app = drive.service
    queue_cleanup(app)
    job = drive.job(JOB_TYPE)
    app.runtime.job_board.service.job_action({"job_id": job, "action": "cancel"}, JobActor.system())
    assert read_job_rows(app.jobs)[job]["status"] == "canceled"
    for _ in range(3):
        app.run_offload_cycle()
    assert not any(j["status"] == "queued" for j in read_job_rows(app.jobs).values())
    assert drive.item["cleanup"] == "retained"
    assert not drive.released


@pytest.mark.parametrize("change", ["account", "replace_in_place", "symlink", "generation", "cleanup_job"])
def test_pinned_local_and_owner_are_rechecked_during_release(tmp_path, monkeypatch, change):
    drive = Drive(tmp_path)
    assert drive.retrieve()["status"] == "succeeded"
    app = drive.service
    original = app._release_cloud_video
    target = tmp_path / "Show" / "episode.mkv"

    def concurrent(file_id, *, preflight):
        if change == "account":
            drive.settings.services["pikpak_rolling_enabled"] = False
        if change == "replace_in_place":
            info = target.stat()
            target.write_bytes(b"x" * info.st_size)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        if change == "symlink":
            moved = tmp_path / "other"
            target.parent.rename(moved)
            target.parent.symlink_to(moved, target_is_directory=True)
        if change == "generation":
            app._update_item(HASH_A, submitted_at=drive.item["submitted_at"] - 1)
        if change == "cleanup_job":
            app._update_item(HASH_A, cleanup_job_id="other")
        original(file_id, preflight=preflight)

    monkeypatch.setattr(app, "_release_cloud_video", concurrent)
    assert drive.cleanup()["status"] == "failed"
    assert not drive.released
    if change not in {"generation", "cleanup_job"}:
        assert drive.item["cleanup"] == "blocked" and not drive.item.get("cleanup_intent")


def test_token_only_rebind_never_inherits_a_previous_accounts_credentials_or_tasks():
    app, _, _, settings, _ = service(services={
        **CFG, "pikpak_username": "old", "pikpak_password": "old-pass",
    }, responses=[{**refresh_response(), "sub": "new-user"}, {}])
    complete_item(app)
    app.bind("", "", refresh_token="new-own-token")
    assert not settings.services.get("pikpak_password")
    assert not settings.services.get("pikpak_username")
    assert app._load_state()["items"] == {}


def test_new_tasks_without_verified_account_cannot_later_inherit_one(tmp_path):
    drive = Drive(tmp_path)
    drive.subject = ""
    drive.retrieve()
    drive.subject = "owner"
    drive.service._access_token = ""
    drive.service.run_offload_cycle()
    for job in read_job_rows(drive.service.jobs).values():
        if job["type"] == JOB_TYPE:
            drive.service.run_cleanup_job(job["id"])
    assert not drive.released


def test_stalled_retrieval_queue_is_repaired_after_job_cancellation(tmp_path):
    drive = Drive(tmp_path)
    app = drive.service
    app.run_offload_cycle()
    app.run_offload_cycle()
    job = drive.job("pikpak_retrieve")
    app.runtime.job_board.service.job_action({"job_id": job, "action": "cancel"}, JobActor.system())
    assert read_job_rows(app.jobs)[job]["status"] == "canceled"
    app.run_offload_cycle()
    new_job = drive.job("pikpak_retrieve")
    assert drive.item["retrieve_job_id"] == new_job and new_job != job
    app.run_retrieve_job(new_job)
    assert drive.item["phase"] == "retrieved"
    assert not drive.released


def test_transfer_jobs_never_expose_server_paths(tmp_path):
    drive = Drive(tmp_path)
    job = drive.retrieve()
    assert job["status"] == "succeeded"
    public = drive.service.jobs.queries.public_projection(job)
    assert str(tmp_path) not in str(public)
    assert public["title_key"] and public["message_key"]
    assert not drive.released


def test_account_rotation_during_refresh_cannot_overwrite_the_new_binding(tmp_path):
    drive = Drive(tmp_path)

    def changing(request, timeout):
        drive.settings.services.update(pikpak_refresh_token="changed")
        return drive.open(request, timeout)

    app = drive.service
    app.capabilities = replace(app.capabilities, open_response=changing)
    app.run_offload_cycle()
    assert drive.settings.services["pikpak_refresh_token"] == "changed"
    assert not drive.released and not app._access_token


def test_later_retrieval_and_cleanup_failures_survive_the_legacy_active_page_limit():
    app, _, repo, _, _ = service(services=CFG)
    rows = {f"{i:040x}": {"phase": "running", "submitted_at": i} for i in range(72)}
    rows[HASH_A] = {"phase": "complete", "retrieve_failed": True, "retrieve_error": "timeout", "submitted_at": NOW}
    rows[HASH_B] = {"phase": "retrieved", "cleanup": "blocked", "cleanup_reason": "auth", "submitted_at": NOW}
    repo.set_cache(app.namespace, app.state_key, {"version": 1, "items": rows}, ts=NOW)
    result = app.rescue_tasks()
    assert len(result["items"]) == 50
    assert {f["failure"]["code"] for f in result["failures"]} == {"timeout", "auth"}
    assert not ({r["hash"] for r in result["items"]} & {r["hash"] for r in result["failures"]})


@pytest.mark.parametrize(("quota", "free"), [
    ({"limit": "128", "usage": "89"}, 39),
    ({"limit": 31, "usage": 42}, 0),
    ({"limit": "8", "usage": 0}, 8),
    ({"limit": 123}, None),
    ({"usage": "8", "limit": 0}, None),
    ({"usage": -1, "limit": 120}, None),
    ({"limit": "256", "usage": "many"}, None),
    ([], None),
])
def test_manager_connection_test_shows_only_provable_cloud_capacity(quota, free):
    app, *_ = service(services=CFG, responses=[refresh_response(), {"quota": quota, "private": "never-expose"}])
    result = app.test()
    assert "never-expose" not in str(result)
    if free is not None:
        assert result["storage"]["available_bytes"] == free
        assert set(result["storage"]) == {"available_bytes", "used_bytes", "limit_bytes"}
    else:
        assert result.get("storage") is None
    assert "storage" not in app.rescue_tasks()



def test_rescue_polling_reads_account_settings_once_per_snapshot(monkeypatch):
    app, _, repo, _, _ = service(services=CFG)
    rows = {f"{i:040x}": {"phase": "failed", "error": "Insufficient storage"} for i in range(200)}
    repo.set_cache(app.namespace, app.state_key, {"version": 1, "items": rows}, ts=NOW)
    settings = app.settings
    calls = []
    def read():
        calls.append(1)
        return settings()
    monkeypatch.setattr(app, "settings", read)
    assert len(app.rescue_tasks()["failures"]) == 200
    assert len(calls) == 1
    assert len(app.status_summary()["items"]) == 50
    assert len(calls) == 2


def test_old_tick_cannot_restore_the_prior_accounts_state_after_token_only_rebind(tmp_path):
    drive = Drive(tmp_path)
    app = drive.service
    app.run_offload_cycle()
    stale = app._load_state()
    old = app.settings()
    drive.settings.services.update(pikpak_account_epoch="new", pikpak_refresh_token="replaced")
    app._clear_offload_state()
    app._save_state(stale, status="active", now=NOW + 1, cfg=old)
    assert not app._load_state()["items"]
