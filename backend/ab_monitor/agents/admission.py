"""Admission, attachment ownership and job submission for Xiaoxun conversations."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any

from ..jobs import JobActor, JobSubmission
from .job_card_reuse import backfill_job_card_dedupe
from .steering import ACTIVE_STEER_STATUSES
from .token_meter import require_balance

AGENT_IMAGE_MAX = 4
AGENT_IMAGE_MAX_CHARS = 1_600_000


def validate_images(images: list[Any]) -> None:
    if not images:
        return
    if len(images) > AGENT_IMAGE_MAX:
        raise ValueError(f"一次最多附带 {AGENT_IMAGE_MAX} 张图片")
    for data_url in images:
        if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
            raise ValueError("图片格式无效，请重新选择图片")
        if len(data_url) > AGENT_IMAGE_MAX_CHARS:
            raise ValueError("单张图片过大，请缩小分辨率后重试")


def store_images(cache: Any, owner_id: str, images: list[Any]) -> list[str]:
    validate_images(images)
    ids: list[str] = []
    try:
        for data_url in images:
            image_id = secrets.token_hex(12)
            ids.append(image_id)
            cache.set("agent_image", image_id, {"data": data_url, "owner_id": owner_id})
    except Exception:
        for image_id in ids:
            cache.delete("agent_image", image_id)
        raise
    return ids


def enqueue_request(
    service: Any,
    clean: Callable[[Any, int], str],
    owner: dict[str, Any],
    query: str,
    *,
    thread_id: str = "",
    action_key: str = "",
    local_search: bool = True,
    images: list[Any] | None = None,
    hidden: bool = False,
    job_title: str = "",
    job_message: str = "",
    job_extra: Mapping[str, Any] | None = None,
    followup: bool = False,
    followup_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    owner_id = str(owner.get("id") or "")
    if not owner_id:
        raise ValueError("用户身份无效")
    query = clean(query, 4_000)
    if not query:
        raise ValueError("请输入想找的番剧或观看偏好")
    if followup and not thread_id:
        raise ValueError("后台回调缺少目标会话")
    if hidden and thread_id:
        raise ValueError("后台系统任务不能复用用户对话")
    action_key = clean(action_key, 240) or secrets.token_urlsafe(18)
    # Idempotent replays must win over the active-run guard.
    existing_by_action = service.repository.get_agent_run_by_action(owner_id, action_key)
    if existing_by_action:
        return {
            "ok": True,
            "existing": True,
            "thread_id": existing_by_action["thread_id"],
            "run": service._reconcile_run(existing_by_action),
        }
    require_balance(service.repository, owner_id)
    if images and service.vision_capability().get("capable") is False:
        raise ValueError("当前配置的模型不支持图片输入，请去掉图片后重试")
    validate_images(images or [])
    if thread_id or hidden:
        active = service.repository.active_agent_run(owner_id, hidden=hidden, thread_id=thread_id)
        if active and service._reconcile_run(active).get("status") in ACTIVE_STEER_STATUSES:
            if hidden:
                raise ValueError("自动补全已有小寻检索任务正在执行，稍后会自动重试")
            raise ValueError("当前对话仍有 AI 任务正在执行，请插话或新建对话")
    if not thread_id:
        thread = service.create_thread(owner_id, query[:60], hidden=hidden)
        thread_id = str(thread["id"])
    elif not service.repository.get_agent_thread(thread_id, owner_id):
        raise ValueError("Agent 对话不存在")
    run, created = service.repository.create_agent_run(thread_id, owner_id, query, action_key, enforce_idle=True)
    if not created:
        return {"ok": True, "existing": True, "thread_id": run["thread_id"], "run": run}
    image_ids: list[str] = []
    try:
        image_ids = service.store_agent_images(owner_id, images or [])
        message_payload: dict[str, Any] = {"images": image_ids}
        if followup:
            message_payload.update({"followup": True, "hidden": True})
        elif hidden:
            message_payload["hidden"] = True
        service.repository.append_agent_message(
            thread_id,
            owner_id,
            "user",
            query,
            [],
            message_payload if message_payload.get("images") or message_payload.get("hidden") else None,
        )

        job_id = secrets.token_urlsafe(12)
        extra = dict(job_extra or {})
        job_payload: dict[str, Any] = {"run_id": run["id"], "local_search": bool(local_search), "images": image_ids}
        if followup:
            job_payload["followup"] = True
            job_payload["followup_context"] = dict(followup_context or {})
        title = clean(job_title, 160) or ("后台取回完成核对" if followup else f"小寻：{query[:80]}")
        message = clean(job_message, 400) or (
            "正在核对取回文件与入库状态。" if followup else "已加入后台任务，正在理解请求并选择工具…"
        )
        dedupe = (
            backfill_job_card_dedupe(
                owner_id=owner_id,
                extra=extra,
                title=title,
                message=message,
                payload=job_payload,
                action_key=f"agent:{action_key}",
            )
            if hidden
            else None
        )
        result = service.jobs.submission.submit(
            JobSubmission(
                job_type="agent_search",
                title=title,
                actor=JobActor(user_id=owner_id, display_name=str(owner.get("username") or "")),
                message=message,
                payload=job_payload,
                idempotency_key=f"agent:{action_key}",
                job_id=job_id,
                percent=4,
                extra=extra,
            ),
            dedupe=dedupe,
        )
        job = result.job
        if not result.created:
            if not getattr(result, "reused", False):
                raise ValueError("自动补全已有小寻检索任务正在执行，稍后会自动重试")
            job_id = str(job.get("id") or job_id)
    except Exception as exc:
        service.repository.update_agent_run(
            str(run["id"]),
            status="failed",
            error=str(exc) if isinstance(exc, ValueError) else "提交后台任务失败",
            completed_at=time.time(),
        )
        for image_id in image_ids:
            service.runtime.cache.delete("agent_image", image_id)
        raise
    run = service.repository.update_agent_run(str(run["id"]), job_id=job_id) or run
    return {
        "ok": True,
        "background": True,
        "thread_id": thread_id,
        "run": run,
        "job": service.jobs.queries.public_projection(job),
    }
