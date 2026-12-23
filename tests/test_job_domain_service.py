"""Job domain contract tests: BackgroundJobService runs standalone (no legacy core).

覆盖: 提交幂等/业务去重/终态复用, 原子领取与执行令牌(迟到写回拒绝), 取消
保护, 权限矩阵与公开字段白名单, 读取零持久化与清理单飞, 恢复规则, 历史
数据保持, 以及跨进程提交一致性的基础形态。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.jobs import (
    BackgroundJobService,
    ClaimOutcome,
    DedupePolicy,
    DeleteOp,
    InsertOp,
    JobActor,
    JobSubmission,
    MonitorJobsBridgeMixin,
    SqliteJobStore,
    UpdateOp,
)
from ab_monitor.jobs.contracts import parse_iso_timestamp
from ab_monitor.jobs.legacy_bridge import submit_subscribe_job, submit_upload_finalize_job
from ab_monitor.repositories.state import StateRepository
from job_domain_test_support import legacy_job_update, read_job_rows, seed_job_store

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"

USER = {"id": "u1", "username": "user-one", "role": "user"}
ADMIN = {"id": "u-admin", "username": "admin-one", "role": "admin"}


def iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))


def make_service(tmp_path: Path, **kwargs: Any) -> tuple[BackgroundJobService, StateRepository]:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    store = SqliteJobStore(repo, tmp_path / "background-jobs.lock")
    from job_domain_test_support import register_job_store
    return register_job_store(BackgroundJobService(store, **kwargs), store), repo


def seed(service: BackgroundJobService, jobs: dict[str, dict[str, Any]]) -> None:
    seed_job_store(service, json.loads(json.dumps(jobs)))


def count_job_writes(repo: StateRepository) -> dict[str, int]:
    calls = {"background_jobs": 0}
    original = repo.set_cache

    def wrapper(namespace: str, key: str, value: Any, expires_at: float | None = None, ts: float | None = None) -> None:
        if namespace == "background_jobs":
            calls["background_jobs"] += 1
        original(namespace, key, value, expires_at=expires_at, ts=ts)

    repo.set_cache = wrapper  # type: ignore[method-assign]
    return calls


def wait_until(predicate: Any, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def simple_submission(**overrides: Any) -> JobSubmission:
    fields: dict[str, Any] = {
        "job_type": "quark_fetch",
        "title": "网盘取回：测试",
        "actor": JobActor.from_user(USER),
        "message": "已加入后台任务。",
        "idempotency_key": "quark-fetch:u1:abc",
        "percent": 2,
    }
    fields.update(overrides)
    return JobSubmission(**fields)


# ---------------------------------------------------------------- independence


def test_jobs_package_imports_without_legacy_core() -> None:
    """G2: 任务域包独立加载, 不拉起旧核心/兼容服务器。"""
    code = (
        "import sys; import ab_monitor.jobs; "
        "assert 'ab_monitor_legacy_core' not in sys.modules, 'legacy core leaked'; print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(BACKEND_DIR), "PATH": ""},
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


# --------------------------------------------------------------------- submit


def test_submit_is_idempotent_by_action_key(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    dedupe = DedupePolicy(match=lambda job: str(job.get("action_key") or "") == "quark-fetch:u1:abc")
    first = service.submit(simple_submission(), dedupe=dedupe)
    second = service.submit(simple_submission(), dedupe=dedupe)
    assert first.created and not second.created
    assert first.job["id"] == second.job["id"]
    assert len(read_job_rows(service)) == 1


def test_submit_dedupe_expresses_business_rule_as_predicate(tmp_path: Path) -> None:
    """媒体扫描式规则: 任意活跃扫描的根集合与请求根有交集即视为已有任务。"""
    service, _repo = make_service(tmp_path)
    seed(service, {
        "media-1": {
            "id": "media-1", "type": "media_scan", "status": "running", "percent": 10,
            "title": "增量扫描", "owner_id": "system", "dedupe_key": "media-scan:2:0",
            "created_at": iso(time.time() - 60), "updated_at": iso(time.time() - 10),
        },
    })

    def roots_of(job: Any) -> set[int]:
        raw = str(job.get("dedupe_key") or "")
        if not raw.startswith("media-scan:"):
            return set()
        root_part = raw.split(":", 1)[1].rsplit(":", 1)[0]
        found = set()
        for value in root_part.split(","):
            try:
                found.add(int(value))
            except ValueError:
                continue
        return found

    def overlap_policy(requested_roots: set[int]) -> DedupePolicy:
        return DedupePolicy(
            match=lambda job, roots=requested_roots: job.get("type") == "media_scan" and bool(roots_of(job) & roots)
        )

    result = service.submit(
        simple_submission(job_type="media_scan", title="扫描", idempotency_key="", actor=JobActor.system(),
                          extra={"dedupe_key": "media-scan:2,7:0"}),
        dedupe=overlap_policy({2, 7}),
    )
    assert not result.created and result.job["id"] == "media-1"
    disjoint = service.submit(
        simple_submission(job_type="media_scan", title="扫描", idempotency_key="", actor=JobActor.system(),
                          extra={"dedupe_key": "media-scan:9:0"}),
        dedupe=overlap_policy({9}),
    )
    assert disjoint.created


def test_submit_reuses_terminal_row_and_resets_fields(tmp_path: Path) -> None:
    """agent_download 周期检查: 复用最新终态卡片, 清掉终态字段重新入队。"""
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "ag-1": {
            "id": "ag-1", "type": "agent_download", "status": "succeeded", "percent": 100,
            "title": "Agent 下载：旧标题", "owner_id": "u1", "action_key": "agent-follow:f1",
            "payload": {"proposal_id": "p1", "follow_id": "f1"},
            "created_at": iso(now - 3600), "updated_at": iso(now - 1800), "completed_at": iso(now - 1800),
            "error": None, "result": {"message": "done"}, "cancel_requested": True, "recovery_count": 1,
            "custom_extension": {"keep": "me"},
        },
    })

    def same_follow(job: Any) -> bool:
        payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
        return job.get("type") == "agent_download" and job.get("owner_id") == "u1" and str(payload.get("follow_id") or "") == "f1"

    result = service.submit(
        simple_submission(
            job_type="agent_download", title="Agent 下载：新标题", idempotency_key="agent-follow:f1",
            percent=4, extra={"queued_at": iso(now)},
        ),
        dedupe=DedupePolicy(
            match=same_follow,
            persist_on_existing=False,
            reuse_terminal=True,
            reuse_updates={"title": "Agent 下载：新标题", "action_key": "agent-follow:f1"},
            reuse_reset_fields=("completed_at", "error", "ai_error_summary", "ai_error_used", "result", "cancel_requested", "recovery_count"),
        ),
    )
    assert not result.created and result.reused
    stored = service.get("ag-1")
    assert stored is not None
    assert stored["status"] == "queued"
    for gone in ("completed_at", "error", "result", "cancel_requested", "recovery_count"):
        assert gone not in stored, gone
    # 未知扩展字段必须原样保留。
    assert stored["custom_extension"] == {"keep": "me"}
    assert len(read_job_rows(service)) == 1


@pytest.mark.parametrize("terminal", ["failed", "succeeded", "canceled"])
@pytest.mark.parametrize("old_anchor", [None, "epoch", "iso"])
def test_reused_card_starts_a_new_queue_wait(tmp_path: Path, terminal: str, old_anchor: str | None) -> None:
    from ab_monitor.worker import _job_age_seconds

    now = time.time()
    stamp = iso(now)
    service, _ = make_service(tmp_path, clock_iso=lambda: stamp)
    old: dict[str, Any] = {
        "id": "card", "type": "agent_search", "owner_id": "u1", "status": terminal,
        "title": "first", "title_key": "old.title", "title_params": {"n": 3}, "created_at": iso(now - 86400),
        "message": "ended", "message_key": "jobs.zombie.message", "message_params": {"n": 3},
        "error": "expired", "error_key": "jobs.zombie.error", "error_params": {"n": 3},
        "updated_at": iso(now - 600), "completed_at": iso(now - 600), "retry_not_before": now + 3600,
        "exec_token": "previous", "extension": {"data": 1}, "error_code": "PREVIOUS_ATTEMPT",
        "ai_error_failed": True, "cancelable": False, "cancel_block_reason": "committing",
    }
    if old_anchor:
        old["queued_at"] = now - 22000 if old_anchor == "epoch" else iso(now - 22000)
    seed(service, {"card": old})
    updates = {"title": "next", "message": "queued", "payload": {"run_id": "new"}}
    if old_anchor == "iso":
        updates.update(queued_at=iso(now - 22000), title_key="new.title", title_params={"n": 4})
    policy = DedupePolicy(match=lambda job: True, reuse_terminal=True, reuse_updates=updates,
                          reuse_reset_fields=("error", "completed_at", "ai_error_summary"))
    restriction = {"cancelable": False, "cancel_block_reason": "permanent"} if old_anchor == "iso" else {}
    submission = simple_submission(job_type="agent_search", extra=restriction)
    result = service.submit(submission, dedupe=policy)
    current = service.get("card")
    assert current and result.reused and result.job == current
    assert current["status"] == "queued" and current["created_at"] == old["created_at"]
    assert current["queued_at"] == current["updated_at"] == stamp
    assert 0 <= _job_age_seconds(current, now) < 2
    assert current["exec_token"] != old["exec_token"] and current["extension"] == old["extension"]
    assert current["payload"] == updates["payload"] and current["message"] == updates["message"]
    assert not any(current.get(k) for k in ("message_key", "message_params", "error", "error_key", "error_params",
                                           "error_code", "ai_error_failed", "completed_at", "retry_not_before"))
    assert service.public_projection(current)["cancelable"] == restriction.get("cancelable", True)
    assert current.get("cancel_block_reason") == restriction.get("cancel_block_reason")
    assert current.get("title_key") == updates.get("title_key")
    assert current.get("title_params") == updates.get("title_params")
    # A duplicate of a live attempt must not extend its deadline or reset its token.
    again = service.submit(submission, dedupe=policy)
    assert not again.reused and not again.created and service.get("card") == current


def test_submit_persists_cleaned_snapshot_when_returning_existing(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "keep": {"id": "keep", "type": "quark_fetch", "status": "running", "percent": 10, "title": "t",
                 "owner_id": "u1", "action_key": "quark-fetch:u1:abc",
                 "created_at": iso(now), "updated_at": iso(now)},
        "expired": {"id": "expired", "type": "quark_fetch", "status": "succeeded", "percent": 100, "title": "t",
                    "owner_id": "u1", "created_at": iso(now - 3 * 86400), "updated_at": iso(now - 2 * 86400),
                    "completed_at": iso(now - 2 * 86400)},
    })
    dedupe = DedupePolicy(match=lambda job: str(job.get("action_key") or "") == "quark-fetch:u1:abc")
    result = service.submit(simple_submission(), dedupe=dedupe)
    assert not result.created
    assert "expired" not in read_job_rows(service)  # 清理结果随提交落库(与旧行为一致)


# ---------------------------------------------------------------------- claim


def test_claim_is_atomic_and_type_safe(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    created = service.submit(simple_submission())
    job_id = created.job["id"]
    first = service.claim(job_id, "quark_fetch", initial={"percent": 6})
    assert isinstance(first, ClaimOutcome) and first.ok and first.token
    assert first.job is not None and first.job["status"] == "running" and first.job["percent"] == 6
    loser = service.claim(job_id, "quark_fetch")
    assert not loser.ok and loser.reason == "not-queued" and not loser.token
    service2_id = service.submit(simple_submission(idempotency_key="quark-fetch:u1:other", job_id="other-job")).job["id"]
    mismatch = service.claim(service2_id, "subscribe")
    assert not mismatch.ok and mismatch.reason == "type-mismatch"
    missing = service.claim("nope", "quark_fetch")
    assert not missing.ok and missing.reason == "missing"


def test_progress_rejects_stale_executor_after_requeue_and_reclaim(tmp_path: Path) -> None:
    """G5: 租约失效 -> 任务被重新入队并被新执行者领取后, 旧执行者的写回被拒。"""
    service, _repo = make_service(tmp_path)
    job_id = service.submit(simple_submission()).job["id"]
    first = service.claim(job_id, "quark_fetch")
    assert first.ok
    assert service.progress(job_id, token=first.token, percent=30).ok
    # 模拟 30 分钟无心跳后的恢复: 重新入队。
    stale = service.get(job_id)
    assert stale is not None
    stale["updated_at"] = iso(time.time() - 31 * 60)
    seed_job_store(service, {job_id: stale})
    stats = service.recover_stale()
    assert stats["recovered"] == 1
    second = service.claim(job_id, "quark_fetch")
    assert second.ok and second.token != first.token
    late = service.progress(job_id, token=first.token, percent=60)
    assert not late.ok and late.reason == "stale-token"
    assert service.progress(job_id, token=second.token, percent=60).ok


def test_touch_refreshes_updated_at_without_field_changes(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    job_id = service.submit(simple_submission()).job["id"]
    claim = service.claim(job_id, "quark_fetch")
    before = service.get(job_id)
    assert before is not None
    before["updated_at"] = iso(time.time() - 120)
    seed_job_store(service, {job_id: before})
    outcome = service.progress(job_id, token=claim.token)
    assert outcome.ok
    after = service.get(job_id)
    assert after is not None
    assert after["updated_at"] > before["updated_at"]


# -------------------------------------------------------------------- cancel


def test_canceled_job_refuses_all_updates(tmp_path: Path) -> None:
    service, repo = make_service(tmp_path)
    writes = count_job_writes(repo)
    job_id = service.submit(simple_submission()).job["id"]
    # 排队期取消: 立即终态 canceled(领取后取消才会进入 canceling)。
    service.job_action({"job_id": job_id, "action": "cancel"}, JobActor.from_user(USER))
    writes["background_jobs"] = 0
    stale = service.get(job_id)
    assert stale is not None and stale["status"] == "canceled"
    assert service.claim(job_id, "quark_fetch").reason == "not-queued"
    compat = legacy_job_update(service, job_id, {"status": "succeeded", "percent": 100})
    assert compat is not None and compat["status"] == "canceled"
    assert service.progress(job_id, percent=90).reason == "canceled"
    assert service.complete(job_id, message="done").reason == "canceled"
    assert service.fail(job_id, error="x").reason == "canceled"
    after = service.get(job_id)
    assert after is not None and after["updated_at"] == stale["updated_at"]
    assert writes["background_jobs"] == 0


def test_cancel_transitions_and_guards(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    queued_id = service.submit(simple_submission()).job["id"]
    result = service.job_action({"job_id": queued_id, "action": "cancel"}, JobActor.from_user(USER))
    assert result["ok"] is True and result["canceled"] is True and result["cancel_requested"] is False
    stored = service.get(queued_id)
    assert stored is not None and stored["status"] == "canceled" and stored["percent"] == 100

    running_id = service.submit(simple_submission(idempotency_key="k2", job_id="run-1")).job["id"]
    service.claim(running_id, "quark_fetch")
    result = service.job_action({"job_id": running_id, "action": "cancel"}, JobActor.from_user(USER))
    assert result["ok"] is True and result["cancel_requested"] is True
    stored = service.get(running_id)
    assert stored is not None and stored["status"] == "canceling" and stored["cancel_requested"] is True

    # 已终态: 明确失败语义, 不抛错。
    again = service.job_action({"job_id": queued_id, "action": "cancel"}, JobActor.from_user(USER))
    assert again["ok"] is False and again["cancel_failed"] is True and again["error"] == "任务已经完成，无法取消"

    # 不可取消阶段(upload qB 校验): 明确拒绝。
    locked = service.submit(simple_submission(idempotency_key="k3", job_id="up-1", extra={"cancelable": False})).job["id"]
    with pytest.raises(ValueError, match="qB 校验阶段不可取消"):
        service.job_action({"job_id": locked, "action": "cancel"}, JobActor.from_user(USER))


# ------------------------------------------------------- permissions / G3


def test_action_permissions_matrix(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "mine-done": {"id": "mine-done", "type": "download", "status": "succeeded", "percent": 100,
                      "title": "t", "owner_id": "u1", "created_at": iso(now - 60),
                      "updated_at": iso(now - 30), "completed_at": iso(now - 30)},
        "theirs-done": {"id": "theirs-done", "type": "download", "status": "failed", "percent": 100,
                        "title": "t", "owner_id": "someone-else", "created_at": iso(now - 60),
                        "updated_at": iso(now - 30), "completed_at": iso(now - 30)},
        "sys-failed": {"id": "sys-failed", "type": "media_scan", "status": "failed", "percent": 100,
                       "title": "扫描", "owner_id": "system", "system_task": True,
                       "created_at": iso(now - 60), "updated_at": iso(now - 30), "completed_at": iso(now - 30)},
        "sys-waiting": {"id": "sys-waiting", "type": "scrape_review", "status": "waiting_input", "percent": 100,
                        "title": "确认刮削", "owner_id": "system", "system_task": True, "cancelable": False,
                        "created_at": iso(now - 60), "updated_at": iso(now - 30)},
    })
    actor = JobActor.from_user(USER)
    admin = JobActor.from_user(ADMIN)

    # 本人可删; 删除同步持久化。
    assert service.job_action({"job_id": "mine-done", "action": "delete"}, actor)["deleted"] is True
    assert service.get("mine-done") is None
    # 他人任务: 本人不可见也不可操作; 管理员对非系统任务同样无权。
    with pytest.raises(ValueError, match="任务不存在或无权操作"):
        service.job_action({"job_id": "theirs-done", "action": "delete"}, actor)
    with pytest.raises(ValueError, match="任务不存在或无权操作"):
        service.job_action({"job_id": "theirs-done", "action": "delete"}, admin)
    # 管理员可删失败的系统任务; waiting_input 不是"进行中", 同样可删。
    assert service.job_action({"job_id": "sys-failed", "action": "delete"}, admin)["deleted"] is True
    assert service.job_action({"job_id": "sys-waiting", "action": "delete"}, admin)["deleted"] is True
    # 进行中的任务不可直接删除。
    active = service.submit(simple_submission(idempotency_key="k9", job_id="active-1")).job["id"]
    with pytest.raises(ValueError, match="任务尚未完成，请先取消任务"):
        service.job_action({"job_id": active, "action": "delete"}, actor)
    # 参数校验与旧语义一致。
    with pytest.raises(ValueError, match="job_id 不能为空"):
        service.job_action({"job_id": "", "action": "delete"}, actor)
    with pytest.raises(ValueError, match="action 必须是 delete 或 cancel"):
        service.job_action({"job_id": active, "action": "nuke"}, actor)


def test_list_visibility_recurring_collapse_and_projection_whitelist(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "own": {"id": "own", "type": "download", "status": "running", "percent": 40, "title": "my task",
                "owner_id": "u1", "owner_name": "user-one", "payload": {"secret": "path"},
                "action_key": "secret-key", "cancel_requested": False, "exec_token": "tok",
                "created_at": iso(now - 60), "updated_at": iso(now)},
        "other": {"id": "other", "type": "download", "status": "running", "percent": 40, "title": "hidden",
                  "owner_id": "u2", "created_at": iso(now - 60), "updated_at": iso(now)},
        "sys": {"id": "sys", "type": "media_scan", "status": "queued", "percent": 2, "title": "scan",
                "owner_id": "system", "owner_name": "系统", "system_task": True,
                "created_at": iso(now - 60), "updated_at": iso(now - 10)},
        "ag-a": {"id": "ag-a", "type": "agent_download", "status": "succeeded", "percent": 100,
                 "title": "Agent 下载：番剧", "owner_id": "u1", "payload": {"follow_id": "f1"},
                 "created_at": iso(now - 600), "updated_at": iso(now - 500), "completed_at": iso(now - 500)},
        "ag-b": {"id": "ag-b", "type": "agent_download", "status": "succeeded", "percent": 100,
                 "title": "Agent 下载：番剧", "owner_id": "u1", "payload": {"follow_id": "f1"},
                 "created_at": iso(now - 400), "updated_at": iso(now - 300), "completed_at": iso(now - 300)},
    })
    mine = service.list_for_user(JobActor.from_user(USER))
    assert mine["ok"] is True
    ids = [job["id"] for job in mine["jobs"]]
    assert "own" in ids and "other" not in ids and "sys" not in ids
    # 周期性 agent_download 只保留最新一张卡片。
    assert ("ag-a" in ids) != ("ag-b" in ids)
    assert mine["active_count"] == 1
    # 公开投影白名单: 路径/凭据/内部 payload/幂等键/执行令牌一律不出。
    own = next(job for job in mine["jobs"] if job["id"] == "own")
    for forbidden in ("owner_id", "owner_name", "payload", "action_key", "cancel_requested", "exec_token", "recovery_count"):
        assert forbidden not in own, forbidden
    assert own["owner"] == "user-one" and own["cancelable"] is True

    admin_view = service.list_for_user(JobActor.from_user(ADMIN))
    admin_ids = [job["id"] for job in admin_view["jobs"]]
    assert "sys" in admin_ids and "other" not in admin_ids


def test_actor_admin_semantics_follow_server_auth(tmp_path: Path) -> None:
    class FakeAuth:
        def is_admin(self, user: Any) -> bool:
            return bool(user.get("delegated"))

    delegated = {"id": "u9", "role": "user", "delegated": True}
    actor = JobActor.from_user(delegated, auth=FakeAuth())
    assert actor.is_admin is True
    assert JobActor.from_user(delegated).is_admin is False
    assert JobActor.from_user(ADMIN).is_admin is True
    system = JobActor.system()
    assert system.user_id == "system" and system.display_name == "系统" and system.is_admin is False


# ------------------------------------------------------------ read-only / G7


def test_list_read_path_performs_zero_persistent_writes(tmp_path: Path) -> None:
    service, repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "live": {"id": "live", "type": "download", "status": "running", "percent": 40, "title": "t",
                 "owner_id": "u1", "created_at": iso(now), "updated_at": iso(now)},
    })
    writes = count_job_writes(repo)
    for _ in range(100):
        payload = service.list_for_user(JobActor.from_user(USER))
        assert payload["ok"] is True
    time.sleep(0.3)
    assert writes["background_jobs"] == 0


def test_cleanup_persists_via_single_flight_background_thread(tmp_path: Path) -> None:
    service, repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "live": {"id": "live", "type": "download", "status": "running", "percent": 40, "title": "t",
                 "owner_id": "u1", "created_at": iso(now), "updated_at": iso(now)},
        "old": {"id": "old", "type": "download", "status": "succeeded", "percent": 100, "title": "t",
                "owner_id": "u1", "created_at": iso(now - 3 * 86400), "updated_at": iso(now - 2 * 86400),
                "completed_at": iso(now - 2 * 86400)},
    })
    writes = count_job_writes(repo)
    from job_domain_test_support import job_store_for
    # Keep the background cleanup from winning the assertion race: this proves
    # the caller does not synchronously persist, rather than assuming scheduling.
    with job_store_for(service).lock:
        payload = service.list_for_user(JobActor.from_user(USER))
        assert [job["id"] for job in payload["jobs"]] == ["live"]
        assert "old" in read_job_rows(service)
    assert wait_until(lambda: "old" not in read_job_rows(service))
    assert wait_until(lambda: not service.cleanup_scheduled)
    assert writes["background_jobs"] == 1  # 单飞: 恰好一次后台落库
    service.list_for_user(JobActor.from_user(USER))
    time.sleep(0.2)
    assert writes["background_jobs"] == 1  # 干净后的读取不再写


def test_historical_rows_and_unknown_fields_survive_domain_operations(tmp_path: Path) -> None:
    """G7 数据保持: 历史 ID/归属/时间戳/幂等键/结果/取消标记/未知扩展字段全保留。"""
    service, _repo = make_service(tmp_path)
    now = time.time()
    historic = {
        "hist-1": {"id": "hist-1", "type": "subscribe", "status": "succeeded", "percent": 100,
                   "title": "追番：历史", "owner_id": "user-gone", "owner_name": "gone",
                   "action_key": "legacy-key", "mikan_bangumi_id": 123, "dry_run": False,
                   "result": {"message": "ok", "queued": True}, "created_at": iso(now - 100),
                   "updated_at": iso(now - 90), "completed_at": iso(now - 90),
                   "future_field_v9": {"nested": [1, 2, 3]}},
        "hist-2": {"id": "hist-2", "type": "upload_finalize", "status": "canceled", "percent": 100,
                   "title": "上传处理：x", "owner_id": "u1", "cancel_requested": True, "cancelable": False,
                   "payload": {"torrent_hashes": ["a" * 40], "save_path": "/nas/x", "reannounce": False},
                   "created_at": iso(now - 200), "updated_at": iso(now - 150), "completed_at": iso(now - 150)},
    }
    seed(service, historic)
    # 各类操作之后, 幸存行的未知字段与历史标记逐字节保持。
    service.submit(simple_submission())  # 创建 + 清理
    job_id = service.submit(simple_submission(idempotency_key="k-run", job_id="run-x")).job["id"]
    claim = service.claim(job_id, "quark_fetch")
    service.progress(job_id, token=claim.token, percent=55, message="半程", extra={"custom_marker": "domain"})
    service.job_action({"job_id": job_id, "action": "cancel"}, JobActor.from_user(USER))
    service.list_for_user(JobActor.from_user(USER))
    assert wait_until(lambda: not service.cleanup_scheduled)
    snapshot = read_job_rows(service)
    assert snapshot["hist-2"]["cancel_requested"] is True
    assert snapshot["hist-2"]["payload"]["save_path"] == "/nas/x"
    if "hist-1" in snapshot:  # 24h 内的终态行会被保留
        assert snapshot["hist-1"]["future_field_v9"] == {"nested": [1, 2, 3]}
        assert snapshot["hist-1"]["action_key"] == "legacy-key"
        assert snapshot["hist-1"]["owner_id"] == "user-gone"
    run_row = snapshot["run-x"]
    assert run_row["custom_marker"] == "domain" and run_row["status"] == "canceling"
    service.finish_canceled(job_id, token=claim.token)
    run_row = service.get(job_id)
    assert run_row is not None
    assert run_row["custom_marker"] == "domain" and run_row["status"] == "canceled"


# ----------------------------------------------------------- recovery / G5


def test_recover_stale_requeues_cancels_and_enforces_retry_cap(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    old = iso(now - 31 * 60)
    fresh = iso(now - 60)
    seed(service, {
        "r1": {"id": "r1", "type": "download", "status": "running", "percent": 70, "title": "t",
               "owner_id": "u1", "created_at": old, "updated_at": old},
        "r2": {"id": "r2", "type": "download", "status": "canceling", "percent": 70, "title": "t",
               "owner_id": "u1", "created_at": old, "updated_at": old},
        "r3": {"id": "r3", "type": "download", "status": "running", "percent": 70, "title": "t",
               "owner_id": "u1", "recovery_count": 2, "created_at": old, "updated_at": old},
        "r4": {"id": "r4", "type": "download", "status": "running", "percent": 70, "title": "t",
               "owner_id": "u1", "created_at": fresh, "updated_at": fresh},
    })
    stats = service.recover_stale()
    assert stats == {"recovered": 1, "canceled": 1, "failed": 1}
    rows = read_job_rows(service)
    assert rows["r1"]["status"] == "queued" and 4 <= rows["r1"]["percent"] <= 10 and rows["r1"]["recovery_count"] == 1
    assert "completed_at" not in rows["r1"]
    assert rows["r2"]["status"] == "canceled" and rows["r2"]["percent"] == 100
    assert rows["r3"]["status"] == "failed" and rows["r3"]["recovery_count"] == 3
    assert rows["r4"]["status"] == "running"  # 30 分钟内活跃: 不动


def test_web_startup_never_requeues_running_jobs(tmp_path: Path) -> None:
    """G5: Web 进程启动不得重排 Worker 正在执行的任务。"""
    service, repo = make_service(tmp_path)
    writes = count_job_writes(repo)
    now = time.time()
    seed(service, {
        "run": {"id": "run", "type": "download", "status": "running", "percent": 50, "title": "t",
                "owner_id": "u1", "created_at": iso(now - 30), "updated_at": iso(now)},
    })
    writes["background_jobs"] = 0  # 排除种子写入本身
    assert service.recover_after_restart(requeue=False) == {"requeued": 0, "canceled": 0}
    assert service.get("run") is not None and service.get("run")["status"] == "running"
    assert writes["background_jobs"] == 0

    worker = service.recover_after_restart(requeue=True)
    assert worker == {"requeued": 1, "canceled": 0, "failed": 0}
    assert service.get("run")["status"] == "queued"


def test_recover_resets_queued_age_anchor_against_zombie_expiry(tmp_path: Path) -> None:
    """BE-OPS-04: 恢复重排必须重置 queued_at。

    僵尸过期按 "queued_at or created_at" 计龄(worker._job_age_seconds); 重排
    若沿用原 created_at, 创建超 2h 的长任务(夸克 2h/PikPak 4h)跨重启恢复后
    下一 tick 即被 expire_queued 误杀, 自动恢复承诺失效。
    """
    from ab_monitor.worker import _job_age_seconds

    service, _repo = make_service(tmp_path)
    now = time.time()
    old = iso(now - 5 * 60 * 60)
    seed(service, {
        "qk": {"id": "qk", "type": "quark_fetch", "status": "running", "percent": 40, "title": "t",
               "owner_id": "u1", "created_at": old, "updated_at": old},
    })

    stats = service.recover_stale()
    assert stats == {"recovered": 1, "canceled": 0, "failed": 0}
    row = read_job_rows(service)["qk"]
    assert row["status"] == "queued"
    # 锚点已重置: 按新 queued_at 计龄远小于原 created_at 的 5 小时
    # (queued_at/created_at 为 ISO 串, 复用僵尸判定函数本身校验)。
    assert _job_age_seconds(row, time.time()) < 60

    # recover_after_restart 同样重置。
    seed(service, {
        "rs": {"id": "rs", "type": "quark_fetch", "status": "running", "percent": 40, "title": "t",
               "owner_id": "u1", "created_at": old, "updated_at": old},
    })
    assert service.recover_after_restart(requeue=True) == {"requeued": 1, "canceled": 0, "failed": 0}
    row = read_job_rows(service)["rs"]
    assert row["status"] == "queued"
    assert _job_age_seconds(row, time.time()) < 60


# ---------------------------------------------------------------- sync ops


def test_reconcile_requeue_resets_queued_age_anchor(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    old = iso(time.time() - 2 * 60 * 60)
    seed(service, {
        "series-review-old": {
            "id": "series-review-old", "type": "series_review", "status": "failed",
            "percent": 100, "title": "确认系列归组", "owner_id": "system", "system_task": True,
            "cancelable": False, "series_pair": {"key": "old"},
            "created_at": old, "updated_at": old, "completed_at": old,
        },
    })
    before = time.time()
    applied = service.reconcile(
        "series_review",
        JobActor.system(),
        lambda _rows: [UpdateOp("series-review-old", {"status": "queued", "percent": 0},
                                expect_status_in=frozenset({"failed"}))],
    )
    assert applied == 1
    row = read_job_rows(service)["series-review-old"]
    assert row["status"] == "queued"
    assert (parse_iso_timestamp(str(row["queued_at"])) or 0) >= before - 2


def test_sync_applies_plan_atomically_with_cas_guards(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "series-review-abc": {"id": "series-review-abc", "type": "series_review", "status": "queued",
                              "percent": 0, "title": "确认系列归组", "owner_id": "system", "system_task": True,
                              "series_pair": {"key": "abc"}, "created_at": iso(now - 60), "updated_at": iso(now - 60)},
    })

    def plan(snapshot: Any) -> list[Any]:
        # 试图篡改快照: 服务随后对全新读取应用操作, 该篡改必须无效。
        for job in snapshot.values():
            job["title"] = "tampered"
        return [
            UpdateOp("series-review-abc", {"status": "succeeded", "percent": 100},
                     expect_status_in=frozenset({"queued", "running", "waiting_input"})),
            UpdateOp("series-review-abc", {"status": "failed"}, expect_status_in=frozenset({"queued"})),  # CAS 输: 跳过
            InsertOp({"id": "scrape-9", "type": "scrape_review", "status": "waiting_input", "percent": 100,
                      "title": "确认刮削结果：X", "owner_id": "system", "system_task": True, "cancelable": False,
                      "media_item_id": 9}),
            DeleteOp("ghost"),
        ]

    applied = service.reconcile("series_review", JobActor.system(), plan, cleanup_first=True)
    applied += service.reconcile("scrape_review", JobActor.system(), plan)
    assert applied == 2
    rows = read_job_rows(service)
    assert rows["series-review-abc"]["status"] == "succeeded"
    assert rows["series-review-abc"]["title"] == "确认系列归组"  # 快照篡改无效
    assert rows["scrape-9"]["created_at"] and rows["scrape-9"]["updated_at"]
    assert "ghost" not in rows


# ------------------------------------------------- legacy intake functions


def test_subscribe_intake_dedupes_and_records_follow(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    follows: list[tuple[Any, ...]] = []

    def record_follow(*args: Any, **kwargs: Any) -> None:
        follows.append((args, kwargs))

    payload = {"mikan_bangumi_id": 77, "display_title": "番剧X", "dry_run": False, "client_action_key": ""}
    started: list[str] = []
    first = submit_subscribe_job(service, payload, USER, record_follow=record_follow,
                                 start_executor=lambda job_id: started.append(job_id))
    assert first["ok"] is True and first["background"] is True and "existing" not in first
    assert len(follows) == 1 and follows[0][1]["source_job_id"] == first["job"]["id"]
    assert started == [first["job"]["id"]]

    second = submit_subscribe_job(service, dict(payload), USER, record_follow=record_follow, start_executor=None)
    assert second["existing"] is True and second["job"]["id"] == first["job"]["id"]
    assert len(follows) == 2  # 命中已有任务时同样补记 follow(旧语义)
    assert started == [first["job"]["id"]]

    dry = submit_subscribe_job(service, {"mikan_bangumi_id": 77, "display_title": "番剧X", "dry_run": True},
                               USER, record_follow=record_follow, start_executor=None)
    assert dry["existing"] is True
    assert len(follows) == 2  # dry_run 不记 follow

    stored = service.get(first["job"]["id"])
    assert stored is not None
    assert stored["type"] == "subscribe" and stored["mikan_bangumi_id"] == 77 and stored["percent"] == 4


def test_upload_finalize_intake_normalizes_and_dedupes(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    hashes = ["B" * 40, "a" * 40, "a" * 40, "not-a-hash"]
    normalized = sorted({"a" * 40, "b" * 40})
    first = submit_upload_finalize_job(service, hashes, USER, "标题", save_path="/nas/x", reannounce=True)
    assert first["ok"] is True and first["background"] is True
    stored = service.get(first["job"]["id"])
    assert stored is not None
    assert stored["payload"]["torrent_hashes"] == normalized  # 归一: 小写去重排序
    assert stored["action_key"] == "upload-finalize:" + ",".join(normalized)
    assert stored["cancelable"] is False and stored["percent"] == 68

    second = submit_upload_finalize_job(service, ["A" * 40, "b" * 40], USER, "again")
    assert second["existing"] is True and second["job"]["id"] == first["job"]["id"]

    empty = submit_upload_finalize_job(service, ["zzz"], USER, "none")
    assert empty == {"ok": True, "background": False}


def test_upload_finalize_dedupes_only_the_same_qb_generation(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    digest = "a" * 40
    old = {digest: {"added_on": 100, "save_path": "/nas/x/"}}
    new = {digest: {"added_on": 101, "save_path": "/nas/x"}}
    first = submit_upload_finalize_job(service, [digest], USER, "原任务", expected_tasks=old)
    second = submit_upload_finalize_job(service, [digest], USER, "同目录新任务", expected_tasks=new)
    replay = submit_upload_finalize_job(service, [digest], USER, "重试", expected_tasks=new)
    assert first["job"]["id"] != second["job"]["id"]
    assert replay["existing"] and replay["job"]["id"] == second["job"]["id"]
    assert service.get(first["job"]["id"])["payload"]["expected_tasks"] == {
        digest: {"added_on": 100, "save_path": "/nas/x"}
    }


def test_upload_finalize_does_not_attach_a_publication_to_another_active_receipt(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    hashes = ["a" * 40]
    first = submit_upload_finalize_job(service, hashes, USER, "上传", upload_session_id="publication-first")
    second = submit_upload_finalize_job(service, hashes, USER, "上传", upload_session_id="publication-second")
    replay = submit_upload_finalize_job(service, hashes, USER, "重试", upload_session_id="publication-second")
    assert first["job"]["id"] != second["job"]["id"]
    assert replay["existing"] and replay["job"]["id"] == second["job"]["id"]


def test_upload_finalize_receipt_retry_reuses_terminal_job_for_same_session(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    hashes = ["a" * 40]
    first = submit_upload_finalize_job(service, hashes, USER, "上传", upload_session_id="original")
    job_id = first["job"]["id"]
    claim = service.claim(job_id, "upload_finalize")
    assert claim is not None
    service.complete(job_id, token=claim.token, message="done")

    replay = submit_upload_finalize_job(service, hashes, USER, "重试", upload_session_id="original")
    assert replay["existing"] and replay["job"]["id"] == job_id
    assert replay["job"]["status"] == "succeeded"

    later = submit_upload_finalize_job(service, hashes, USER, "再次上传", upload_session_id="later")
    assert later["job"]["id"] != job_id


def test_ensure_upload_targets_available_via_bridge(tmp_path: Path) -> None:
    service, _repo = make_service(tmp_path)
    now = time.time()
    seed(service, {
        "up-1": {"id": "up-1", "type": "upload_finalize", "status": "running", "percent": 74, "title": "t",
                 "owner_id": "u2", "action_key": "upload-finalize:" + "c" * 40,
                 "payload": {"torrent_hashes": ["c" * 40], "save_path": "", "reannounce": False},
                 "created_at": iso(now - 60), "updated_at": iso(now)},
    })
    bridge = MonitorJobsBridgeMixin()
    bridge.background_jobs = service
    from ab_monitor.uploads.conflicts import UploadConflictService
    bridge.upload_conflicts = UploadConflictService(service.find)
    with pytest.raises(ValueError, match="请等待当前上传任务完成后再试"):
        bridge.ensure_upload_targets_available(["C" * 40])
    bridge.ensure_upload_targets_available(["d" * 40])  # 无冲突: 不抛
    bridge.ensure_upload_targets_available(["zzz"])  # 非法哈希: 忽略


# ------------------------------------------------------- multiprocess / G4


_MULTIPROC_CHILD = """
import json, pathlib, sys
from ab_monitor.jobs import BackgroundJobService, DedupePolicy, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.repositories.state import StateRepository

