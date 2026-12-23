"""任务载荷语言中立与成对写入(B1 全栈 i18n 样板断言)。

五断言:
1. GET /api/v1/jobs 与 SSE 共用 list_for_user 投影,title/message 键+参数成对透出;
2. 载荷不随请求语言变化(locale 切换无需重连 SSE);
3. 创建→取消、创建→成功两条路径的 message/message_key 成对一致(成功路径动态文本清键);
4. 旧任务行(无键)兜底:投影键为 null,文本原样透出;
5. 同一任务对不同 locale 查看者经 t() 各得所语。
另含 params 白名单过滤 + 脱敏(路径/凭据不得经参数重新暴露)。
"""

from __future__ import annotations

from typing import Any

from ab_monitor.i18n import LOCALE, t, with_locale
from ab_monitor.jobs import BackgroundJobService, JobActor
from ab_monitor.jobs.legacy_bridge import submit_subscribe_job
from job_domain_test_support import build_job_service

USER: dict[str, Any] = {"id": "user-1", "username": "测试用户", "role": "admin"}


def _subscribe_job(service: BackgroundJobService) -> dict[str, Any]:
    payload = {"mikan_bangumi_id": 77, "display_title": "番剧X", "dry_run": True, "client_action_key": ""}
    result = submit_subscribe_job(service, payload, USER, record_follow=lambda *a, **k: None, start_executor=None)
    assert result["ok"] is True and result.get("existing") is not True
    return result["job"]


def test_projection_pairs_keys_and_params() -> None:
    """断言 1:创建即成对——zh 规范文本 + 展示键 + 参数同时落库并透出。"""
    service = build_job_service()
    job = _subscribe_job(service)
    assert job["title_key"] == "jobs.subscribe.title"
    assert job["title_params"] == {"title": "番剧X"}
    assert job["title"] == "追番：番剧X"  # 规范文本逐字不变(去重/追番写入依赖)
    assert job["message_key"] == "jobs.subscribe.queued"
    assert job["message"] == "已加入后台任务队列，可以继续使用页面。"
    listed = service.list_for_user(JobActor.from_user(USER))["jobs"]
    assert listed and listed[0]["message_key"] == "jobs.subscribe.queued"


def test_payload_is_locale_neutral() -> None:
    """断言 2:list_for_user(GET 与 SSE 的共同投影)不随请求语言变化。"""
    service = build_job_service()
    _subscribe_job(service)
    actor = JobActor.from_user(USER)
    with with_locale("zh-Hans"):
        baseline = service.list_for_user(actor)["jobs"]
    with with_locale("en"):
        english = service.list_for_user(actor)["jobs"]
    with with_locale("ja"):
        japanese = service.list_for_user(actor)["jobs"]
    assert english == baseline == japanese


def test_cancel_and_success_paths_keep_pairs_consistent() -> None:
    """断言 3:创建→取消 与 创建→成功 两条路径的成对一致。"""
    service = build_job_service()

    # 路径 A:排队中直接取消 → jobs.canceled 键值成对。
    canceled_job = _subscribe_job(service)
    outcome = service.job_action({"job_id": canceled_job["id"], "action": "cancel"}, JobActor.from_user(USER))
    assert outcome["ok"] is True
    row = service.get(canceled_job["id"]) or {}
    assert row["message"] == "任务已取消。"
    assert row["message_key"] == "jobs.canceled"
    assert row["message_params"] == {}
    projection = service.public_projection(row)
    assert projection["message_key"] == "jobs.canceled"
    assert projection["message_params"] is None  # 空参数在投影中折叠为 null

    # 路径 B:领取(claim 携带键) → 成功(动态文本) → 残留键必须被清理。
    success_job = _subscribe_job(service)
    claim = service.claim(success_job["id"], "subscribe", initial={"percent": 12, "message": "正在整理番剧、字幕组和排除词参数...", "message_key": "jobs.subscribe.claim", "message_params": {}})
    assert claim.ok is True
    running = service.get(success_job["id"]) or {}
    assert running["message_key"] == "jobs.subscribe.claim"
    done = service.complete(success_job["id"], token=claim.token, message="追番任务完成", result={"message": "追番任务完成"})
    assert done.ok is True
    row = service.get(success_job["id"]) or {}
    assert row["message"] == "追番任务完成"
    assert row.get("message_key") is None  # 动态文本:键清理,前端按文本兜底
    assert row.get("message_params") is None


def test_old_rows_fall_back_to_text() -> None:
    """断言 4:升级前的旧行(无键)投影键为 null,文本原样透出。"""
    service = build_job_service()
    from ab_monitor.jobs.contracts import now_iso
    recent = now_iso()
    legacy = {
        "id": "legacy-1", "type": "subscribe", "status": "succeeded", "percent": 100,
        "title": "追番：旧番", "message": "已完成的旧任务",
        "owner_id": "user-1", "owner_name": "测试用户",
        "created_at": recent, "updated_at": recent,
    }
    from job_domain_test_support import seed_job_store
    seed_job_store(service, {"legacy-1": legacy})
    listed = service.list_for_user(JobActor.from_user(USER))["jobs"]
    row = next(item for item in listed if item["id"] == "legacy-1")
    assert row["message_key"] is None and row["title_key"] is None
    assert row["message"] == "已完成的旧任务"


