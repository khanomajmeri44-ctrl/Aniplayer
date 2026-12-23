"""Provider-neutral model call helpers with bounded retries, jitter, and real timeouts.

Inspired by Eino ADK ``retry_chatmodel`` and OpenAI Agents SDK ``run_internal/model_retry``.
"""
from __future__ import annotations

import random
import re
import time
from collections.abc import Callable
from typing import Any, cast

AGENT_LLM_RETRIES = 3
AI_RETRY_DELAYS_SECONDS = (2.0, 4.0)
MAX_RETRY_AFTER_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 8.0

_OVERFLOW_PATTERN = re.compile(
    r"(?:context[\s_-]*length|context[\s_-]*window|maximum[\s_-]*context|too\s+many\s+tokens|"
    r"prompt\s+is\s+too\s+long|exceed\w*\s+.*context|上下文长度|超过.{0,8}上下文|token\s*超)",
    re.I,
)
_RETRY_AFTER_PATTERN = re.compile(r"retry[\s_-]*after\s*[:=]\s*(\d+(?:\.\d+)?)", re.I)


def context_overflow_error(exc: BaseException) -> bool:
    return bool(_OVERFLOW_PATTERN.search(str(exc)))


def extract_retry_after(exc: BaseException) -> float | None:
    """Parse Retry-After seconds from exception attributes or message text."""
    raw_attr = getattr(exc, "retry_after", None)
    if isinstance(raw_attr, (int, float)) and not isinstance(raw_attr, bool) and raw_attr > 0:
        return max(0.5, min(float(raw_attr), MAX_RETRY_AFTER_SECONDS))
    match = _RETRY_AFTER_PATTERN.search(str(exc))
    if match:
        try:
            seconds = float(match.group(1))
            if seconds > 0:
                return max(0.5, min(seconds, MAX_RETRY_AFTER_SECONDS))
        except ValueError:
            return None
    return None


def compute_retry_delay(
    attempt: int,
    *,
    retry_after: float | None = None,
    remaining: float | None = None,
    jitter: bool = True,
) -> float:
    """Bounded exponential backoff with optional +/-25% jitter and deadline clamping."""
    if retry_after is not None and retry_after > 0:
        delay = min(retry_after, MAX_RETRY_AFTER_SECONDS)
    else:
        base = min(MAX_BACKOFF_SECONDS, 1.5 * (2 ** max(0, attempt)))
        delay = base * random.uniform(0.75, 1.25) if jitter else base
    if remaining is not None:
        delay = min(delay, max(0.5, remaining - 1.0))
    return round(max(0.1, delay), 2)


def retryable_ai_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    if any(code in text for code in ("ai http 400", "ai http 401", "ai http 403", "ai http 404", "ai http 422")):
        return False
    return any(
        marker in text
        for marker in (
            "ai http 408",
            "ai http 429",
            "ai http 500",
            "ai http 502",
            "ai http 503",
            "ai http 504",
            "rate limit",
            "timed out",
            "temporarily unavailable",
            "connection reset",
            "connection closed",
            "socket hang up",
            "unexpected_eof",
            "overloaded",
        )
    ) or isinstance(exc, (TimeoutError, ConnectionError, OSError))


def chat_json_call(
    client: Any,
    prompt: list[dict[str, str]],
    *,
    max_tokens: int,
    timeout: float | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    if timeout is not None:
        try:
            return cast(dict[str, Any], client.chat_json(prompt, max_tokens=max_tokens, timeout=timeout, **kwargs))
        except TypeError as exc:
            if "timeout" not in str(exc).lower():
                raise
    return cast(dict[str, Any], client.chat_json(prompt, max_tokens=max_tokens, **kwargs))


def chat_tools_call(
    client: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    max_tokens: int,
    timeout: float | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    if timeout is not None:
        try:
            return cast(
                dict[str, Any],
                client.chat_tools(messages, tools, max_tokens=max_tokens, timeout=timeout, **kwargs),
            )
        except TypeError as exc:
            if "timeout" not in str(exc).lower():
                raise
    return cast(dict[str, Any], client.chat_tools(messages, tools, max_tokens=max_tokens, **kwargs))


def chat_tools_stream_call(
    client: Any,
    callable_obj: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    max_tokens: int,
    timeout: float | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    del client
    call_kwargs = dict(kwargs)
    if timeout is not None:
        call_kwargs["timeout"] = timeout
    while True:
        try:
            return cast(dict[str, Any], callable_obj(messages, tools, max_tokens=max_tokens, **call_kwargs))
        except TypeError as exc:
            text = str(exc).lower()
            unsupported = next((key for key in ("on_tool_delta", "timeout") if key in call_kwargs and key in text), None)
            if unsupported is None:
                raise
            call_kwargs.pop(unsupported, None)


AGENT_STREAM_MAX_TOKENS = 8_000
AGENT_FINAL_MAX_TOKENS = 4_096


def agent_llm_call(
    client: Any,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    stream_sink: Callable[[str], None] | None = None,
    tool_delta_sink: Callable[[str, str], None] | None = None,
    deadline: float | None = None,
    check: Callable[[], None] | None = None,
    wait: Callable[[float], None] | None = None,
    compact: Callable[[], Any] | None = None,
    on_retry: Callable[[str, int, float], None] | None = None,
) -> dict[str, Any]:
    """One model turn with real transport deadlines, jittered retry, and overflow compaction."""
    last: Exception | None = None
    attempt = 0
    compacted = False
    while attempt < AGENT_LLM_RETRIES:
        if check is not None:
            check()
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("agent llm deadline exceeded")
        try:
            remaining = max(1.0, deadline - time.monotonic()) if deadline is not None else None
            stream_call = getattr(client, "chat_tools_stream", None)
            if stream_sink is not None and attempt == 0 and callable(stream_call):
                result = chat_tools_stream_call(
                    client,
                    stream_call,
                    messages,
                    tools,
                    max_tokens=AGENT_STREAM_MAX_TOKENS,
                    enable_thinking=True,
                    on_delta=stream_sink,
                    on_tool_delta=tool_delta_sink,
                    timeout=min(remaining, 150) if remaining is not None else None,
                )
            else:
                # Preserve full token budget when retrying from a stream failure
                # or calling with tools so long reasoning / render_ui / Markdown
                # responses are never prematurely truncated.
                fallback_tokens = AGENT_STREAM_MAX_TOKENS if (stream_sink is not None or tools) else AGENT_FINAL_MAX_TOKENS
                result = chat_tools_call(
                    client,
                    messages,
                    tools,
                    max_tokens=fallback_tokens,
                    enable_thinking=True,
                    timeout=min(remaining, 90 if stream_sink is not None else 60) if remaining is not None else None,
                )
            if check is not None:
                check()
            return result
        except InterruptedError:
            raise
        except Exception as exc:
            if check is not None:
                check()
            if context_overflow_error(exc) and not compacted:
                if compact is not None:
                    compact()
                compacted = True
                if on_retry is not None:
                    on_retry("context_overflow_compact", attempt + 1, 0.0)
                last = exc
                continue
            if not retryable_ai_error(exc):
                raise
            last = exc
            remaining = (deadline - time.monotonic()) if deadline is not None else None
            if remaining is not None and remaining <= 5:
                break
            delay = compute_retry_delay(
                attempt,
                retry_after=extract_retry_after(exc),
                remaining=remaining,
            )
            if on_retry is not None:
                on_retry(type(exc).__name__, attempt + 1, delay)
            if wait is not None:
                wait(delay)
            attempt += 1
    raise last if last else ValueError("agent llm call failed")
