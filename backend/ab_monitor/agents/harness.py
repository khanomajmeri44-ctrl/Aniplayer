"""Execution policies for the agentic tool harness.

Pure, testable rules shared by the autonomous loop:
- parse tool-call arguments before any side effect;
- cap rounds/wall-clock and stop after repeated no-progress rounds.
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

_READONLY_LIST_ACTION_TOOLS = frozenset({"manage_user_memory", "manage_invite_codes"})


def is_mutating_tool_call(tool_spec: Any, arguments: Mapping[str, Any] | None = None) -> bool:
    """Return True when this specific tool invocation performs a side effect.

    Multi-action tools such as ``manage_user_memory`` and ``manage_invite_codes``
    declare ``effect="mutate"`` at the spec level, but ``action="list"`` is
    purely read-only and must neither enter the side-effect ledger nor trigger
    interrupted-replay lockouts.
    """
    if tool_spec is None or getattr(tool_spec, "effect", "read") == "read":
        return False
    name = str(getattr(tool_spec, "name", "") or "")
    return not (
        name in _READONLY_LIST_ACTION_TOOLS
        and isinstance(arguments, Mapping)
        and str(arguments.get("action") or "").strip().lower() == "list"
    )


def submitted_background_operation(operations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the latest successfully submitted background operation, if any."""
    for operation in reversed(operations):
        if not isinstance(operation, dict):
            continue
        if str(operation.get("status") or "") != "submitted":
            continue
        if str(operation.get("effect") or "") == "submit" or operation.get("job_id"):
            return operation
    return None

DEFAULT_MAX_ROUNDS = 12
DEFAULT_MAX_WALL_SECONDS = 240.0
HARD_MAX_ROUNDS = 24
HARD_MAX_WALL_SECONDS = 420.0
FINAL_ANSWER_GRACE_SECONDS = 60.0
NO_PROGRESS_ROUNDS = 2
RESEARCH_DEPTH_ROUNDS = {"quick": 3, "standard": 8, "deep": DEFAULT_MAX_ROUNDS, "autonomous": 16}
RESEARCH_DEPTH_WALL_SECONDS = {
    "quick": 60.0,
    "standard": 150.0,
    "deep": DEFAULT_MAX_WALL_SECONDS,
    "autonomous": 300.0,
}
DEFAULT_RESEARCH_DEPTH = "deep"


