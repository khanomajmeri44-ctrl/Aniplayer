"""AI-callable high-level tool: fill local gaps from the user's Quark drive."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class QuarkNetdiskBackfillTool:
    """Let the AI decide, then run the reviewed missing-file planner."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_backfill",
        description=(
            "从用户自己的夸克网盘补齐本地片库缺集（规划工具，不自动下载）。"
            "工具会定位本地作品与缺失集、读取网盘目录，返回结构化 files 清单"
            "（status/suggested/尺寸/集数）供你逐个选择；本地已齐全或网盘只有特典时如实提示。"
            "选择后用 quark_netdisk_fetch(folder, title, files=[...]) 提交取回；"
            "不要依赖固定整包下载。只在用户明确要求「从夸克/我的网盘补齐某作品」时调用；"
            "普通找番、推荐或询问网盘内容不要调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "要补齐的作品名（使用用户提到的标题）"},
            },
            "required": ["title"],
        },
        required_permission="download.retry",
        risk="medium",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        title = self.clean_text(arguments.get("title"), 160)
        if not title:
            return {"ok": False, "error": "缺少要补齐的作品名"}
        service = getattr(context, "service", None)
        request = getattr(service, "request_quark_netdisk_backfill", None)
        if not callable(request):
            return {"ok": False, "error": "网盘补齐服务不可用"}
        try:
            result = request(title, context)
        except InterruptedError:
            raise
        except Exception as exc:
            return {"ok": False, "error": f"网盘补齐失败: {type(exc).__name__}"}
        if not isinstance(result, dict):
            return {"ok": False, "error": "网盘补齐返回格式异常"}
        raw_files = result.get("files")
        files: list[Any] = raw_files if isinstance(raw_files, list) else []
        raw_operation = result.get("operation")
        operation: dict[str, Any] = raw_operation if isinstance(raw_operation, dict) else {}
        return {
            "ok": bool(result.get("ok")),
            "state": str(result.get("state") or ""),
            "message": str(result.get("answer") or ""),
            "title": str(result.get("local_title") or operation.get("local_title") or title),
            "folder": str(result.get("folder") or ""),
            "folder_name": str(result.get("folder_name") or ""),
            "files": files[:200],
            "total_files": int(result.get("total_files") or len(files)),
            "suggested_files": result.get("suggested_files") or [],
            "job_id": str(operation.get("job_id") or result.get("job_id") or ""),
            "selected": int(operation.get("selected") or result.get("selected") or 0),
            "selected_labels": (
                operation.get("selected_labels")
                if isinstance(operation.get("selected_labels"), list)
                else (result.get("selected_labels") or [])
            ),
            "missing": result.get("missing") or [],
            "missing_unmatched": result.get("missing_unmatched") or [],
            "present_count": int(result.get("present_count") or 0),
            "extras_skipped": int(result.get("extras_skipped") or 0),
            "attachments_skipped": int(result.get("attachments_skipped") or 0),
            "unknown_files": int(result.get("unknown_files") or 0),
            "job_state": str(result.get("job_state") or ""),
            "job_error": str(result.get("job_error") or ""),
            "stage_details": result.get("stage_details") or {},
            "_result_budget": 24_000,
            "error": "" if result.get("ok") else str(result.get("answer") or result.get("job_error") or "网盘补齐失败"),
        }
