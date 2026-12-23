"""Token usage normalization, per-round tracking, and formatting (GLM-first + provider-universal).

Handles Zhipu GLM (BigModel / Coding Plan / glm-4.x / glm-5.x), OpenAI-compatible,
DeepSeek, Anthropic, and Gemini usage payloads uniformly, including prompt-cache
and reasoning-token breakdowns.
"""
from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any

from ..integrations.model_trace import bind_usage_sink, reset_usage_sink

_GLM_HOST_SUFFIXES = ("bigmodel.cn", "zhipuai.cn", "z.ai")

_ACTIVE_TRACKER: ContextVar[RunUsageTracker | None] = ContextVar("agent_active_usage_tracker", default=None)


def is_glm_endpoint(model: str = "", base_url: str = "") -> bool:
    """Return True when the model or endpoint targets Zhipu GLM."""
    if str(model or "").strip().lower().startswith("glm-"):
        return True
    try:
        host = (urllib.parse.urlparse(str(base_url or "").strip()).hostname or "").strip().lower()
    except Exception:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _GLM_HOST_SUFFIXES)


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        num = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, num)


def normalize_token_usage(raw: Mapping[str, Any] | None) -> dict[str, int] | None:
    """Normalize a provider ``usage`` object into compact non-negative token counts.

    Priority fields (GLM & OpenAI-compat):
    - ``prompt_tokens`` / ``completion_tokens`` / ``total_tokens``
    - ``prompt_tokens_details.cached_tokens`` (GLM-4.7/5.x & OpenAI)
    - ``completion_tokens_details.reasoning_tokens`` (GLM-4.7/5.3 & OpenAI o-series)
    Also accepts DeepSeek, Anthropic, and Gemini aliases as universal fallback.
    """
    if not isinstance(raw, Mapping):
        return None
    prompt = _nonneg_int(
        raw.get("prompt_tokens")
        if raw.get("prompt_tokens") is not None
        else raw.get("input_tokens")
        if raw.get("input_tokens") is not None
        else raw.get("promptTokenCount")
    )
    completion = _nonneg_int(
        raw.get("completion_tokens")
        if raw.get("completion_tokens") is not None
        else raw.get("output_tokens")
        if raw.get("output_tokens") is not None
        else raw.get("candidatesTokenCount")
    )
    total = _nonneg_int(
        raw.get("total_tokens")
        if raw.get("total_tokens") is not None
        else raw.get("totalTokenCount")
    )
    if total == 0 and (prompt > 0 or completion > 0):
        total = prompt + completion
    if total == 0 and prompt == 0 and completion == 0:
        return None

    prompt_details = raw.get("prompt_tokens_details")
    prompt_details_map = prompt_details if isinstance(prompt_details, Mapping) else {}
    cached = _nonneg_int(
        prompt_details_map.get("cached_tokens")
        if prompt_details_map.get("cached_tokens") is not None
        else raw.get("cached_tokens")
        if raw.get("cached_tokens") is not None
        else raw.get("prompt_cache_hit_tokens")
        if raw.get("prompt_cache_hit_tokens") is not None
        else raw.get("cache_read_input_tokens")
        if raw.get("cache_read_input_tokens") is not None
        else raw.get("cachedContentTokenCount")
    )

    completion_details = raw.get("completion_tokens_details")
    completion_details_map = completion_details if isinstance(completion_details, Mapping) else {}
    reasoning = _nonneg_int(
        completion_details_map.get("reasoning_tokens")
        if completion_details_map.get("reasoning_tokens") is not None
        else raw.get("reasoning_tokens")
        if raw.get("reasoning_tokens") is not None
        else raw.get("thoughtsTokenCount")
    )

    result: dict[str, int] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }
    if cached > 0:
        result["cached_tokens"] = cached
    if reasoning > 0:
        result["reasoning_tokens"] = reasoning
    return result


def merge_token_usage(
    base: Mapping[str, Any] | None,
    extra: Mapping[str, Any] | None,
) -> dict[str, int] | None:
    """Sum two normalized usage dicts safely."""
    first = normalize_token_usage(base)
    second = normalize_token_usage(extra)
    if first is None:
        return second
    if second is None:
        return first
    merged: dict[str, int] = {
        "prompt_tokens": first["prompt_tokens"] + second["prompt_tokens"],
        "completion_tokens": first["completion_tokens"] + second["completion_tokens"],
        "total_tokens": first["total_tokens"] + second["total_tokens"],
    }
    cached = first.get("cached_tokens", 0) + second.get("cached_tokens", 0)
    if cached > 0:
        merged["cached_tokens"] = cached
    reasoning = first.get("reasoning_tokens", 0) + second.get("reasoning_tokens", 0)
    if reasoning > 0:
        merged["reasoning_tokens"] = reasoning
    return merged


def _format_num(value: int) -> str:
    return f"{int(value):,}"


