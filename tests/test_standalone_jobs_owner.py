"""Standalone compatibility must use the same task rule owner as modern callers."""
from __future__ import annotations

import ast
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from ab_monitor.jobs.service import BackgroundJobService
from ab_monitor.jobs.store import CacheJobStore

NOW = "2026-10-07T10:00:00"

# 2026-12-03 审查: 冻结夹具录制后, 独立任务 owner 按 sync85「具体错误原因透出」、
# B1 i18n「job message keys」与 netdisk/aisubs_batch 任务类型扩展, 在公开视图与
# 持久化行上新增了以下协议字段。它们是对旧 owner 行为的声明性增量(其余行为
# 必须逐字段一致); 比较前从实际输出剥离, 并另行断言其取值形态, 冻结强度不变。
DECLARED_PROTOCOL_ADDITIONS = (
    "title_key", "title_params", "message_key", "message_params",
    "error_key", "error_params", "error_code", "netdisk", "aisubs_batch",
)


def _assert_declared_wellformed(value) -> None:
    """新增协议字段必须存在且形态受控: 协议键 None/str/dict, 任务扩展键 None/dict。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("title_key", "message_key", "error_key", "error_code"):
                assert item is None or isinstance(item, str), (key, item)
            elif key in ("title_params", "message_params", "error_params", "netdisk", "aisubs_batch"):
                assert item is None or isinstance(item, dict), (key, item)
            _assert_declared_wellformed(item)
    elif isinstance(value, list):
        for item in value:
            _assert_declared_wellformed(item)


def _strip_declared_additions(value):
    if isinstance(value, dict):
        return {key: _strip_declared_additions(item) for key, item in value.items()
                if key not in DECLARED_PROTOCOL_ADDITIONS}
    if isinstance(value, list):
        return [_strip_declared_additions(item) for item in value]
    return value


def store_for(rows):
    persisted = [copy.deepcopy(rows)]
    writes = []
    lock = threading.RLock()

    def write(document):
        persisted[0] = copy.deepcopy(document)
        writes.append(copy.deepcopy(document))

    return CacheJobStore(lambda: persisted[0], write, lock), persisted, writes


def test_cache_store_reads_latest_detached_document_and_serializes_updates():
    store, persisted, writes = store_for({"original": {"unknown": {"keep": True}}})
    first = store.read()
    first["original"]["unknown"]["keep"] = False
    assert persisted[0]["original"]["unknown"]["keep"] is True
    persisted[0]["external"] = {"id": "external"}
    assert "external" in store.read()
    barrier = threading.Barrier(4)

    def add(worker):
        barrier.wait(3)
        for counter in range(20):
            key = f"{worker}:{counter}"
            store.apply(lambda rows, key=key: rows.update({key: {"id": key}}))

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(add, range(4)))
    assert len(persisted[0]) == 82
    assert len(writes) == 80
    assert persisted[0]["original"] == {"unknown": {"keep": True}}


def test_standalone_restart_fails_queued_running_and_preserves_other_states(monkeypatch):
    from ab_monitor.jobs.contracts import parse_iso_timestamp
    monkeypatch.setattr("ab_monitor.jobs.service.time.time", lambda: parse_iso_timestamp(NOW))
    states = ["queued", "running", "waiting_input", "canceling", "canceled", "failed", "succeeded"]
    rows = {state: {"id": state, "status": state, "updated_at": NOW, "extra": {"keep": True}}
            for state in states}
    store, persisted, writes = store_for(rows)
    service = BackgroundJobService(store, clock_iso=lambda: NOW)
    service.fail_after_standalone_restart()
    assert len(writes) == 1
    for state in ["queued", "running"]:
        assert persisted[0][state] == {
            **rows[state], "status": "failed", "percent": 100,
            "error": "服务重启，后台任务未完成",
            "message": "服务重启导致该后台任务中断，请确认状态后重新提交。",
            "completed_at": NOW,
            # sync85 结构化错误协议: 重启失败没有归类键, 全部落 None。
            "message_key": None, "message_params": None,
            "error_key": None, "error_params": None,
        }
    for state in states[2:]:
        assert persisted[0][state] == rows[state]
    service.fail_after_standalone_restart()
    assert len(writes) == 1
    # The modern Web policy remains a no-op even when tasks are still running.
    store.replace_all(rows)
    service.recover_after_restart(requeue=False)
    assert persisted[0] == rows
    assert len(writes) == 2


def test_standalone_restart_only_persists_when_retention_changes():
    store, persisted, writes = store_for({
        "expired": {"status": "failed", "updated_at": "2000-01-01T00:00:00"},
        "waiting": {"status": "waiting_input", "extra": {"keep": True}},
    })
    BackgroundJobService(store).fail_after_standalone_restart()
    assert persisted[0] == {"waiting": {"status": "waiting_input", "extra": {"keep": True}}}
    assert writes == [persisted[0]]


def test_standalone_core_contains_no_duplicate_task_lifecycle_implementation():
    path = Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py"
    tree = ast.parse(path.read_text())
    monitor = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Monitor")
    assert any(isinstance(base, ast.Name) and base.id == "_MonitorJobsBridgeMixin" for base in monitor.bases)
    owned = {"jobs_payload", "job_action_payload", "cleanup_background_jobs_unlocked",
             "mark_stale_background_jobs", "recover_stale_background_jobs", "_public_job",
             "enqueue_subscribe_job", "enqueue_upload_finalize_job",
             "_subscribe_job_worker", "_upload_finalize_job_worker"}
    assert not owned.intersection(node.name for node in monitor.body if isinstance(node, ast.FunctionDef))


def test_actual_standalone_task_outputs_and_persistence_match_frozen_old_owner():
    from standalone_jobs_scenarios import capture
    fixture = Path(__file__).parent / "fixtures/standalone-jobs-5a41779d.json"
    frozen = json.loads(fixture.read_text())
    assert frozen["source_sha256"] == "f8a777b13e2e461e057a857262b19582ca81ac6e9787f2aa6aa1266acaed42fd"
    assert len(frozen["cases"]) == 31
    actual = capture()
    _assert_declared_wellformed(actual)
    assert _strip_declared_additions(actual) == frozen["cases"]


def test_standalone_uses_existing_modern_retention_and_public_privacy_rules():
    from standalone_jobs_scenarios import capture_extra
    fixture = Path(__file__).parent / "fixtures/standalone-jobs-extra-5a41779d.json"
    frozen = json.loads(fixture.read_text())
    assert frozen["source_sha256"] == "f8a777b13e2e461e057a857262b19582ca81ac6e9787f2aa6aa1266acaed42fd"
    expected = copy.deepcopy(frozen["cases"])
    assert len(expected) == 6
    # No second rule owner: standalone now applies the existing modern rules.
    # Only these explicitly declared differences from the old owner are allowed.
    empty_key, fresh_cancel, old_cancel, _, _, private = expected
    empty_key["persisted"]["fixture-new-job"].pop("action_key")
    empty_key["writes"][0]["fixture-new-job"].pop("action_key")
    fresh_cancel["outcome"]["returned"]["active_count"] = 1
    old_cancel["persisted"] = copy.deepcopy(old_cancel["initial"])
    old_cancel["writes"] = []
    old_cancel["outcome"] = copy.deepcopy(fresh_cancel["outcome"])
    old_cancel["outcome"]["returned"]["jobs"][0]["updated_at"] = "2026-10-05T10:00:00"
    public = private["outcome"]["returned"]["jobs"][0]
    public["message"] = "server [本地路径]"
    public["error"] = "failed [本地路径]"
    # The shipped AI subtitle extension adds a nullable public view even on
    # ordinary jobs; raw persistence and all existing lifecycle rules stay exact.
    empty_key["outcome"]["returned"]["job"]["aisubs"] = None
    for case in (fresh_cancel, old_cancel, private):
        case["outcome"]["returned"]["jobs"][0]["aisubs"] = None
    actual = capture_extra()
    _assert_declared_wellformed(actual)
    assert _strip_declared_additions(actual) == expected


@pytest.mark.parametrize("source", [
    "class Monitor(_MonitorJobsBridgeMixin):\n def jobs_payload(self, user):\n  return {}\n",
    "class Monitor(_MonitorJobsBridgeMixin):\n pass\nMonitor.jobs_payload = alternative\n",
    "class Monitor(_MonitorJobsBridgeMixin):\n pass\nowner = Monitor\nsetattr(owner, name, alternative)\n",
    "class Monitor:\n pass\n",
])
def test_gate_rejects_restoring_duplicate_standalone_task_rules(tmp_path, source):
    import runpy
    gate = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_job_domain_boundaries.py"))
    path = tmp_path / "ab_bangumi_monitor.py"
    path.write_text(source)
    assert gate["find_standalone_violations"](path)
