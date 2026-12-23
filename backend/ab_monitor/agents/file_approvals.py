"""Approval flow for AI-driven Quark cloud file mutations.

Manual mode always creates a confirmation proposal.  AI mode asks a separate,
fail-closed reviewer; only an explicit allow executes immediately, while
deny/unavailable falls back to the same manual proposal.  Path validation and
permission checks happen before either branch.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any

from ..services.quark import QuarkCliError
from ..services.quark_webdav_conditions import exact_netdisk_path
from .contracts import AgentToolContext

LOG = logging.getLogger("ab_monitor.agent_file_approval")

CleanText = Callable[[Any, int], str]
RedactText = Callable[[Any, int], str]


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _display_path(value: object) -> str:
    return value if exact_netdisk_path(value) else ""


def public_approval(
    proposal: dict[str, Any],
    *,
    clean_text: CleanText,
    redact_text: RedactText,
    public_proposal: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    action = _as_dict(proposal.get("action"))
    if action.get("id"):
        public_action = {
            "id": clean_text(action.get("id"), 160),
            "type": clean_text(action.get("type"), 40),
            "label": redact_text(action.get("label"), 120),
            "source_label": redact_text(action.get("source_label"), 180),
            "state": action.get("state")
            if action.get("state") in {"ready", "queued", "completed", "failed"}
            else "ready",
        }
    elif proposal.get("id"):
        public_action = public_proposal(proposal)
    else:
        public_action = None
    operation = clean_text(proposal.get("operation"), 20)
    quark_operation = operation in {"delete", "move", "mkdir"}
    return {
        "title": clean_text(proposal.get("title"), 240),
        "operation": operation,
        "source": _display_path(proposal.get("source")) if quark_operation else clean_text(proposal.get("source"), 400),
        "destination": (_display_path(proposal.get("destination")) if quark_operation
                        else clean_text(proposal.get("destination"), 400)),
        "recursive": bool(proposal.get("recursive")),
        "reason": redact_text(proposal.get("reason"), 300),
        "approval_reason": redact_text(proposal.get("approval_reason"), 300),
        "action": public_action,
    }


def _operation_paths(operation: str, values: Mapping[str, Any]) -> tuple[str, str]:
    source = destination = ""
    if operation in {"delete", "move"}:
        raw_source = values.get("source")
        if not exact_netdisk_path(raw_source):
            raise ValueError("源路径无效，请使用网盘浏览结果中的完整路径")
        source = raw_source
    if operation in {"move", "mkdir"}:
        raw_destination = values.get("destination")
        if not exact_netdisk_path(raw_destination):
            raise ValueError("目标路径无效，请使用完整的绝对网盘路径")
        destination = raw_destination
    return source, destination


class QuarkFileApprovalFlow:
    def __init__(
        self,
        service: Any,
        *,
        clean_text: CleanText,
        redact_text: RedactText,
        commit: Callable[[Callable[[], Any]], Any],
        public_proposal: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        self.service = service
        self.clean_text = clean_text
        self.redact_text = redact_text
        self.commit = commit
        self.public_proposal = public_proposal

    def mode(self) -> str:
        """manual = 每次人工确认; ai = 审批 AI 可放行, 拒绝/异常转人工."""

        try:
            ai = _as_dict(self.service.runtime.configuration.private_payload().get("ai"))
            value = str(ai.get("agent_file_approval_mode") or "manual").strip().lower()
        except Exception:
            return "manual"
        return value if value in {"manual", "ai"} else "manual"

    def public(self, proposal: dict[str, Any]) -> dict[str, Any]:
        return public_approval(
            proposal,
            clean_text=self.clean_text,
            redact_text=self.redact_text,
            public_proposal=self.public_proposal,
        )

    def review(self, operation: str, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        """Approval AI for cloud file mutations; fail-closed to manual approval."""

        client = self.service.runtime.research.model()
        if not client.available():
            return {"verdict": "deny", "reason": "审批 AI 不可用，请手动确认"}
        active: list[dict[str, Any]] = []
        try:
            active = self.service.quark.active_netdisk_fetches(
                owner_id=str(context.user_id or ""),
                is_admin=bool(context.is_admin),
            )[:5]
        except Exception:
            active = []
        prompt = [
            {
                "role": "system",
                "content": (
                    "你是 AniPlayer 的网盘文件操作审批器。根据用户请求与当前上下文，判断本次"
                    "夸克网盘文件操作是否可以安全执行。只输出 JSON: "
                    '{"verdict":"allow|deny","reason":"简短中文理由"}。'
                    "默认拒绝；只有用户明确点名了文件/目录和操作时才 allow。"
                    "拒绝：删除根目录、批量/通配删除、删除未点名的目录、路径含 ..、"
                    "操作与请求无关、会影响正在取回的任务目录、移动/覆盖到未明确指定的目标、"
                    "或上下文不足以确认目标。移动/新建目录只在目标明确且不与现有内容冲突时放行。"
                    "不要执行任何操作。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "user_request": str(context.query or "")[:600],
                        "operation": operation,
                        "source": _display_path(arguments.get("source")),
                        "destination": _display_path(arguments.get("destination")),
                        "overwrite": arguments.get("overwrite") is True,
                        "active_netdisk_fetches": [
                            {
                                "title": self.clean_text(row.get("title"), 120),
                                "folder": self.clean_text(row.get("folder"), 300),
                                "status": self.clean_text(row.get("status"), 20),
                            }
                            for row in active
                        ],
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
            LOG.info("quark file approval reviewer failed type=%s", type(exc).__name__)
            return {"verdict": "deny", "reason": f"审批器异常({type(exc).__name__})，请手动确认"}

    def execute(self, proposal: dict[str, Any]) -> dict[str, Any]:
        """Execute a server-validated cloud file proposal (manual or AI approved)."""

        operation = str(proposal.get("operation") or "").strip().lower()
        if proposal.get("path_format") != "exact":
            raise ValueError("旧提案缺少原始网盘路径，请重新发起")
        source, destination = _operation_paths(operation, proposal)
        quark = self.service.quark
        mount = proposal.get("mount_binding")
        if not isinstance(mount, str) or not mount:
            raise ValueError("旧提案缺少夸克 WebDAV 挂载记录，请重新发起")
        source_etag = proposal.get("source_etag")
        if operation in {"delete", "move"} and (not isinstance(source_etag, str) or not source_etag):
            raise ValueError("旧提案缺少网盘源文件版本，请重新发起")
        try:
            if operation == "delete":
                result = quark.delete_netdisk_path(source, expected_mount=mount, expected_source_etag=source_etag)
            elif operation == "move":
                overwrite = proposal.get("overwrite", False)
                if not isinstance(overwrite, bool):
                    raise ValueError("overwrite 必须是布尔值，请重新发起")
                if overwrite and "destination_etag" not in proposal:
                    raise ValueError("旧提案缺少网盘目标文件版本，请重新发起")
                result = quark.move_netdisk_path(
                    source, destination, overwrite=overwrite, expected_mount=mount,
                    expected_source_etag=source_etag, expected_destination_etag=proposal.get("destination_etag"),
                )
            elif operation == "mkdir":
                result = quark.create_netdisk_folder(destination, expected_mount=mount)
            else:
                raise ValueError("不支持的网盘文件操作")
        except QuarkCliError as exc:
            raise ValueError(self.redact_text(str(exc), 240)) from exc
        record = getattr(self.service.repository, "record_audit", None)
        if callable(record):
            try:
                record(
                    f"agent-quark-file:{int(time.time())}",
                    str(proposal.get("owner_id") or ""),
                    f"quark.file.{operation}",
                    source or destination,
                    {
                        "operation": operation,
                        "source": source,
                        "destination": destination,
                        "approved_by": str(proposal.get("approval_mode") or "manual"),
                    },
                )
            except Exception:
                LOG.warning("quark file operation audit failed operation=%s", operation, exc_info=True)
        return {
            **result,
            "operation": operation,
            "message": str(result.get("message") or "网盘文件操作已完成"),
        }

    def request(self, context: AgentToolContext, operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if not (
            context.is_admin
            or context.permissions is None
            or "quark.manage" in context.permissions
        ):
            return {"ok": False, "error": "权限不足：网盘文件操作需要 quark.manage 权限"}
        quark = self.service.quark
        cfg = quark.settings()
        if not cfg.enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        if not quark._webdav_ready():
            return {"ok": False, "error": "夸克网盘文件管理需要先配置 OpenList WebDAV"}
        operation = str(operation or "").strip().lower()
        if operation not in {"delete", "move", "mkdir"}:
            return {"ok": False, "error": "operation 只能是 delete/move/mkdir"}
        try:
            source, destination = _operation_paths(operation, arguments)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not context.run_id:
            return {"ok": False, "error": "缺少运行上下文，无法生成确认卡片"}
        overwrite = arguments.get("overwrite", False) if operation == "move" else False
        if not isinstance(overwrite, bool):
            return {"ok": False, "error": "overwrite 必须是 true 或 false"}
        source_etag = destination_etag = None
        try:
            mount = quark.file_operation_mount()
            if operation in {"delete", "move"}:
                source_etag = quark.file_operation_resource(source, expected_mount=mount)
                if source_etag is None:
                    raise ValueError("网盘源文件已不存在，请刷新目录")
            if overwrite:
                destination_etag = quark.file_operation_resource(destination, expected_mount=mount)
        except (ValueError, QuarkCliError) as exc:
            return {"ok": False, "error": self.redact_text(str(exc), 240)}
        replaces_target = overwrite and destination_etag is not None
        title = (
            f"删除 {source}"
            if operation == "delete"
            else f"移动 {source} → {destination}"
            if operation == "move"
            else f"新建目录 {destination}"
        )
        proposal = {
            "type": "quark_file_operation",
            "operation": operation,
            "source": source,
            "destination": destination,
            "overwrite": overwrite,
            "mount_binding": mount,
            "path_format": "exact",
            "source_etag": source_etag,
            "destination_etag": destination_etag,
            "recursive": operation == "delete",
            "owner_id": str(context.user_id or ""),
            "run_id": context.run_id,
            "title": self.clean_text(title, 240),
            "reason": self.clean_text(arguments.get("reason"), 300),
            "label": "确认移动并覆盖目标" if replaces_target else {
                "delete": "确认删除", "move": "确认移动", "mkdir": "确认新建",
            }[operation],
            "source_label": ("夸克网盘文件操作 · 移动会替换目标及其内容" if replaces_target
                             else "夸克网盘文件操作 · 删除文件夹会递归删除其内容"),
            "state": "ready",
            "created_at": time.time(),
        }
        approval_reason = ""
        if self.mode() == "ai":
            review = self.review(operation, proposal, context)
            if review["verdict"] == "allow":
                proposal["approval_mode"] = "ai"
                result = self.execute(proposal)
                return {**result, "approved": "ai", "approval": review}
            approval_reason = f"审批 AI 未放行：{review['reason']}"
        else:
            approval_reason = "按设置需要你手动确认"
        proposal_id = secrets.token_urlsafe(24)
        proposal["id"] = proposal_id
        proposal["approval_mode"] = "manual"
        proposal["approval_reason"] = approval_reason
        self.commit(lambda: self.service.runtime.cache.set("agent_proposal", proposal_id, proposal))
        public = self.public(proposal)
        if context.approvals is not None and len(context.approvals) < 8:
            context.approvals.append(public)
        return {
            "ok": True,
            "pending_approval": True,
            "approval_id": proposal_id,
            "approval": public,
            "message": "已准备网盘文件操作，等待用户确认后执行。",
        }
