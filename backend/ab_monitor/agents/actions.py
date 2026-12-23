from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..capabilities.agent import AgentActionRuntime, ExternalFollowRepository
from ..rules.resources import require_resource_episode

QueueExternalDownload = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
QuarkFileOperation = Callable[[dict[str, Any]], dict[str, Any]]
DownloadDeleteOperation = Callable[[dict[str, Any]], dict[str, Any]]
CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class AgentActionContext:
    """Server-owned capabilities available while confirming one proposal."""

    runtime: AgentActionRuntime
    repository: ExternalFollowRepository
    proposal: dict[str, Any]
    user: dict[str, Any]
    queue_external_download: QueueExternalDownload
    quark_file_operation: QuarkFileOperation | None = None
    download_delete: DownloadDeleteOperation | None = None


class AgentActionHandler(Protocol):
    action_types: tuple[str, ...]

    def confirm(self, context: AgentActionContext) -> dict[str, Any]: ...


class AgentActionRegistry:
    """Default-deny dispatch for server-validated Agent proposal actions."""

    def __init__(self, handlers: list[AgentActionHandler] | tuple[AgentActionHandler, ...] = ()) -> None:
        self._handlers: dict[str, AgentActionHandler] = {}
        for handler in handlers:
            self.register(handler)

    def register(self, handler: AgentActionHandler) -> None:
        if not handler.action_types:
            raise ValueError("agent action handler must declare at least one type")
        for action_type in handler.action_types:
            normalized = str(action_type).strip()
            if not normalized:
                raise ValueError("agent action type must not be empty")
            if normalized in self._handlers:
                raise ValueError(f"duplicate agent action handler: {normalized}")
            self._handlers[normalized] = handler

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        action_type = str(context.proposal.get("type") or "")
        handler = self._handlers.get(action_type)
        if handler is None:
            raise ValueError("Agent 提案类型不受支持")
        return handler.confirm(context)

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(self._handlers)


@dataclass(slots=True)
class MikanAutoSubscribeAction:
    action_types: tuple[str, ...] = ("mikan_auto_subscribe",)

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        proposal = context.proposal
        payload = {
            "mikan_bangumi_id": int(proposal.get("mikan_id") or 0),
            "subgroup_id": None,
            "auto_select": True,
            "queue_if_waiting": True,
            "dry_run": False,
            "display_title": proposal.get("title"),
            "requirements": context.runtime.subscriptions.requirements(),
            "filters": context.runtime.subscriptions.filters(),
            "client_action_key": f"agent-proposal:{proposal.get('id') or ''}",
        }
        # 任务创建走任务域服务(原子去重); 追番关注记录与执行仍属旧核心领域。
        from ..jobs import resolve_job_capabilities, submit_subscribe_job

        queued = submit_subscribe_job(
            resolve_job_capabilities(context.runtime).legacy.submission,
            payload,
            context.user,
            record_follow=context.runtime.subscriptions.record_follow,
            start_executor=None,
        )
        return queued if isinstance(queued, dict) else {}


@dataclass(slots=True)
class ExternalFollowAction:
    clean_text: CleanText
    action_types: tuple[str, ...] = ("external_qb_download", "agent_source_discovery")

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        proposal = context.proposal
        owner_id = str(context.user.get("id") or "")
        follow, _created = context.repository.ensure_agent_external_follow(
            owner_id,
            str(proposal.get("id") or ""),
            self.clean_text(proposal.get("title"), 240),
            self.clean_text(proposal.get("original_title"), 240),
            int(proposal.get("bangumi_subject_id") or 0) or None,
        )
        proposal["follow_id"] = follow["id"]
        return context.queue_external_download(proposal, context.user)


@dataclass(slots=True)
class QuarkFileOperationAction:
    """Confirm-gated cloud file management (delete/move/mkdir)."""

    action_types: tuple[str, ...] = ("quark_file_operation",)

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        if context.quark_file_operation is None:
            raise ValueError("网盘文件操作服务不可用")
        result = context.quark_file_operation(context.proposal)
        return {**result, "immediate": True}


@dataclass(slots=True)
class DownloadDeleteAction:
    """Confirm-gated qB task removal (optionally with downloaded files)."""

    action_types: tuple[str, ...] = ("download_delete",)

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        if context.download_delete is None:
            raise ValueError("下载删除服务不可用")
        result = context.download_delete(context.proposal)
        return {**result, "immediate": True}


@dataclass(slots=True)
class RetryDownloadAction:
    """Confirm-gated repair of one broken download via the manual-retry path.

    提案在校验期绑定服务端快照里已核验的 retry_source, 与详情页「刷新下载」
    按钮同源; 确认执行时 retry_download_from_source 会再次校验来源仍属于该
    番剧的 RSS 或补源历史, 模型伪造的来源在这里被拒绝。永不删除媒体文件。
    """

    clean_text: CleanText
    action_types: tuple[str, ...] = ("agent_retry_download",)

    def confirm(self, context: AgentActionContext) -> dict[str, Any]:
        proposal = context.proposal
        try:
            bangumi_id = int(proposal.get("bangumi_id") or 0)
            episode = require_resource_episode(proposal.get("episode"))
        except (TypeError, ValueError) as exc:
            raise ValueError("修复提案缺少有效的作品或集数") from exc
        if not bangumi_id or not episode:
            raise ValueError("修复提案缺少作品或集数")
        result = context.runtime.downloads.retry(
            bangumi_id,
            episode,
            source_url=str(proposal.get("retry_source_url") or "") or None,
            source_hash=str(proposal.get("retry_source_hash") or "") or None,
            dry_run=False,
        )
        if not isinstance(result, dict) or not result.get("ok"):
            message = str((result or {}).get("message") or (result or {}).get("error") or "下载修复未成功")
            raise ValueError(message)
        return {
            "ok": True,
            "message": str(result.get("message") or "已重新提交下载任务"),
            "retry": {
                key: result.get(key)
                for key in ("bangumi_id", "episode", "hash", "title", "source_type", "reused_existing")
            },
        }


def build_builtin_action_registry(*, clean_text: CleanText) -> AgentActionRegistry:
    return AgentActionRegistry(
        [
            MikanAutoSubscribeAction(),
            ExternalFollowAction(clean_text),
            RetryDownloadAction(clean_text),
            QuarkFileOperationAction(),
            DownloadDeleteAction(),
        ]
    )
