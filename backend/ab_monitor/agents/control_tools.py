"""Model-callable follow/download/background-job controls.

Kept out of the oversized builtin tool module; each tool delegates to an
explicit runtime capability and never touches legacy monitor internals.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..jobs import JobActor, resolve_job_capabilities
from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class FollowAnimeTool:
    """Follow/unfollow one local library card (notification preference only)."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="follow_anime",
        description="追番或取消追番片库条目（只改变关注/通知状态，不下载、不订阅字幕组）。bangumi_id 是片库条目 id（search_local_library/list_user_library 返回）；action=follow/unfollow。",
        parameters={
            "type": "object",
            "properties": {
                "bangumi_id": {"type": "integer", "description": "片库条目 id，不是 Bangumi subject id"},
                "action": {"type": "string", "enum": ["follow", "unfollow"], "description": "follow=追番，unfollow=取消追番"},
            },
            "required": ["bangumi_id", "action"],
        },
        required_permission="monitor.view",
        risk="low",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bangumi_id 必须是整数"}
        action = str(arguments.get("action") or "").strip().lower()
        if bangumi_id <= 0 or action not in {"follow", "unfollow"}:
            return {"ok": False, "error": "需要有效的 bangumi_id 和 action(follow/unfollow)"}
        subscriptions = getattr(context.runtime, "subscriptions", None)
        handler = getattr(subscriptions, "user_follow_payload", None)
        if not callable(handler):
            return {"ok": False, "error": "追番服务不可用"}
        try:
            result = handler(
                {"bangumi_id": bangumi_id, "follow": action == "follow"},
                {"id": str(context.user_id or "")},
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)[:240]}
        if not isinstance(result, dict) or not result.get("ok"):
            return {"ok": False, "error": "追番操作未完成"}
        raw_item = result.get("item")
        item: dict[str, Any] = raw_item if isinstance(raw_item, dict) else {}
        raw_follow = result.get("user_follow")
        follow_count = raw_follow.get("count") if isinstance(raw_follow, dict) else None
        return {
            "ok": True,
            "bangumi_id": bangumi_id,
            "followed": bool(result.get("followed")),
            "title": self.clean_text(item.get("title"), 120),
            "follow_count": follow_count,
            "message": "已追番" if result.get("followed") else "已取消追番",
        }