def test_same_payload_renders_per_viewer_locale() -> None:
    """断言 5:同一任务的键+参数经 t() 按查看者语言渲染(前端同规则)。"""
    service = build_job_service()
    job = _subscribe_job(service)
    params = job["title_params"]
    assert t(job["title_key"], "zh-Hans", **params) == "追番：番剧X"
    assert t(job["title_key"], "zh-Hant", **params) == "追番：番剧X"
    assert t(job["title_key"], "ja", **params) == "フォロー：番剧X"
    assert t(job["title_key"], "en", **params) == "Follow: 番剧X"
    # 请求上下文内渲染(中间件已设 LOCALE)。
    LOCALE.set("en")
    assert t(job["message_key"]) == "Queued as a background job — you can keep using this page."


def test_params_whitelist_and_redaction() -> None:
    """params 白名单过滤 + 脱敏:未知参数丢弃;字符串参数沿用同款脱敏,
    已脱敏错误不得经参数重新暴露本地路径/凭据。"""
    service = build_job_service()
    job = _subscribe_job(service)
    claim = service.claim(job["id"], "subscribe", initial={"percent": 50, "message": "处理中"})
    assert claim.ok is True
    outcome = service.fail(
        job["id"],
        token=claim.token,
        error="RuntimeError: /opt/ab-bangumi-monitor/state.db locked",
        message="追番提交失败：读取 /opt/secret/token 失败",
        message_key="jobs.subscribe.fail",
        message_params={"summary": "读取 /opt/secret/token 失败", "evil_param": "dropped", "count": 3},
    )
    assert outcome.ok is True
    projection = service.public_projection(service.get(job["id"]) or {})
    # 白名单:jobs.subscribe.fail 仅允许 {summary};count/evil_param 丢弃。
    assert set(projection["message_params"] or {}) == {"summary"}
    # 脱敏:绝对路径替换(非管理员视图)。
    summary = (projection["message_params"] or {}).get("summary", "")
    assert "/opt/secret" not in str(summary)
    assert "[本地路径]" in str(summary)
    # 规范文本与错误文本同走既有脱敏管线。
    assert "/opt" not in str(projection["message"])
    assert "/opt" not in str(projection["error"])


def test_recovery_messages_carry_keys() -> None:
    """生命周期恢复路径成对(recover_after_restart 三态 + 僵尸过期)。"""
    service = build_job_service()
    job = _subscribe_job(service)
    from ab_monitor.jobs.contracts import now_iso
    recent = now_iso()
    from job_domain_test_support import seed_job_store
    rows = {job["id"]: {**job, "status": "running", "cancel_requested": True, "exec_token": "dead", "updated_at": recent}}
    seed_job_store(service, rows)
    service.recover_after_restart(requeue=True)
    row = service.get(job["id"]) or {}
    assert row["status"] == "canceled"
    assert row["message_key"] == "jobs.recovery.restart_canceled"
    assert row["message_params"] == {}

    zombie_id = "zombie-1"
    seed_job_store(service, {
        zombie_id: {
            "id": zombie_id, "type": "subscribe", "status": "queued", "percent": 4,
            "title": "追番：僵尸", "owner_id": "user-1", "owner_name": "测试用户",
            "created_at": recent, "updated_at": recent,
        },
        job["id"]: row,
    })
    expired = service.expire_queued(
        [zombie_id],
        error="任务在队列中长时间未能执行，已过期",
        error_key="jobs.zombie.error",
        message="该任务排队超过时限仍未开始，已自动结束；请重新提交。",
        message_key="jobs.zombie.message",
    )
    assert expired == 1
    zombie = service.get(zombie_id) or {}
    assert zombie["message_key"] == "jobs.zombie.message"
    assert zombie["error_key"] == "jobs.zombie.error"


def test_orphan_key_without_text_is_dropped() -> None:
    """孤键(有键无文本)在写入边界被丢弃,杜绝文本被清而键残留。"""
    service = build_job_service()
    job = _subscribe_job(service)
    claim = service.claim(job["id"], "subscribe", initial={"percent": 30, "message": "x"})
    assert claim.ok is True
    # 试图只改键不改文本 → 归一化丢弃孤键。
    outcome = service.progress(job["id"], token=claim.token, extra={"message_key": "jobs.canceled"})
    assert outcome.ok is True
    row = service.get(job["id"]) or {}
    assert row.get("message_key") is None
    assert row["message"] == "x"
