"""History expiry cannot turn an existing rescue attempt into new consent."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from ab_monitor.services import pikpak, pikpak_verification
from ab_monitor.services.pikpak_cleanup import JOB_TYPE, queue_cleanup
from job_domain_test_support import read_job_rows
from test_pikpak import HASH_A, HASH_B, NOW
from test_pikpak_rolling import Drive


def aged_drive(tmp_path, monkeypatch, phase: str, pressure: str) -> Drive:
    monkeypatch.setattr("ab_monitor.agents.network.pinned_public_target", lambda url: ("cdn.example", "93.184.216.34"))
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)
    drive = Drive(tmp_path)
    rows = {HASH_A: {"phase": phase, "task_id": "prior", "submitted_at": NOW - 3600, "updated_at": NOW,
                     "name": "Show", "attempts": 3}}
    now = NOW + 31 * 86400
    if pressure == "limit":
        now = NOW + 7200
        monkeypatch.setattr(pikpak, "TRACKED_ITEM_CAP", 1)
        rows[HASH_B] = {"phase": "exists", "updated_at": NOW + 1, "name": "Newer"}
    drive.repo.set_cache(drive.service.namespace, drive.service.state_key, {"version": 1, "items": rows}, ts=NOW)
    drive.service.clock = lambda: now
    # Assume even the replacement task and file are genuinely fresh and match.
    stamp = datetime.fromtimestamp(now, UTC).isoformat()
    drive.task.update(created_time=stamp, updated_time=stamp)
    drive.entries["video"]["created_time"] = stamp
    return drive


def interrupt(drive: Drive, mode: str) -> None:
    qb = drive.qb.items
    if mode == "offline":
        drive.qb.items = OSError("qB unavailable")
    elif mode == "paused":
        drive.settings.services["pikpak_enabled"] = False
    elif mode == "quota":
        drive.settings.services["pikpak_daily_traffic_gb"] = 1
        drive.service._record_traffic(2 * 1024**3, force=True)
    else:
        return
    result = drive.service.run_offload_cycle()
    assert result["submitted_now"] == 0 and HASH_A not in drive.service._load_state()["items"]
    drive.settings.services.update(pikpak_enabled=True, pikpak_daily_traffic_gb=0)
    drive.qb.items = qb


@pytest.mark.parametrize("pressure", ["days", "limit"])
@pytest.mark.parametrize("mode", ["normal", "offline", "paused", "quota"])
@pytest.mark.parametrize("phase", ["complete", "failed", "exists", "retrieved"])
def test_pruned_history_does_not_grant_deletion_or_repeat_delivered_downloads(tmp_path, monkeypatch, pressure, mode, phase):
    drive = aged_drive(tmp_path, monkeypatch, phase, pressure)
    interrupt(drive, mode)
    app = drive.service
    if phase == "retrieved":
        assert app.run_offload_cycle()["submitted_now"] == 0
        assert not drive.calls
    else:
        assert drive.retrieve()["status"] == "succeeded"
        assert drive.item["task_id"] == "T" and not drive.item["rolling"]
        assert not drive.item["created_by_project"] and drive.item["cleanup"] == "retained"
        queue_cleanup(app)
        assert not any(row["type"] == JOB_TYPE for row in read_job_rows(app.jobs).values())
    assert not drive.released
    assert not any("prior" in target for _, target in drive.calls)


@pytest.mark.parametrize("phase", ["complete", "retrieved"])
def test_history_ends_only_after_qb_reports_task_removed(tmp_path, monkeypatch, phase):
    drive = aged_drive(tmp_path, monkeypatch, phase, "days")
    qb = drive.qb.items
    interrupt(drive, "offline")
    drive.qb.items = []
    assert drive.service.run_offload_cycle()["submitted_now"] == 0
    drive.qb.items = qb
    assert drive.retrieve()["status"] == "succeeded"
    assert drive.item["rolling"] and drive.item["cleanup"] == "pending"
    assert not drive.released


@pytest.mark.parametrize("bad", [None, {}, {"status": "offline"}, [{}], [{"hash": ""}], [{"hash": " " + HASH_A}]])
def test_runtime_cannot_lose_history_on_an_invalid_qb_reply(tmp_path, monkeypatch, bad):
    from ab_monitor.integrations.qb import QbClient
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_pikpak_rescue_api import config_for

    with TestClient(create_app(config_for(tmp_path))) as client:
        read = client.app.state.runtime.pikpak.torrents
        monkeypatch.setattr(QbClient, "get_json", lambda *_: bad)
        with pytest.raises(RuntimeError, match="inventory"):
            read()
        for valid in ([], [{"hash": HASH_A}]):
            monkeypatch.setattr(QbClient, "get_json", lambda *_, rows=valid: rows)
            assert read() == valid


@pytest.mark.parametrize("phase", ["failed", "retrieved"])
def test_malformed_inventory_cannot_retire_existing_markers(tmp_path, monkeypatch, phase):
    drive = aged_drive(tmp_path, monkeypatch, phase, "days")
    qb = drive.qb.items
    drive.qb.items = [{"hash": "incomplete"}]
    assert drive.service.run_offload_cycle()["submitted_now"] == 0
    drive.qb.items = qb
    if phase == "retrieved":
        assert drive.service.run_offload_cycle()["submitted_now"] == 0
    else:
        assert drive.retrieve()["status"] == "succeeded" and not drive.item["rolling"]


def test_pruned_legacy_retry_stays_out_of_scope_through_submit_failure(tmp_path, monkeypatch):
    from dataclasses import replace

    from test_pikpak import http_error

    drive = aged_drive(tmp_path, monkeypatch, "failed", "days")
    app = drive.service

    def short_outage(request, timeout):
        if request.get_method() == "POST" and request.full_url.endswith("/files"):
            raise http_error(507, {})
        return drive.open(request, timeout)

    app.capabilities = replace(app.capabilities, open_response=short_outage)
    assert app.run_offload_cycle()["submitted_now"] == 0
    assert drive.item["error_code"] == "storage_full"
    app.capabilities = replace(app.capabilities, open_response=drive.open)
    assert drive.retrieve()["status"] == "succeeded"
    assert not drive.item["rolling"] and drive.item["cleanup"] == "retained"