def format_round_usage_event(
    round_no: int,
    usage: Mapping[str, Any],
    *,
    cumulative: Mapping[str, Any] | None = None,
) -> str:
    """Format a concise per-round token usage line for live activity and trace logs."""
    norm = normalize_token_usage(usage)
    if norm is None:
        return ""
    details: list[str] = []
    if norm.get("cached_tokens"):
        details.append(f"缓存 {_format_num(norm['cached_tokens'])}")
    if norm.get("reasoning_tokens"):
        details.append(f"推理 {_format_num(norm['reasoning_tokens'])}")
    detail_suffix = f"（{' · '.join(details)}）" if details else ""
    line = (
        f"第 {round_no} 轮结束 · Token 消耗 {_format_num(norm['total_tokens'])}"
        f"（输入 {_format_num(norm['prompt_tokens'])} / 输出 {_format_num(norm['completion_tokens'])}）"
        f"{detail_suffix}"
    )
    cum = normalize_token_usage(cumulative)
    if cum and cum["total_tokens"] > norm["total_tokens"]:
        line += f" · 本次累计 {_format_num(cum['total_tokens'])}"
    return line


def sanitize_public_usage(raw: Any) -> dict[str, Any] | None:
    """Sanitize a run/turn usage summary before persisting in public message payloads."""
    if not isinstance(raw, Mapping):
        return None
    totals = normalize_token_usage(raw)
    if totals is None:
        return None
    out: dict[str, Any] = dict(totals)
    calls = _nonneg_int(raw.get("calls"))
    if calls > 0:
        out["calls"] = calls
    rounds_out: list[dict[str, Any]] = []
    raw_rounds = raw.get("rounds")
    if isinstance(raw_rounds, list):
        for item in raw_rounds[:24]:
            if not isinstance(item, Mapping):
                continue
            r_usage = normalize_token_usage(item)
            if r_usage is None:
                continue
            entry: dict[str, Any] = {"round": max(1, _nonneg_int(item.get("round")) or len(rounds_out) + 1), **r_usage}
            model_name = str(item.get("model") or "").strip()[:80]
            if model_name:
                entry["model"] = model_name
            rounds_out.append(entry)
    if rounds_out:
        out["rounds"] = rounds_out
    return out


@dataclass
class RunUsageTracker:
    """Tracks per-round and total token consumption across all LLM calls in one agent run."""

    totals: dict[str, int] | None = None
    calls: int = 0
    rounds: list[dict[str, Any]] = field(default_factory=list)
    _current_round: int | None = None
    _current_round_usage: dict[str, int] | None = None
    _current_round_model: str = ""
    charge: Callable[[dict[str, int], str], None] | None = None
    before_request: Callable[[], None] | None = None

    def begin_round(self, round_no: int) -> None:
        self._current_round = max(1, int(round_no))
        self._current_round_usage = None
        self._current_round_model = ""

    def record(self, raw_usage: Mapping[str, Any] | None, *, model: str = "") -> None:
        norm = normalize_token_usage(raw_usage)
        if norm is None:
            return
        if self.charge:
            self.charge(norm, model)
        self.totals = merge_token_usage(self.totals, norm)
        self.calls += 1
        if self._current_round is not None:
            self._current_round_usage = merge_token_usage(self._current_round_usage, norm)
            if model:
                self._current_round_model = str(model).strip()[:80]

    def finish_round(
        self,
        round_no: int,
        *,
        fallback_usage: Mapping[str, Any] | None = None,
        model: str = "",
    ) -> dict[str, Any] | None:
        round_id = max(1, int(round_no))
        usage = self._current_round_usage
        used_model = self._current_round_model or str(model or "").strip()[:80]
        if usage is None and fallback_usage is not None:
            norm = normalize_token_usage(fallback_usage)
            if norm is not None:
                self.record(norm, model=used_model)
                usage = norm
        self._current_round = None
        self._current_round_usage = None
        self._current_round_model = ""
        if usage is None:
            return None
        entry: dict[str, Any] = {"round": round_id, **usage}
        if used_model:
            entry["model"] = used_model
        self.rounds.append(entry)
        return entry

    def snapshot(self) -> dict[str, Any] | None:
        if self.totals is None:
            return None
        snap: dict[str, Any] = dict(self.totals)
        if self.calls > 0:
            snap["calls"] = self.calls
        if self.rounds:
            snap["rounds"] = [dict(item) for item in self.rounds]
        return snap


def bind_usage_tracker(tracker: RunUsageTracker) -> tuple[Token[RunUsageTracker | None], Token[Any]]:
    """Bind ``tracker`` to the current execution context and model_trace usage sink."""
    tracker_token = _ACTIVE_TRACKER.set(tracker)
    sink_token = bind_usage_sink(lambda raw, model: tracker.record(raw, model=model))
    return tracker_token, sink_token


def reset_usage_tracker(tokens: tuple[Token[RunUsageTracker | None], Token[Any]]) -> None:
    tracker_token, sink_token = tokens
    reset_usage_sink(sink_token)
    _ACTIVE_TRACKER.reset(tracker_token)


def active_usage_tracker() -> RunUsageTracker | None:
    return _ACTIVE_TRACKER.get()


def commit_round_usage(
    tracker: RunUsageTracker | None,
    round_no: int,
    fallback_usage: Mapping[str, Any] | None = None,
    *,
    ledger: dict[str, Any] | None = None,
    on_event: Callable[[str, str], None] | None = None,
) -> dict[str, Any] | None:
    """Finalize one agent loop round's token usage, update ledger, and emit a live usage event."""
    if tracker is None:
        return None
    entry = tracker.finish_round(round_no, fallback_usage=fallback_usage)
    snap = tracker.snapshot()
    if ledger is not None and snap is not None:
        ledger["usage"] = snap
    if entry is not None and on_event is not None:
        text = format_round_usage_event(round_no, entry, cumulative=snap)
        if text:
            on_event("usage", text)
    return entry
