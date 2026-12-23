"""Agent tools for destructive download actions.

Kept out of the already oversized builtin tool module; the tool only creates a
server-validated confirmation proposal, while the actual deletion lives in
``download_approvals`` behind the action registry.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class GetDownloadFilesTool:
    """Read-only qB file-level progress for one torrent."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="get_download_files",
        description=(
            "查看一个 qB 任务内部的文件明细（只读）：每个文件的路径、大小、下载进度、优先级，"
            "以及已完成/未完成文件数与已下载字节数。hash 来自 list_active_downloads 或 get_download_status。"
            "用户问「这个任务下了几个文件/还差哪些文件/文件总大小」或在删除、跳过附件前核对内容时使用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "hash": {"type": "string", "description": "qB 任务 hash（来自 list_active_downloads/get_download_status）"},
                "limit": {"type": "integer", "description": "最多返回文件数（默认 500，最大 1000）"},
            },
            "required": ["hash"],
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        torrent_hash = str(arguments.get("hash") or "").strip().lower()
        if not torrent_hash:
            return {"ok": False, "error": "缺少 qB 任务 hash"}
        try:
            limit = max(1, min(int(arguments.get("limit") or 500), 1000))
        except (TypeError, ValueError):
            limit = 500
        qb = getattr(context.runtime.downloads, "qb", None)
        if qb is None:
            return {"ok": False, "error": "qB 功能不可用"}
        try:
            raw_files = qb.torrent_files(torrent_hash)
        except Exception as exc:
            return {"ok": False, "error": f"读取任务文件失败: {type(exc).__name__}"}
        files: list[dict[str, Any]] = []
        completed = 0
        incomplete = 0
        total_size = 0
        completed_size = 0
        for row in raw_files or []:
            if not isinstance(row, dict):
                continue
            try:
                size = max(0, int(row.get("size") or 0))
            except (TypeError, ValueError):
                size = 0
            try:
                progress = max(0.0, min(1.0, float(row.get("progress") or 0.0)))
            except (TypeError, ValueError):
                progress = 0.0
            total_size += size
            completed_size += int(size * progress)
            if progress >= 1.0:
                completed += 1
            else:
                incomplete += 1
            if len(files) < limit:
                files.append({
                    "index": row.get("index"),
                    "name": self.clean_text(row.get("name"), 240),
                    "size": size,
                    "progress": round(progress * 100, 1),
                    "priority": row.get("priority"),
                })
        return {
            "ok": True,
            "hash": torrent_hash,
            "files": files,
            "total_files": len(raw_files) if isinstance(raw_files, list) else len(files),
            "returned_files": len(files),
            "completed_files": completed,
            "incomplete_files": incomplete,
            "total_size": total_size,
            "completed_size": completed_size,
            "truncated": isinstance(raw_files, list) and len(raw_files) > len(files),
            "_result_budget": 16_000,
            "message": (
                f"任务共 {len(raw_files) if isinstance(raw_files, list) else len(files)} 个文件，"
                f"已完成 {completed} 个、未完成 {incomplete} 个，"
                f"已下载 {completed_size/(1024**3):.2f}GB / 总计 {total_size/(1024**3):.2f}GB。"
            ),
        }


@dataclass(slots=True)
class DeleteDownloadTool:
    """Confirm-gated qB task removal; never deletes before user approval."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="delete_download",
        description=(
            "删除 qB 下载任务（需要 download.replace 权限）。默认只移除任务记录并保留已下载文件；"
            "delete_files=true 会连同任务目录内的已下载媒体一起删除，无法恢复。"
            "默认不会直接执行：先核对任务，再由服务端生成确认卡片，用户批准后才删除；"
            "管理员开启「审批 AI 自动批准」后，审批 AI 可按上下文安全放行，拒绝或异常时仍转人工确认。"
            "用户明确说「删除这个下载任务/连同文件一起删掉」时使用；只是暂停或取消排队用 control_download。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "hash": {
                    "type": "string",
                    "description": "qB 任务 hash（来自 list_active_downloads/get_download_status；与 name 二选一，优先用 hash）",
                },
                "name": {"type": "string", "description": "按任务名包含匹配；匹配多个任务时会拒绝并要求改用 hash"},
                "delete_files": {"type": "boolean", "description": "是否同时删除已下载文件，默认 false（只移除任务）"},
                "reason": {"type": "string", "description": "为什么要删除，供确认卡片核对"},
            },
        },
        required_permission="download.replace",
        risk="medium",
        effect="approval",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        request = getattr(service, "request_download_delete", None)
        if not callable(request):
            return {"ok": False, "error": "下载删除服务不可用"}
        try:
            result = request(context, arguments)
        except InterruptedError:
            raise
        except Exception as exc:
            return {"ok": False, "error": f"生成删除确认失败: {type(exc).__name__}"}
        return result if isinstance(result, dict) else {"ok": False, "error": "删除确认返回格式异常"}
