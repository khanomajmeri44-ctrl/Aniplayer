"""Read-only PikPak cloud-offload status for the discovery agent.

Uses the same monitor.view-safe projection as the task page (``rescue_tasks``):
no usernames, local paths, raw errors or magnets cross into model context.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..domain.pikpak_failures import REASONS, failure_info
from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class PikPakStatusTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="pikpak_status",
        description=(
            "查看 PikPak 云下载/离线转存状态（只读）：是否启用与绑定、代理就绪、今日流量与配额、"
            "当前救种转存/取回任务的进度、速度、阶段、失败原因和重试方式。"
            "用于「PikPak 下载好了吗」「云任务还在跑吗」「今天还剩多少流量」这类状态追问；"
            "PikPak 是 qB 卡死时的自动兜底，不要在这里重新提交下载。"
        ),
        parameters={"type": "object", "properties": {}},
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        del arguments
        service = getattr(context, "service", None)
        pikpak = getattr(service, "pikpak", None)
        rescue = getattr(pikpak, "rescue_tasks", None)
        if not callable(rescue):
            return {"ok": False, "error": "PikPak 状态投影不可用"}
        try:
            raw = rescue()
        except Exception as exc:
            return {"ok": False, "error": f"PikPak 状态查询失败: {type(exc).__name__}"}
        if not isinstance(raw, dict):
            return {"ok": False, "error": "PikPak 状态返回格式异常"}
        raw_traffic = raw.get("traffic")
        traffic: dict[str, Any] = raw_traffic if isinstance(raw_traffic, dict) else {}
        items: list[dict[str, Any]] = []
        for row in [*(raw.get("failures") or []), *(raw.get("items") or [])]:
            if not isinstance(row, dict):
                continue
            reason = row.get("failure")
            failure = None
            if isinstance(reason, dict):
                failure = failure_info(str(reason.get("code")), str(reason.get("stage")), str(reason.get("retry")))
            items.append({
                "failure": failure,
                "hash": self.clean_text(row.get("hash"), 24),
                "name": self.clean_text(row.get("name"), 200),
                "phase": self.clean_text(row.get("phase"), 40),
                "phase_label": self.clean_text(row.get("phase_label"), 60),
                "retrieve": self.clean_text(row.get("retrieve"), 20),
                "progress": row.get("progress"),
                "size": row.get("size"),
                "completed_size": row.get("completed_size"),
                "download_speed": row.get("download_speed"),
                "eta_seconds": row.get("eta_seconds"),
                "queue_position": row.get("queue_position"),
            })
        counts = raw.get("failure_counts")
        failures = {code: count for code, count in counts.items()
                    if code in REASONS and type(count) is int and count > 0} if isinstance(counts, dict) else {}
        payload: dict[str, Any] = {
            "failure_counts": failures,
            "ok": bool(raw.get("ok", True)),
            "enabled": bool(raw.get("enabled")),
            "bound": bool(raw.get("bound")),
            "proxy_ready": bool(raw.get("proxy_ready")),
            "stalled_hours": raw.get("stalled_hours"),
            "daily_traffic_gb": raw.get("daily_traffic_gb"),
            "traffic": {
                "date": traffic.get("date"),
                "used_bytes": traffic.get("used_bytes"),
                "used_gb": traffic.get("used_gb"),
                "limit_gb": traffic.get("limit_gb"),
                "unlimited": bool(traffic.get("unlimited")),
            },
            "items": items[:50],
            "_result_budget": 14_000,
        }
        if not payload["enabled"]:
            payload["message"] = "PikPak 功能未启用。"
        elif not payload["bound"]:
            payload["message"] = "PikPak 未绑定账户。"
        elif failures:
            detail = "，".join(f"{REASONS[code]} {count} 项" for code, count in failures.items())
            payload["message"] = f"PikPak 有 {sum(failures.values())} 项需要处理。{detail}"
        elif not items:
            payload["message"] = "PikPak 当前没有进行中的云下载/取回任务。"
        else:
            payload["message"] = f"PikPak 有 {len(items)} 个进行中的云任务。"
        return payload
