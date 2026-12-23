"""Per-thread model provenance and per-context usage sink, owned independently of the compatibility core."""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextvars import ContextVar, Token
from typing import Any

MODEL_TRACE = threading.local()
UsageSink = Callable[[Mapping[str, Any], str], None]
_USAGE_SINK: ContextVar[UsageSink | None] = ContextVar("model_usage_sink", default=None)


def record_model_trace(model: str) -> None:
    MODEL_TRACE.model = str(model or "")


def current_model_trace() -> str:
    return str(getattr(MODEL_TRACE, "model", "") or "")


def bind_usage_sink(sink: UsageSink) -> Token[UsageSink | None]:
    return _USAGE_SINK.set(sink)


def reset_usage_sink(token: Token[UsageSink | None]) -> None:
    _USAGE_SINK.reset(token)


def record_model_usage(usage: Mapping[str, Any] | None, *, model: str = "") -> None:
    if not isinstance(usage, Mapping):
        return
    sink = _USAGE_SINK.get()
    if sink is None:
        return
    sink(usage, str(model or ""))
