"""Reasons must survive the live cycle, its quieter successors and older cache rows."""
from __future__ import annotations

import errno
import json
import urllib.error
from typing import Any

import pytest
from ab_monitor.jobs.service import BackgroundJobService
from test_pikpak import HASH_A, HASH_B, NOW, http_error, refresh_response, service, torrent

CFG = {"pikpak_enabled": True, "pikpak_refresh_token": "R"}
PRIVATE = "private-value-944"


@pytest.mark.parametrize(("payload", "code"), [
    ({"error_code": 8, "error_description": "Insufficient storage for this file"}, "storage_full"),
    ({"error": "not_enough_space", "error_description": "upload unavailable"}, "storage_full"),
    ({"error_code": "STORAGE_QUOTA_EXCEEDED"}, "storage_full"),
    ({"error": {"reason": "insufficientStorageQuota"}}, "storage_full"),
    ({"error": "雲端儲存空間已滿"}, "storage_full"),
    ({"error_description": "云盘可用容量不足"}, "storage_full"),
    ({"error_code": 8, "error_description": "file format error"}, "rejected"),
    ({"error": "traffic_quota_exceeded"}, "traffic_limit"),
    ({"error": "invalid_grant"}, "credentials"),
    ({"error": "resource_not_found"}, "missing_source"),
    ({"error": "file_size_limit_exceeded"}, "rejected"),
    ({"error_description": "storage service offline"}, "rejected"),
    ({"error_description": "request refused"}, "rejected"),
])
def test_submission_reports_safe_specific_reason_even_after_quiet_tick(payload, code, caplog) -> None:
    built, qb, repo, _, _ = service(
        services=CFG, torrents=[torrent(HASH_A, "stalledDL", last_activity=1)],
        responses=[refresh_response(), http_error(400, {**payload, "message": "https://host/" + PRIVATE})],
    )
    result = built.run_offload_cycle()
    assert result["errors"] == 1
    assert result["failure_counts"] == {code: 1}
    report = built.rescue_tasks()
    row = report["items"][0]
    assert row["failure"]["stage"] == "submit"
    assert row["failure"]["code"] == code
    assert row["failure"]["retry"] == "cycle"
    assert PRIVATE not in json.dumps([report, result, built.status_summary()]) + caplog.text
    row = repo.entries[(built.namespace, built.state_key)]["value"]["items"][HASH_A]
    row["phase"] = "failed"
    qb.items = []
    result = built.run_offload_cycle()
    assert result["errors"] == 0
    assert result["failure_counts"] == {code: 1}
    report = built.rescue_tasks()
    assert not report["items"]
    assert report["failures"][0]["failure"]["code"] == code
    assert report["failures"][0]["failure"]["retry"] == "conditional"


def seed(items: dict[str, Any]):
    built, _, repo, _, opener = service(services=CFG, now=NOW)
    repo.set_cache(built.namespace, built.state_key, {"version": 1, "items": items}, ts=NOW)
    return built, opener


def test_legacy_failed_rows_appear_even_when_over_50_active_and_status_is_active() -> None:
    items = {f"{i:040x}": {"phase": "running", "name": "active"} for i in range(65)}
    items[HASH_A] = {"phase": "failed", "name": "A", "magnet": PRIVATE, "updated_at": NOW,
                     "error": f"PikPak 拒绝了该请求（HTTP 400，错误码 8）：Insufficient_Storage {PRIVATE}"}
    items[HASH_B] = {"phase": "retrieved", "error": PRIVATE, "retrieve_error": "timeout"}
    built, _ = seed(items)
    before = json.dumps(items)
    report = built.rescue_tasks()
    assert len(report["items"]) == 50
    assert len(report["failures"]) == 1
    assert report["failure_counts"] == {"storage_full": 1}
    assert report["failures"][0]["failure"]["code"] == "storage_full"
    assert PRIVATE not in json.dumps([report, built.status_summary()])
    assert json.dumps(items) == before


def test_retrieval_and_traffic_statuses_do_not_report_cloud_completion_as_local_success() -> None:
    built, _ = seed({
        HASH_A: {"phase": "complete", "retrieve_failed": True, "retrieve_error": "<urlopen error 响应读取失败>",
                 "progress": 100, "size": 400, "retrieve_total": 200, "retrieve_bytes": 20},
        HASH_B: {"phase": "complete", "retrieve_deferred": "2026-10-01", "progress": 100},
    })
    report = built.rescue_tasks()
    a, b = sorted(report["items"], key=lambda r: r["hash"])
    assert a["failure"]["code"] == "network"
    assert a["failure"]["stage"] == "retrieve" and a["failure"]["retry"] == "manual"
    assert a["progress"] == 10 and a["completed_size"] == 20
    assert b["failure"]["code"] == "daily_limit" and b["failure"]["retry"] == "tomorrow"
    assert not report["failures"]


def test_polling_transient_failure_is_cleared_only_after_recovery() -> None:
    built, opener = seed({HASH_A: {"phase": "running", "task_id": "T1", "name": "A"}})
    opener.responses.extend([refresh_response(), urllib.error.URLError("timed out " + PRIVATE),
                             {"task": {"phase": "PHASE_TYPE_RUNNING", "progress": 30}}])
    built.run_offload_cycle()
    row = built.rescue_tasks()["items"][0]
    assert row["failure"]["code"] == "timeout" and row["failure"]["stage"] == "poll"
    assert PRIVATE not in json.dumps(row)
    assert not built.run_offload_cycle().get("failure_counts")
    assert not built.rescue_tasks()["items"][0].get("failure")


def test_poll_payload_error_keeps_provider_reason_and_stage() -> None:
    built, opener = seed({HASH_A: {"phase": "running", "task_id": "T1"}})
    opener.responses.extend([refresh_response(), {"task": {
        "phase": "PHASE_TYPE_ERROR", "status": "ERROR", "error_description": "no more storage space " + PRIVATE,
    }}])
    summary = built.run_offload_cycle()
    row = built.rescue_tasks()["failures"][0]
    assert row["failure"]["stage"] == "cloud"
    assert row["failure"]["code"] == "storage_full"
    assert summary["errors"] == 1 and PRIVATE not in json.dumps([summary, row])


@pytest.mark.parametrize(("exc", "code"), [
    (OSError(errno.ENOSPC, "disk write failed"), "local_full"),
    (OSError(errno.EDQUOT, "quota"), "local_full"),
    (TimeoutError(), "timeout"),
    (urllib.error.URLError("network unreachable"), "network"),
    (ValueError("取回文件超过预期大小"), "integrity"),
    (PermissionError("denied"), "local_access"),
    (ValueError("没有可取回的文件"), "missing_source"),
    (ValueError("unknown " + PRIVATE), "unknown"),
])
def test_job_exception_categories(exc, code) -> None:
    from ab_monitor.domain.pikpak_failures import reason_code
    assert reason_code(exc, stage="retrieve") == code


def test_old_failed_public_job_never_exposes_exception_detail() -> None:
    job = BackgroundJobService.public_projection({
        "type": "pikpak_retrieve", "status": "failed", "error": "urlopen error " + PRIVATE,
        "message": "PikPak 取回失败，已达重试上限，请检查 PikPak 云端文件。",
    })
    assert PRIVATE not in json.dumps(job)
    assert job["error_key"] == "pikpak.reason.network"
    assert "网络" in job["error"]