db, lock_path, key, count = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
repo = StateRepository(pathlib.Path(db))
try:
    repo.initialize()
except Exception:
    pass
service = BackgroundJobService(SqliteJobStore(repo, pathlib.Path(lock_path)))
dedupe = DedupePolicy(match=lambda job: str(job.get("action_key") or "") == key)
created = 0
for _ in range(count):
    result = service.submit(
        JobSubmission(job_type="quark_fetch", title="mp", actor=JobActor(user_id="u1"), idempotency_key=key),
        dedupe=dedupe,
    )
    if result.created:
        created += 1
print(json.dumps({"created": created}))
"""


def _run_children(tmp_path: Path, keys: list[str], per_child: int) -> list[int]:
    StateRepository(tmp_path / "state.db").initialize()
    db = str(tmp_path / "state.db")
    lock_path = str(tmp_path / "background-jobs.lock")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _MULTIPROC_CHILD, db, lock_path, key, str(per_child)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={"PYTHONPATH": str(BACKEND_DIR), "PATH": ""},
        )
        for key in keys
    ]
    created: list[int] = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
        created.append(int(json.loads(out.strip().splitlines()[-1])["created"]))
    return created


def test_multiprocess_same_key_yields_exactly_one_job(tmp_path: Path) -> None:
    created = _run_children(tmp_path, ["quark-fetch:u1:shared"] * 3, per_child=4)
    assert sum(created) == 1
    repo = StateRepository(tmp_path / "state.db")
    entry = repo.get_cache_entry("background_jobs", "items")
    value = entry.get("value") if entry else {}
    matching = [job for job in value.values() if job.get("action_key") == "quark-fetch:u1:shared"]
    assert len(matching) == 1


def test_multiprocess_distinct_keys_all_survive(tmp_path: Path) -> None:
    keys = [f"quark-fetch:u1:distinct-{index}" for index in range(4)]
    created = _run_children(tmp_path, keys, per_child=1)
    assert created == [1, 1, 1, 1]
    repo = StateRepository(tmp_path / "state.db")
    entry = repo.get_cache_entry("background_jobs", "items")
    value = entry.get("value") if entry else {}
    assert len(value) == 4


# ============================================== batch-3 acceptance gates =====

_CHAOS_CHILD = (
    "import json, pathlib, sys\n"
    "from ab_monitor.jobs import BackgroundJobService, DedupePolicy, JobActor, JobSubmission, SqliteJobStore\n"
    "from ab_monitor.repositories.state import StateRepository\n"
    "\n"
    "db, lock_path, owner, prefix, same_key = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]\n"
    "service = BackgroundJobService(SqliteJobStore(StateRepository(pathlib.Path(db)), pathlib.Path(lock_path)))\n"
    "created = 0\n"
    "for _ in range(30):\n"
    "    result = service.submit(\n"
    "        JobSubmission(job_type='quark_fetch', title='chaos', actor=JobActor(user_id=owner), idempotency_key=same_key),\n"
    "        dedupe=DedupePolicy(match=lambda job: str(job.get('action_key') or '') == same_key),\n"
    "    )\n"
    "    if result.created:\n"
    "        created += 1\n"
    "target_running = prefix + '-1'\n"
    "target_cancel = prefix + '-2'\n"
    "running = service.claim(target_running, 'download')\n"
    "assert running.ok\n"
    "assert service.claim(target_cancel, 'download').ok\n"
    "for index in range(100):\n"
    "    service.progress(target_running, token=running.token, percent=index % 100, message='tick %d' % index)\n"
    "service.job_action({'job_id': target_cancel, 'action': 'cancel'}, JobActor(user_id=owner))\n"
    "print(json.dumps({'created': created}))\n"
)


def test_g4_multiprocess_matrix_submits_progress_and_cancel_concurrently(tmp_path: Path) -> None:
    """G4 全矩阵: 两独立进程共用同一 SQLite——并发提交(同键+各自键)、并发
    进度更新与取消, 不丢任务、不互相覆盖、同键只产生一个任务。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    now = iso(time.time() - 60)
    repository.set_cache("background_jobs", "items", {
        "A-1": {"id": "A-1", "type": "download", "status": "queued", "percent": 10, "title": "t",
                "owner_id": "userA", "created_at": now, "updated_at": now},
        "A-2": {"id": "A-2", "type": "download", "status": "queued", "percent": 10, "title": "t",
                "owner_id": "userA", "created_at": now, "updated_at": now},
        "B-1": {"id": "B-1", "type": "download", "status": "queued", "percent": 10, "title": "t",
                "owner_id": "userB", "created_at": now, "updated_at": now},
        "B-2": {"id": "B-2", "type": "download", "status": "queued", "percent": 10, "title": "t",
                "owner_id": "userB", "created_at": now, "updated_at": now},
    })
    db = str(tmp_path / "state.db")
    lock_path = str(tmp_path / "background-jobs.lock")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _CHAOS_CHILD, db, lock_path, owner, prefix, "chaos:shared-key"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={"PYTHONPATH": str(BACKEND_DIR), "PATH": ""},
        )
        for owner, prefix in (("userA", "A"), ("userB", "B"))
    ]
    created_total = 0
    for proc in procs:
        out, err = proc.communicate(timeout=180)
        assert proc.returncode == 0, err
        created_total += int(json.loads(out.strip().splitlines()[-1])["created"])
    assert created_total == 1  # 两进程 60 次同键并发提交: 恰好创建一个

    repo2 = StateRepository(tmp_path / "state.db")
    final = BackgroundJobService(SqliteJobStore(repo2, tmp_path / "background-jobs.lock"))
    snapshot = read_job_rows(final)
    # 预置任务无一丢失; 各进程只影响自己的行, 无跨行覆盖。
    assert snapshot["A-1"]["status"] == "running" and snapshot["B-1"]["status"] == "running"
    # 取消运行中的任务进入 canceling(等待执行者停止), 与单进程语义一致。
    assert snapshot["A-2"]["status"] == "canceling" and snapshot["B-2"]["status"] == "canceling"
    assert snapshot["A-1"]["percent"] == 99 and snapshot["B-1"]["percent"] == 99
    shared = [job for job in snapshot.values() if job.get("action_key") == "chaos:shared-key"]
    assert len(shared) == 1
    assert len(snapshot) == 5  # 4 预置 + 1 共享, 无丢失无多余