def parse_tool_arguments(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Return (arguments, error). Invalid input is never executed as empty args."""
    try:
        value = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return None, "工具参数不是合法 JSON，已拒绝执行"
    if not isinstance(value, dict):
        return None, "工具参数必须是 JSON 对象，已拒绝执行"
    return value, ""


def dedupe_tool_specs(specs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Keep one execution per identical call; return (unique specs, duplicate count)."""
    unique: dict[str, dict[str, Any]] = {}
    for spec in specs:
        unique.setdefault(str(spec.get("cache_key") or ""), spec)
    return list(unique.values()), len(specs) - len(unique)


def research_rounds(intent: dict[str, Any]) -> int:
    """LLM-planned research depth mapped to a bounded tool-round budget."""
    depth = str(intent.get("research_depth") or DEFAULT_RESEARCH_DEPTH)
    if intent.get("status_query") and depth == "deep":
        depth = "standard"
    return RESEARCH_DEPTH_ROUNDS.get(depth, RESEARCH_DEPTH_ROUNDS[DEFAULT_RESEARCH_DEPTH])


def research_budget(intent: dict[str, Any]) -> tuple[int, float]:
    """LLM-planned depth -> (tool rounds, wall-clock seconds)."""
    depth = str(intent.get("research_depth") or DEFAULT_RESEARCH_DEPTH)
    if intent.get("status_query") and depth == "deep":
        depth = "standard"
    if depth not in RESEARCH_DEPTH_ROUNDS:
        depth = DEFAULT_RESEARCH_DEPTH
    return RESEARCH_DEPTH_ROUNDS[depth], RESEARCH_DEPTH_WALL_SECONDS[depth]


def missing_required_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    """Required tool fields that are absent or empty, checked before execution."""
    required = schema.get("required")
    if not isinstance(required, list):
        return []
    return [
        str(name)
        for name in required
        if name not in arguments or arguments.get(name) in (None, "")
    ]


def _coerce_typed_value(expected_types: set[str], value: Any) -> tuple[bool, Any]:
    if value is None:
        return ("null" in expected_types or not expected_types), None
    if "boolean" in expected_types:
        if isinstance(value, bool):
            return True, value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes"}:
                return True, True
            if lowered in {"false", "0", "no"}:
                return True, False
    if "integer" in expected_types:
        if isinstance(value, int) and not isinstance(value, bool):
            return True, value
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return True, int(value)
        if isinstance(value, str):
            text = value.strip()
            if text and (text.isdigit() or (text[0] in "+-" and text[1:].isdigit())):
                return True, int(text)
    if "number" in expected_types:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
            return True, value
        if isinstance(value, str):
            try:
                parsed = float(value.strip())
                if math.isfinite(parsed):
                    return True, parsed
            except ValueError:
                pass
    if "string" in expected_types:
        if isinstance(value, str):
            return True, value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return True, str(value)
    if "array" in expected_types and isinstance(value, list):
        return True, value
    if "object" in expected_types and isinstance(value, dict):
        return True, value
    return False, value


def validate_tool_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Validate & safely coerce tool arguments against JSON schema before side effects.

    Inspired by OpenAI Agents SDK ``_function_tool_arguments``:
    - Checks missing required fields first.
    - Enforces JSON-schema ``type`` and ``enum`` constraints.
    - Safely coerces unambiguous scalar strings (e.g. ``"false"`` -> ``False``,
      ``"12"`` -> ``12``) while rejecting invalid types with model-readable feedback.
    """
    missing = missing_required_arguments(schema, arguments)
    if missing:
        return arguments, "缺少必填参数：" + "、".join(missing)

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return arguments, ""

    coerced = dict(arguments)
    for key, raw_value in arguments.items():
        prop = properties.get(key)
        if not isinstance(prop, dict) or raw_value is None:
            continue
        raw_type = prop.get("type")
        expected_types: set[str] = set()
        if isinstance(raw_type, str) and raw_type:
            expected_types.add(raw_type)
        elif isinstance(raw_type, list):
            expected_types.update(str(t) for t in raw_type if isinstance(t, str) and t)

        value = raw_value
        if expected_types:
            ok, value = _coerce_typed_value(expected_types, raw_value)
            if not ok:
                expected_label = "/".join(sorted(expected_types))
                return arguments, f"参数 {key} 类型错误，期望 {expected_label}"
            coerced[key] = value

        enum_values = prop.get("enum")
        if isinstance(enum_values, list) and enum_values and value not in enum_values:
            allowed = "、".join(str(item) for item in enum_values[:12])
            return arguments, f"参数 {key} 的值无效（{value}），仅允许：{allowed}"

    return coerced, ""


@dataclass(slots=True)
class ToolCircuitBreaker:
    """Short-circuits a tool after repeated consecutive runtime failures in one run."""

    threshold: int = 3
    consecutive_failures: dict[str, int] = field(default_factory=dict)
    tripped: set[str] = field(default_factory=set)

    def is_open(self, tool_name: str) -> bool:
        return tool_name in self.tripped

    def record_success(self, tool_name: str) -> None:
        self.consecutive_failures.pop(tool_name, None)

    def record_failure(self, tool_name: str, *, is_validation_error: bool = False) -> bool:
        """Record a tool failure; returns True if the circuit just tripped."""
        if is_validation_error or not tool_name:
            return False
        count = self.consecutive_failures.get(tool_name, 0) + 1
        self.consecutive_failures[tool_name] = count
        if count >= self.threshold:
            was_open = tool_name in self.tripped
            self.tripped.add(tool_name)
            return not was_open
        return False

    def open_tools(self) -> list[str]:
        return sorted(self.tripped)


def partition_execution_batches(
    specs: list[dict[str, Any]],
    effect_of: Callable[[str], str],
) -> list[tuple[bool, list[dict[str, Any]]]]:
    """Group contiguous read-only tool calls for parallel execution, isolating writes serially.

    Returns a list of ``(is_parallel, batch_specs)`` preserving exact call order.
    """
    batches: list[tuple[bool, list[dict[str, Any]]]] = []
    read_run: list[dict[str, Any]] = []

    def flush_reads() -> None:
        nonlocal read_run
        if read_run:
            batches.append((len(read_run) > 1, read_run))
            read_run = []

    for spec in specs:
        effect = effect_of(str(spec.get("name") or ""))
        if effect == "read":
            read_run.append(spec)
        else:
            flush_reads()
            batches.append((False, [spec]))
    flush_reads()
    return batches


def stage_conclusion(
    *,
    labels: list[str],
    new_items: int = 0,
    errors: int = 0,
    model_text: str = "",
    continuing: bool = True,
) -> str:
    """One visible stage conclusion: the model's own words, else a tool recap."""
    text = " ".join(str(model_text or "").split())
    if text and not text.lstrip().startswith(("{", "[", "```")):
        return text[:240]
    tools = "、".join(dict.fromkeys(str(label) for label in labels if str(label)))
    if not tools:
        return ""
    summary = (
        f"已完成{tools}，本轮新增 {new_items} 条资料"
        if new_items > 0
        else f"已完成{tools}核对，本轮没有新增资料"
    )
    if errors > 0:
        summary += f"（{errors} 项返回异常）"
    return summary + ("，继续核验。" if continuing else "，开始整理结论。")


@dataclass(slots=True)
class ToolLoopBudget:
    """Round/time/no-progress budget for one autonomous run."""

    max_rounds: int = DEFAULT_MAX_ROUNDS
    max_wall_seconds: float = DEFAULT_MAX_WALL_SECONDS
    no_progress_rounds: int = NO_PROGRESS_ROUNDS
    hard_max_rounds: int = HARD_MAX_ROUNDS
    hard_max_wall_seconds: float = HARD_MAX_WALL_SECONDS
    started_at: float = field(default_factory=time.monotonic)
    rounds: int = 0
    no_progress: int = 0
    last_progress: int = -1
    extensions: int = 0

    def can_extend(self) -> bool:
        return (
            self.no_progress == 0
            and self.last_progress >= 0
            and self.extensions < 2
            and self.max_rounds < self.hard_max_rounds
            and self.max_wall_seconds < self.hard_max_wall_seconds
        )

    def extend(self) -> None:
        """Grant one bounded extension while the run is still making progress."""
        if not self.can_extend():
            return
        self.max_rounds = min(self.hard_max_rounds, self.max_rounds + 2)
        self.max_wall_seconds = min(self.hard_max_wall_seconds, self.max_wall_seconds + 30.0)
        self.extensions += 1

    def final_round(self, round_index: int) -> tuple[bool, str]:
        if round_index >= self.max_rounds:
            return True, "rounds"
        if time.monotonic() - self.started_at >= self.max_wall_seconds:
            return True, "wall_clock"
        return False, ""

    @property
    def deadline(self) -> float:
        return self.started_at + self.max_wall_seconds

    def observe(self, progress_count: int) -> bool:
        """Register one completed tool round; True when progress stalled."""
        self.rounds += 1
        if progress_count > self.last_progress:
            self.last_progress = progress_count
            self.no_progress = 0
        else:
            self.no_progress += 1
        return self.no_progress >= self.no_progress_rounds