@dataclass(slots=True)
class ControlJobTool:
    """Cancel or delete a background job; ownership is enforced server-side."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="control_job",
        description="取消或删除一个后台任务。job_id 来自 list_recent_jobs；cancel 只对 queued/running 有效，delete 只对已结束任务有效。本人任务可操作，管理员可操作系统任务；不可取消的落盘/校验阶段会如实拒绝。",
        parameters={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "后台任务 id（来自 list_recent_jobs）"},
                "action": {"type": "string", "enum": ["cancel", "delete"], "description": "cancel=取消，delete=删除已结束任务记录"},
            },
            "required": ["job_id", "action"],
        },
        required_permission="monitor.view",
        risk="high",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        job_id = self.clean_text(arguments.get("job_id"), 120)
        action = str(arguments.get("action") or "").strip().lower()
        if not job_id or action not in {"cancel", "delete"}:
            return {"ok": False, "error": "需要有效的 job_id 和 action(cancel/delete)"}
        actor = JobActor(user_id=str(context.user_id or ""), is_admin=bool(context.is_admin))
        try:
            result = resolve_job_capabilities(context.runtime).web.control.job_action(
                {"job_id": job_id, "action": action},
                actor,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)[:240]}
        if not isinstance(result, dict) or not result.get("ok"):
            return {
                "ok": False,
                "error": self.clean_text((result or {}).get("error") or "任务操作未完成", 240),
                "job": (result or {}).get("job"),
            }
        raw_job = result.get("job")
        job: dict[str, Any] = raw_job if isinstance(raw_job, dict) else {}
        status = str(job.get("status") or "")
        canceled = bool(result.get("canceled")) or status == "canceled"
        cancel_requested = bool(result.get("cancel_requested")) or status == "canceling"
        if action == "delete":
            message = "任务记录已删除。"
        elif canceled:
            message = "任务已取消。"
        elif cancel_requested:
            message = "已请求取消，任务正在停止。"
        else:
            message = "已提交取消请求。"
        return {
            "ok": True,
            "action": action,
            "job_id": job_id,
            "deleted": bool(result.get("deleted")),
            "canceled": canceled,
            "cancel_requested": cancel_requested,
            "status": job.get("status"),
            "message": message,
        }


@dataclass(slots=True)
class ControlDownloadTool:
    """Pause/resume selected qB tasks; the model chooses the hashes."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="control_download",
        description="暂停或继续 qB 下载任务（可逆）。先用 list_active_downloads 或 get_download_status 拿到 hash，再用 hashes 精确指定，或按任务名包含匹配。暂停只影响匹配任务，不删除文件；继续会恢复 pausedDL/stopped 状态。",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["pause", "resume"], "description": "pause=暂停，resume=继续"},
                "hashes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "qB 任务 hash 列表（来自 list_active_downloads/get_download_status）",
                },
                "name": {"type": "string", "description": "按任务名包含匹配（hashes 为空时使用）"},
            },
            "required": ["action"],
        },
        required_permission="download.retry",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in {"pause", "resume"}:
            return {"ok": False, "error": "action 必须是 pause 或 resume"}
        qb = getattr(context.runtime.downloads, "qb", None)
        if qb is None:
            return {"ok": False, "error": "qB 功能不可用"}
        raw_hashes = arguments.get("hashes")
        wanted = {
            str(item).strip().lower()
            for item in raw_hashes
            if isinstance(item, str) and str(item).strip()
        } if isinstance(raw_hashes, list) else set()
        name_filter = self.clean_text(arguments.get("name"), 120).lower()
        if not wanted and not name_filter:
            return {"ok": False, "error": "请提供 hashes 或 name 指定要控制的下载任务"}
        try:
            torrents = [row for row in (qb.torrents() or []) if isinstance(row, dict)]
        except Exception as exc:
            return {"ok": False, "error": f"读取下载队列失败: {type(exc).__name__}"}
        matched = [
            row for row in torrents
            if (str(row.get("hash") or "").lower() in wanted if wanted else name_filter in str(row.get("name") or "").lower())
        ]
        if not matched:
            return {"ok": False, "error": "没有找到匹配的下载任务"}
        if not wanted and len(matched) > 1:
            return {
                "ok": False,
                "error": "名称匹配多个下载任务，请用 hashes 精确指定要暂停/继续的任务",
                "candidates": [
                    {
                        "hash": str(row.get("hash") or ""),
                        "name": self.clean_text(row.get("name"), 120),
                        "state": self.clean_text(row.get("state"), 40),
                    }
                    for row in matched[:8]
                ],
            }
        results: list[dict[str, Any]] = []
        changed = 0
        for row in matched[:20]:
            task_hash = str(row.get("hash") or "").strip()
            state = str(row.get("state") or "")
            if not task_hash:
                continue
            paused = state.lower().startswith(("paused", "stopped"))
            if action == "pause" and paused:
                results.append({"hash": task_hash, "name": self.clean_text(row.get("name"), 100), "skipped": "已暂停"})
                continue
            if action == "resume" and not paused:
                results.append({"hash": task_hash, "name": self.clean_text(row.get("name"), 100), "skipped": "未暂停"})
                continue
            try:
                if action == "pause":
                    qb.pause(task_hash)
                else:
                    qb.resume(task_hash)
            except Exception as exc:
                results.append({"hash": task_hash, "name": self.clean_text(row.get("name"), 100), "error": type(exc).__name__})
                continue
            changed += 1
            results.append({"hash": task_hash, "name": self.clean_text(row.get("name"), 100), "ok": True})
        if changed == 0:
            return {"ok": False, "error": "没有可暂停/继续的任务", "tasks": results}
        verb = "暂停" if action == "pause" else "继续"
        return {
            "ok": True,
            "action": action,
            "changed": changed,
            "tasks": results,
            "message": f"已{verb} {changed} 个下载任务",
        }