def test_g4_concurrent_intra_process_submits_do_not_lose_distinct_jobs(tmp_path: Path) -> None:
    import concurrent.futures

    service, _repo = make_service(tmp_path)
    keys = [f"distinct:{index}" for index in range(24)]

    def submit(key: str) -> bool:
        return service.submit(
            JobSubmission(job_type="download", title="t", actor=JobActor(user_id="u1"), idempotency_key=key),
            dedupe=DedupePolicy(match=lambda job, k=key: str(job.get("action_key") or "") == k),
        ).created

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        created = list(pool.map(submit, keys))
    assert all(created)
    assert {job["action_key"] for job in read_job_rows(service).values()} == set(keys)


def test_g7_sanitized_legacy_fixture_survives_domain_operations(tmp_path: Path) -> None:
    """G7: 以脱敏旧数据夹具跑完整迁移操作序列, 历史任务字段与非任务数据保持。"""
    service, repo = make_service(tmp_path)
    now = time.time()
    fresh = iso(now - 60)
    expired = iso(now - 3 * 86400)
    seed_job_store(service, {
        "sub-legacy": {"id": "sub-legacy", "type": "subscribe", "status": "succeeded", "percent": 100,
                       "title": "追番：历史番剧", "owner_id": "user-9", "owner_name": "历史用户",
                       "action_key": "client-legacy", "mikan_bangumi_id": 4096, "dry_run": False,
                       "payload": {"mikan_bangumi_id": 4096, "requirements": "1080p"},
                       "result": {"message": "ok", "queued": True},
                       "created_at": fresh, "updated_at": fresh, "completed_at": fresh,
                       "unknown_extension_v2": {"deep": [1, {"x": 2}]}},
        "old-expired": {"id": "old-expired", "type": "upload_finalize", "status": "failed", "percent": 100,
                        "title": "上传处理：旧文件", "owner_id": "user-9", "cancel_requested": True,
                        "cancelable": False, "created_at": expired, "updated_at": expired, "completed_at": expired},
        "run-legacy": {"id": "run-legacy", "type": "quark_fetch", "status": "queued", "percent": 42,
                       "title": "网盘取回：旧任务", "owner_id": "user-9", "action_key": "quark-fetch:user-9:zz",
                       "payload": {"url": "https://pan.quark.cn/s/x", "owner_id": "user-9"},
                       "created_at": fresh, "updated_at": fresh},
    })
    # 非任务数据: 其它 namespace 的缓存条目必须原样不动。
    repo.set_cache("media_cover_prefetch_failure", "abc", {"failed_at": 123.0})
    repo.set_cache("series_franchise", "pair-1", {"same_series": True, "source": "user"})
    repo.set_meta("schema_version", "2")

    # 迁移后的完整操作序列: 提交(去重)/列表(读路径)/领取/进度/完成/取消/恢复。
    service.submit(simple_submission(), dedupe=DedupePolicy(match=lambda job: str(job.get("action_key") or "") == "quark-fetch:u1:abc"))
    service.list_for_user(JobActor(user_id="user-9"))
    assert wait_until(lambda: not service.cleanup_scheduled)
    claim = service.claim("run-legacy", "quark_fetch", initial={"percent": 50})
    assert claim.ok
    service.progress("run-legacy", token=claim.token, percent=80, message="推进")
    service.complete("run-legacy", token=claim.token, message="完成", result={"files": 3})
    service.submit(simple_submission(idempotency_key="k-cancel", job_id="cancel-me"))
    service.job_action({"job_id": "cancel-me", "action": "cancel"}, JobActor.from_user(USER))
    snapshot = read_job_rows(service)
    snapshot["cancel-me"]["updated_at"] = iso(time.time() - 31 * 60)
    seed_job_store(service, snapshot)
    stats = service.recover_stale()
    assert stats["recovered"] == 0  # 运行中的任务已完成, 无可恢复项

    final_jobs = read_job_rows(service)
    legacy = final_jobs["sub-legacy"]
    assert legacy["owner_id"] == "user-9" and legacy["owner_name"] == "历史用户"
    assert legacy["action_key"] == "client-legacy" and legacy["mikan_bangumi_id"] == 4096
    assert legacy["result"] == {"message": "ok", "queued": True}
    assert legacy["unknown_extension_v2"] == {"deep": [1, {"x": 2}]}
    assert legacy["created_at"] == fresh and legacy["completed_at"] == fresh
    done = final_jobs["run-legacy"]
    assert done["status"] == "succeeded" and done["payload"]["url"] == "https://pan.quark.cn/s/x"
    # 过期终态行按保留策略清理; 其余全部幸存。
    assert "old-expired" not in final_jobs
    # 非任务数据逐字节保持。
    assert repo.get_cache_entry("media_cover_prefetch_failure", "abc")["value"] == {"failed_at": 123.0}
    assert repo.get_cache_entry("series_franchise", "pair-1")["value"] == {"same_series": True, "source": "user"}
    assert repo.get_meta("schema_version") == "2"
