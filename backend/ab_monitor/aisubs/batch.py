"""Serial AI-subtitle batch orchestration over the existing per-episode pipeline."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from ..jobs import DedupePolicy, JobActor, JobSubmission
from ..jobs.contracts import TERMINAL_STATUSES
from ..jobs.execution import ExecutionCanceled, ExecutionLost
from .config import configured
from .service import AiSubtitleService, SubmissionRejected

LOG = logging.getLogger("uvicorn.error.aisubs.batch")
BATCH_JOB_TYPE = "ai_subtitle_batch"


def _item(service: AiSubtitleService, bangumi_id: int) -> dict[str, Any]:
    sources = service._runtime.playback_sources
    item = sources.status_item_by_id(bangumi_id)
    if not item:
        sources.status_snapshot(refresh_now=True)
        item = sources.status_item_by_id(bangumi_id)
    if not item:
        raise SubmissionRejected("状态缓存中找不到该番剧，请先刷新监控页面", code="missing")
    return dict(item)


def _episode_plan(service: AiSubtitleService, item: Mapping[str, Any], body: Mapping[str, Any]) -> list[dict[str, Any]]:
    file_index = max(0, int(body.get("file") or 0))
    plan: list[dict[str, Any]] = []
    for row in item.get("episode_statuses") or []:
        if not isinstance(row, dict):
            continue
        if not (row.get("playable") or row.get("completed_files") or row.get("status") == "complete"):
            continue
        try:
            episode = float(row.get("episode") or 0)
        except (TypeError, ValueError):
            continue
        if episode <= 0:
            continue
        candidates = service._runtime.playback_sources.video_candidates_for_item(dict(item), episode, "tv")
        if not candidates:
            continue
        selected = file_index if file_index < len(candidates) else 0
        label = f"第{row.get('display_episode') or episode:g}集" if isinstance(row.get("display_episode") or episode, (int, float)) else f"第{episode:g}集"
        plan.append({"episode": episode, "episode_kind": "tv", "file": selected, "label": label})
    return plan


def submit_batch(service: AiSubtitleService, actor: JobActor, body: Mapping[str, Any], *,
                 agent_callback: Mapping[str, Any] | None = None) -> dict[str, Any]:
    config = service._config()
    if not configured(config):
        raise SubmissionRejected("AI 字幕功能未启用或语音识别未配置，请联系管理员在设置中完成配置", code="not_configured")
    bangumi_id = int(body.get("bangumi_id") or 0)
    if bangumi_id <= 0:
        raise SubmissionRejected("缺少番剧参数", code="invalid")
    if body.get("episode") is not None and float(body.get("episode") or 0) > 0:
        return service.submit_payload(actor, body, agent_callback=agent_callback)
    item = _item(service, bangumi_id)
    plan = _episode_plan(service, item, body)
    if not plan:
        raise SubmissionRejected("该作品没有本地可播放的正片文件，无法批量生成字幕", code="no_episodes")
    title = str(item.get("title") or item.get("original_title") or f"作品 {bangumi_id}")
    state = {
        "media": {"title": title},
        "total_episodes": len(plan),
        "completed_episodes": 0,
        "succeeded_episodes": 0,
        "failed_episodes": 0,
        "current_episode": None,
        "child_job_id": None,
        "child_percent": None,
        "episodes": [{**entry, "status": "pending"} for entry in plan],
    }
    submission = JobSubmission(
        job_type=BATCH_JOB_TYPE,
        title=f"AI 字幕 · {title} 全集（{len(plan)} 集）",
        actor=actor,
        message=f"已提交，共 {len(plan)} 集，按顺序生成字幕…",
        payload={
            "bangumi_id": bangumi_id,
            "episodes": plan,
            "track_index": body.get("track_index"),
            "mode": str(body.get("mode") or "auto"),
            **({"agent_followup": dict(agent_callback)} if agent_callback else {}),
        },
        idempotency_key=f"ai-subs-batch:{actor.user_id}:{bangumi_id}",
        percent=3,
        extra={"aisubs_batch": state},
    )
    result = service._jobs().submission.submit(
        submission,
        dedupe=DedupePolicy(match=lambda job: str(job.get("owner_id") or "") == actor.user_id
                            and int((job.get("payload") or {}).get("bangumi_id") or 0) == bangumi_id),
    )
    if not result.created and agent_callback and not (result.job.get("payload") or {}).get("agent_followup"):
        raise SubmissionRejected("该作品已有字幕批量任务在运行，请等待完成后再试", code="active_exists",
                                 job=service._project(result.job, actor))
    return {"ok": True, "created": result.created, "reused": not result.created,
            "job": service._project(result.job, actor), "total_episodes": len(plan)}


def _publish(service: AiSubtitleService, execution: Any, job_id: str, token: str,
             state: dict[str, Any], *, percent: int, message: str) -> None:
    execution.progress(job_id, token=token, percent=percent, message=message,
                       extra={"aisubs_batch": state})


def run_batch(service: AiSubtitleService, job_id: str) -> None:
    execution = service._jobs().execution
    claim = execution.claim(job_id, BATCH_JOB_TYPE)
    if not claim.ok:
        LOG.info("aisubs batch claim skipped id=%s reason=%s", job_id, claim.reason)
        return
    assert claim.job is not None and claim.token
    job = claim.job
    token = claim.token
    context = execution.execution_context(job_id, token)
    payload = job.get("payload") or {}
    plan = payload.get("episodes") or []
    state = dict(job.get("aisubs_batch") or {})
    state["episodes"] = state.get("episodes") or [{**entry, "status": "pending"} for entry in plan]
    total = max(1, len(plan))
    actor = JobActor(user_id=str(job.get("owner_id") or ""), display_name=str(job.get("owner_name") or ""))
    succeeded = 0
    failed = 0
    child_ids: list[str] = []
    try:
        for index, entry in enumerate(plan):
            context.checkpoint()
            episode = float(entry["episode"])
            label = str(entry.get("label") or f"第{episode:g}集")
            state["current_episode"] = label
            state["child_job_id"] = None
            state["child_percent"] = None
            state["episodes"][index]["status"] = "running"
            _publish(service, execution, job_id, token, state, percent=min(94, 4 + int(index / total * 90)),
                     message=f"正在准备 {label}（{index + 1}/{len(plan)}）…")
            child_id = ""
            try:
                submitted = service.submit_payload(actor, {
                    "bangumi_id": payload.get("bangumi_id"),
                    "episode": episode,
                    "episode_kind": entry.get("episode_kind") or "tv",
                    "file": entry.get("file") or 0,
                    "track_index": payload.get("track_index"),
                    "mode": payload.get("mode") or "auto",
                }, enforce_user_limit=False)
                child_id = str((submitted.get("job") or {}).get("id") or "")
            except SubmissionRejected as error:
                if error.code == "active_exists" and isinstance(error.job, dict):
                    child_id = str(error.job.get("id") or "")
                else:
                    failed += 1
                    state["episodes"][index]["status"] = "failed"
                    state["episodes"][index]["error"] = str(error)
                    state["failed_episodes"] = failed
                    state["completed_episodes"] = index + 1
                    _publish(service, execution, job_id, token, state, percent=min(94, 4 + int((index + 1) / total * 90)),
                             message=f"{label} 提交失败：{error}")
                    continue
            if not child_id:
                failed += 1
                state["episodes"][index]["status"] = "failed"
                state["episodes"][index]["error"] = "任务创建失败"
                state["failed_episodes"] = failed
                state["completed_episodes"] = index + 1
                continue
            child_ids.append(child_id)
            state["child_job_id"] = child_id
            while True:
                context.checkpoint()
                child = service._jobs().queries.get(child_id)
                if not isinstance(child, dict):
                    raise RuntimeError("字幕子任务丢失")
                status = str(child.get("status") or "")
                if status in TERMINAL_STATUSES:
                    break
                child_percent = max(0, min(100, int(child.get("percent") or 0)))
                state["child_percent"] = child_percent
                fraction = (index + child_percent / 100) / total
                _publish(service, execution, job_id, token, state, percent=min(95, 4 + int(fraction * 91)),
                         message=f"正在生成 {label}（{index + 1}/{len(plan)}）· {child_percent}%")
                service._sleep(2)
            child_status = str(child.get("status") or "")
            state["child_job_id"] = None
            state["child_percent"] = None
            state["completed_episodes"] = index + 1
            if child_status == "succeeded":
                succeeded += 1
                state["episodes"][index]["status"] = "succeeded"
            elif child_status == "canceled":
                state["episodes"][index]["status"] = "skipped"
                _publish(service, execution, job_id, token, state, percent=min(96, 4 + int((index + 1) / total * 92)),
                         message=f"已取消；完成 {succeeded} 集，失败 {failed} 集。")
                execution.finish_canceled(job_id, f"已取消；完成 {succeeded} 集，失败 {failed} 集。", token=token)
                return
            else:
                failed += 1
                state["episodes"][index]["status"] = "failed"
                state["episodes"][index]["error"] = str(child.get("error") or "字幕生成失败")
            state["succeeded_episodes"] = succeeded
            state["failed_episodes"] = failed
            _publish(service, execution, job_id, token, state, percent=min(96, 4 + int((index + 1) / total * 92)),
                     message=f"已完成 {index + 1}/{len(plan)} 集，成功 {succeeded}，失败 {failed}")
        result = {"message": f"批量字幕完成：成功 {succeeded}/{len(plan)} 集，失败 {failed} 集。",
                  "total_episodes": len(plan), "succeeded_episodes": succeeded,
                  "failed_episodes": failed, "child_job_ids": child_ids, "episodes": state["episodes"]}
        if failed:
            execution.fail(job_id, token=token, error=f"{failed} 集字幕生成失败",
                           message=f"批量字幕完成：成功 {succeeded}/{len(plan)} 集，失败 {failed} 集。",
                           extra={"aisubs_batch": state})
        else:
            execution.complete(job_id, token=token, message=f"已完成全部 {succeeded}/{len(plan)} 集字幕。",
                               result=result, extra={"aisubs_batch": state})
    except ExecutionCanceled:
        _publish(service, execution, job_id, token, state, percent=min(96, 4 + int(state.get("completed_episodes", 0) / total * 92)),
                 message=f"已取消；完成 {succeeded} 集，失败 {failed} 集。")
        execution.finish_canceled(job_id, f"已取消；完成 {succeeded} 集，失败 {failed} 集。", token=token)
    except ExecutionLost:
        return
    except Exception as error:
        LOG.exception("aisubs batch crashed id=%s", job_id)
        execution.fail(job_id, token=token, error=f"批量字幕任务异常：{type(error).__name__}",
                       message="批量字幕任务异常，请稍后重试。", extra={"aisubs_batch": state})
