"""Confirm-gated qB torrent deletion proposals.

The Agent tool never deletes on its own: it resolves exactly one torrent,
stores a server-validated proposal and returns a confirmation card.  The card
confirmation re-checks the torrent still exists and still has the same name
before qB is asked to remove it. File deletion also verifies the approved
content path, file list and whether another task may use it.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any

from ..rules.torrent_deletion import has_unstable_paths, other_tasks_may_use_path, qb_media_path, torrent_file_manifest
from .contracts import AgentToolContext

LOG = logging.getLogger("ab_monitor.agent_download_approval")

CleanText = Callable[[Any, int], str]
_HASH_RE = re.compile(r"^[0-9a-f]{16,64}$")


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def public_download_delete(
    proposal: dict[str, Any],
    *,
    clean_text: CleanText,
) -> dict[str, Any]:
    return {
        "title": clean_text(proposal.get("title"), 240),
        "operation": "delete_download",
        "source": clean_text(proposal.get("source"), 400),
        "destination": "",
        "recursive": False,
        "reason": clean_text(proposal.get("reason"), 300),
        "approval_reason": clean_text(proposal.get("approval_reason"), 300),
        "action": {
            "id": clean_text(proposal.get("id"), 160),
            "type": "download_delete",
            "label": clean_text(proposal.get("label"), 120) or "确认删除",
            "source_label": clean_text(proposal.get("source_label"), 180),
            "state": proposal.get("state") if proposal.get("state") in {"ready", "queued", "completed", "failed"} else "ready",
        },
    }


def _torrent_rows(qb: Any) -> list[dict[str, Any]]:
    rows = qb.torrents() or []
    return [row for row in rows if isinstance(row, dict)]


def _live_file_manifest(qb: Any, torrent_hash: str, target: dict[str, Any]) -> tuple[str, int]:
    try:
        files = qb.torrent_files(torrent_hash)
    except Exception as exc:
        raise ValueError("无法读取 qB 任务文件清单，请稍后重试或选择仅移除任务") from exc
    return torrent_file_manifest(target, files)


class DownloadDeleteApprovalFlow:
    def __init__(
        self,
        service: Any,
        *,
        clean_text: CleanText,
        commit: Callable[[Callable[[], Any]], Any],
    ) -> None:
        self.service = service
        self.clean_text = clean_text
        self.commit = commit

    def mode(self) -> str:
        """manual = 每次人工确认; ai = 审批 AI 可放行, 拒绝/异常转人工."""

        try:
            ai = _as_dict(self.service.runtime.configuration.private_payload().get("ai"))
            value = str(ai.get("agent_download_delete_approval_mode") or "manual").strip().lower()
        except Exception:
            return "manual"
        return value if value in {"manual", "ai"} else "manual"

    def review(
        self,
        target: Mapping[str, Any],
        proposal: Mapping[str, Any],
        context: AgentToolContext,
    ) -> dict[str, Any]:
        """Approval AI for qB deletion; fail-closed to manual confirmation."""

        client = self.service.runtime.research.model()
        if not client.available():
            return {"verdict": "deny", "reason": "审批 AI 不可用，请手动确认"}
        prompt = [
            {
                "role": "system",
                "content": (
                    "你是 AniPlayer 的下载任务删除审批器。判断本次 qB 删除是否可以安全执行。"
                    "只输出 JSON: {\"verdict\":\"allow|deny\",\"reason\":\"简短中文理由\"}。"
                    "默认拒绝；只有用户明确点名要删除该任务时才 allow。"
                    "拒绝：用户只要求暂停/取消排队却要删除文件、任务名只是模糊包含匹配、"
                    "同时匹配多个任务、删除正在下载/做种且用户未明确接受、或请求与删除无关。"
                    "delete_files=true 只在用户明确说连同文件一起删除时放行。不要执行任何操作。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "user_request": self.clean_text(context.query, 600),
                        "torrent": {
                            "hash": self.clean_text(target.get("hash"), 80),
                            "name": self.clean_text(target.get("name"), 200),
                            "state": self.clean_text(target.get("state"), 40),
                            "size": target.get("size"),
                            "progress": target.get("progress"),
                        },
                        "delete_files": proposal.get("delete_files") is True,
                        "reason": self.clean_text(proposal.get("reason"), 300),
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            value = client.chat_json(prompt, max_tokens=300, enable_thinking=False)
            verdict = str(value.get("verdict") or "").strip().lower()
            reason = self.clean_text(value.get("reason"), 240) or "未说明理由"
            if verdict not in {"allow", "deny"}:
                return {"verdict": "deny", "reason": "审批器输出不合法，请手动确认"}
            return {"verdict": verdict, "reason": reason}
        except Exception as exc:
            LOG.info("download delete approval reviewer failed type=%s", type(exc).__name__)
            return {"verdict": "deny", "reason": f"审批器异常({type(exc).__name__})，请手动确认"}

    def request(self, context: AgentToolContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if not (
            context.is_admin
            or context.permissions is None
            or "download.replace" in context.permissions
        ):
            return {"ok": False, "error": "权限不足：删除下载任务需要 download.replace 权限"}
        qb = getattr(getattr(context.runtime, "downloads", None), "qb", None)
        if qb is None:
            return {"ok": False, "error": "qB 下载服务不可用"}
        try:
            torrents = _torrent_rows(qb)
        except Exception as exc:
            return {"ok": False, "error": f"qB 任务查询失败: {type(exc).__name__}"}
        torrent_hash = str(arguments.get("hash") or "").strip().lower()
        name_filter = str(arguments.get("name") or "").strip().lower()
        if not torrent_hash and not name_filter:
            return {"ok": False, "error": "需要 hash 或 name 定位要删除的任务"}
        matches: list[dict[str, Any]] = []
        for torrent in torrents:
            current_hash = str(torrent.get("hash") or "").lower()
            if torrent_hash:
                if current_hash == torrent_hash:
                    matches = [torrent]
                    break
            elif name_filter and name_filter in str(torrent.get("name") or "").lower():
                matches.append(torrent)
        if not matches:
            return {"ok": False, "error": "没有找到匹配的 qB 任务；先用 list_active_downloads 核对"}
        if len(matches) > 1:
            return {
                "ok": False,
                "error": "多个 qB 任务匹配，请改用 hash 精确指定",
                "candidates": [
                    {
                        "hash": str(row.get("hash") or ""),
                        "name": self.clean_text(row.get("name"), 200),
                        "size": row.get("size"),
                        "state": self.clean_text(row.get("state"), 40),
                    }
                    for row in matches[:8]
                ],
            }
        target = matches[0]
        target_hash = str(target.get("hash") or "").strip().lower()
        if not _HASH_RE.fullmatch(target_hash):
            return {"ok": False, "error": "qB 返回的任务 hash 无效，已拒绝生成删除提案"}
        title = self.clean_text(target.get("name"), 200) or target_hash[:12]
        raw_delete_files = arguments.get("delete_files", False)
        if not isinstance(raw_delete_files, bool):
            return {"ok": False, "error": "delete_files 必须是 true 或 false，不能使用字符串/数字"}
        delete_files = raw_delete_files
        if not context.run_id:
            return {"ok": False, "error": "缺少运行上下文，无法生成确认卡片"}
        proposal = {
            "type": "download_delete",
            "operation": "delete_download",
            "hash": target_hash,
            "torrent_name": title,
            "target_save_path": str(target.get("save_path") or target.get("savePath") or ""),
            "target_content_path": str(target.get("content_path") or target.get("contentPath") or ""),
            "target_added_on": target.get("added_on") or target.get("addedOn") or 0,
            "target_size": target.get("size") or target.get("total_size") or 0,
            "delete_files": delete_files,
            "owner_id": str(context.user_id or ""),
            "run_id": context.run_id,
            "title": f"删除下载任务「{title}」" + ("及已下载文件" if delete_files else "（保留文件）"),
            "source": f"qB 任务 {target_hash[:12]}… · {title}",
            "reason": self.clean_text(arguments.get("reason"), 300),
            "label": "确认删除任务与文件" if delete_files else "确认移除任务",
            "source_label": (
                "qB 下载任务 · 确认后会删除任务目录内的已下载文件，无法恢复"
                if delete_files
                else "qB 下载任务 · 只移除任务记录，已下载文件保留"
            ),
            "state": "ready",
            "created_at": time.time(),
        }
        if delete_files:
            try:
                if has_unstable_paths(target):
                    raise ValueError("任务文件路径正在调整，请稍后重新发起")
                manifest, count = _live_file_manifest(qb, target_hash, target)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            proposal["target_file_manifest"] = manifest
            proposal["source_label"] = f"qB 下载任务 · 清单共 {count} 项，确认后删除其中已下载的文件"
        approval_reason = ""
        if self.mode() == "ai":
            review = self.review(target, proposal, context)
            if review["verdict"] == "allow":
                proposal["approval_mode"] = "ai"
                try:
                    result = self.execute(proposal)
                except Exception as exc:
                    LOG.warning("download delete execution failed type=%s", type(exc).__name__)
                    return {"ok": False, "error": f"删除执行失败: {type(exc).__name__}", "approval": review}
                return {**result, "approved": "ai", "approval": review}
            approval_reason = f"审批 AI 未放行：{review['reason']}"
        else:
            approval_reason = "按设置需要你手动确认"
        proposal["approval_mode"] = "manual"
        proposal["approval_reason"] = approval_reason
        proposal_id = secrets.token_urlsafe(24)
        proposal["id"] = proposal_id
        self.commit(lambda: self.service.runtime.cache.set("agent_proposal", proposal_id, proposal))
        public = public_download_delete(proposal, clean_text=self.clean_text)
        if context.approvals is not None and len(context.approvals) < 8:
            context.approvals.append(public)
        return {
            "ok": True,
            "pending_approval": True,
            "approval_id": proposal_id,
            "approval": public,
            "message": (
                f"已准备删除任务「{title}」，等待你在确认卡片批准。"
                + ("删除文件不可恢复。" if delete_files else "已下载文件会保留。")
            ),
        }

    def execute(self, proposal: dict[str, Any]) -> dict[str, Any]:
        """Execute a confirmed proposal after re-validating the target."""
        target_hash = str(proposal.get("hash") or "").strip().lower()
        if not _HASH_RE.fullmatch(target_hash):
            raise ValueError("删除提案缺少有效的任务 hash")
        qb = getattr(getattr(self.service.runtime, "downloads", None), "qb", None)
        if qb is None:
            raise ValueError("qB 下载服务不可用")
        try:
            torrents = _torrent_rows(qb)
        except Exception as exc:
            raise ValueError(f"qB 任务查询失败: {type(exc).__name__}") from exc
        target = next(
            (row for row in torrents if str(row.get("hash") or "").lower() == target_hash),
            None,
        )
        if target is None:
            raise ValueError("任务已不存在，可能已被删除")
        expected_name = str(proposal.get("torrent_name") or "")
        current_name = str(target.get("name") or "")
        if expected_name and current_name and current_name != expected_name:
            raise ValueError("任务名称已变化，请重新核对后再确认")
        expected_save_path = str(proposal.get("target_save_path") or "")
        current_save_path = str(target.get("save_path") or target.get("savePath") or "")
        if expected_save_path and current_save_path and current_save_path != expected_save_path:
            raise ValueError("任务保存位置已变化，请重新核对后再确认")
        try:
            expected_added_on = int(proposal.get("target_added_on") or 0)
            current_added_on = int(target.get("added_on") or target.get("addedOn") or 0)
        except (TypeError, ValueError):
            expected_added_on = current_added_on = 0
        if expected_added_on and current_added_on and current_added_on != expected_added_on:
            raise ValueError("任务实例已变化（重新加入），请重新核对后再确认")
        try:
            expected_size = int(proposal.get("target_size") or 0)
            current_size = int(target.get("size") or target.get("total_size") or 0)
        except (TypeError, ValueError):
            expected_size = current_size = 0
        if expected_size and current_size and current_size != expected_size:
            raise ValueError("任务大小已变化，请重新核对后再确认")
        delete_files = proposal.get("delete_files") is True
        if delete_files and not (
            expected_save_path and current_save_path
            and expected_added_on and current_added_on
            and expected_size and current_size
        ):
            # 连文件删除不可逆: 保存位置/实例/大小任一无法复核都使旧提案失效,
            # 即使 hash 与名称仍然相同。
            raise ValueError("无法复核任务保存位置/实例，旧删除提案已失效，请重新发起")
        if delete_files:
            expected_content = qb_media_path(proposal.get("target_content_path"))
            save_path = qb_media_path(current_save_path)
            content = qb_media_path(target.get("content_path") or target.get("contentPath"))
            if expected_content is None or content is None or save_path is None or save_path not in content.parents:
                raise ValueError("无法复核任务文件路径，请重新发起")
            if content != expected_content or has_unstable_paths(target):
                raise ValueError("任务文件路径已变化或正在调整，请重新核对后再确认")
            expected_manifest = proposal.get("target_file_manifest")
            if not isinstance(expected_manifest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_manifest):
                raise ValueError("旧提案缺少可验证的文件清单，请重新发起")
            manifest, _ = _live_file_manifest(qb, target_hash, target)
            if manifest != expected_manifest:
                raise ValueError("任务文件清单已变化，请重新核对后再确认")
            try:
                torrents = _torrent_rows(qb)
            except Exception as exc:
                raise ValueError("无法在删除前重新核对 qB 任务，请稍后重试") from exc
            current = next((row for row in torrents if str(row.get("hash") or "").lower() == target_hash), None)
            binding_fields = ("name", "save_path", "savePath", "content_path", "contentPath",
                              "added_on", "addedOn", "size", "total_size")
            if (current is None or has_unstable_paths(current)
                    or any(current.get(field) != target.get(field) for field in binding_fields)):
                raise ValueError("任务实例、保存位置或文件路径在核对清单期间已变化，请重新发起")
            if other_tasks_may_use_path(content, current, torrents):
                raise ValueError("任务文件可能仍被其他任务使用，请选择仅移除任务")
        qb.delete(target_hash, delete_files)
        record = getattr(self.service.repository, "record_audit", None)
        if callable(record):
            try:
                record(
                    f"agent-download-delete:{int(time.time())}",
                    str(proposal.get("owner_id") or ""),
                    "download.delete",
                    target_hash,
                    {
                        "hash": target_hash,
                        "name": current_name,
                        "save_path": current_save_path,
                        "added_on": current_added_on,
                        "size": current_size,
                        "delete_files": delete_files,
                        "approved_by": str(proposal.get("approval_mode") or "manual"),
                        "scope": "task_and_files" if delete_files else "task_only",
                    },
                )
            except Exception:
                LOG.warning("download delete audit failed hash=%s", target_hash[:8], exc_info=True)
        return {
            "ok": True,
            "immediate": True,
            "message": (
                f"已删除任务「{current_name}」及已下载文件。"
                if delete_files
                else f"已移除任务「{current_name}」，已下载文件保留。"
            ),
        }
