"""Model-owned plan updates for long multi-step runs."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]
_PLAN_STATUSES = {"pending", "in_progress", "completed"}
_PLAN_MAX_STEPS = 8


@dataclass(slots=True)
class UpdatePlanTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="update_plan",
        description=(
            "更新本轮任务的执行计划，让用户看到阶段进度（可选）。每次传入完整计划，"
            "status 为 pending/in_progress/completed。多步任务（多季度核对、下载体检、网盘取回、"
            "批量修复）建议开始时建计划并在阶段变化时更新；简单问答不要调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "step": {"type": "string", "description": "简短步骤描述"},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                                "description": "步骤状态",
                            },
                        },
                        "required": ["step", "status"],
                    },
                    "description": "完整的计划步骤（最多 8 步）",
                },
                "explanation": {"type": "string", "description": "为什么调整计划（可选）"},
            },
            "required": ["steps"],
        },
        risk="low",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        del context
        raw_steps = arguments.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return {"ok": False, "error": "steps 必须是非空数组"}
        if len(raw_steps) > _PLAN_MAX_STEPS:
            return {"ok": False, "error": f"计划最多 {_PLAN_MAX_STEPS} 步"}
        steps: list[dict[str, str]] = []
        for raw in raw_steps:
            if not isinstance(raw, dict):
                return {"ok": False, "error": "每个计划步骤必须是对象"}
            text = self.clean_text(raw.get("step"), 120)
            status = str(raw.get("status") or "").strip().lower()
            if not text:
                return {"ok": False, "error": "计划步骤缺少 step 文本"}
            if status not in _PLAN_STATUSES:
                return {"ok": False, "error": "status 只能是 pending/in_progress/completed"}
            steps.append({"step": text, "status": status})
        if not steps:
            return {"ok": False, "error": "计划不能为空"}
        done = sum(1 for step in steps if step["status"] == "completed")
        current = next((step["step"] for step in steps if step["status"] == "in_progress"), "")
        summary = f"计划 {done}/{len(steps)} 完成"
        if current:
            summary += f"，当前：{current}"
        return {
            "ok": True,
            "plan": steps,
            "explanation": self.clean_text(arguments.get("explanation"), 240),
            "message": summary,
        }
