"""Bounded foreground danmaku timings; never capture media or request payloads."""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import math
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, ParamSpec, TypeVar

LOG = logging.getLogger("uvicorn.error.danmaku_timing")
MAX_STAGES = 64
STAGES = frozenset({
    "video", "video_selection", "path_validation", "file_check", "fingerprint",
    "match", "original_source", "duration", "head_hash", "file_stat", "catalog", "match_store",
    "comments", "comments_refresh", "lease_wait", "comments_merge", "comments_store",
    "preferences", "shift", "provider_api", "provider_cdn", "provider_decode", "retry_wait",
})
P = ParamSpec("P")
R = TypeVar("R")


@dataclass
class _Trace:
    request_id: str
    request_id_hash: str
    stages: list[dict[str, Any]] = field(default_factory=list)
    dropped: int = 0
    closed: bool = False


_CURRENT: ContextVar[_Trace | None] = ContextVar("danmaku_timing", default=None)


@contextlib.contextmanager
def danmaku_trace(request_id: str = "", *, trusted: bool = False) -> Iterator[None]:
    existing = _CURRENT.get()
    if existing is not None and not existing.closed:
        yield
        return
    # A client-supplied header can be a secret even when it looks like hex.
    # Preserve the existing response header contract; correlate untrusted IDs
    # by SHA256 instead of writing the original value into this log.
    identity = request_id if trusted and re.fullmatch(r"[0-9a-f]{24,64}", request_id) else secrets.token_hex(12)
    request_id_hash = hashlib.sha256(request_id.encode("utf-8", "surrogatepass")).hexdigest() if request_id else ""
    trace = _Trace(identity, request_id_hash)
    token = _CURRENT.set(trace)
    started = time.perf_counter()
    outcome = "ok"
    try:
        yield
    except BaseException as exc:
        outcome = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
        raise
    finally:
        trace.closed = True
        _CURRENT.reset(token)
        # Logging must never turn successful playback into an application error.
        with contextlib.suppress(Exception):
            LOG.info(json.dumps({
                "event": "danmaku_timing", "request_id": trace.request_id,
                "request_id_hash": trace.request_id_hash,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                "outcome": outcome, "stages": trace.stages, "dropped_stages": trace.dropped,
            }, separators=(",", ":")))


@contextlib.contextmanager
def measure(stage: str) -> Iterator[dict[str, int | float]]:
    if stage not in STAGES:
        raise ValueError("unknown danmaku timing stage")
    trace = _CURRENT.get()
    started = time.perf_counter()
    metrics: dict[str, int | float] = {}
    outcome = "ok"
    try:
        yield metrics
    except BaseException as exc:
        outcome = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
        raise
    finally:
        # A stale-cache background task inherits the context but must not mutate
        # the completed foreground request's record or retain payloads in logs.
        if trace is not None and not trace.closed:
            if len(trace.stages) < MAX_STAGES:
                # A cancelled worker can still finish its private observations.
                # Snapshot before iteration; late completion must not break or
                # mutate the already-published foreground stage.
                observed = metrics.copy()
                trace.stages.append({
                    "stage": stage, "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                    "outcome": outcome,
                    **{key: value for key, value in observed.items()
                       if key in {"status_code", "response_bytes", "wire_bytes"} and type(value) is int and value >= 0},
                    **{key: round(value, 3) for key, value in observed.items()
                       if key in {"queue_ms", "work_ms"} and type(value) in {int, float}
                       and 0 <= value <= 600_000 and math.isfinite(value)},
                })
            else:
                trace.dropped += 1


def timed_stage(stage: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Coroutine[Any, Any, R]]]:
    def decorate(function: Callable[P, Awaitable[R]]) -> Callable[P, Coroutine[Any, Any, R]]:
        @functools.wraps(function)
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            with measure(stage):
                return await function(*args, **kwargs)
        return wrapped
    return decorate


def traced_request(function: Callable[P, Awaitable[R]]) -> Callable[P, Coroutine[Any, Any, R]]:
    @functools.wraps(function)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        with danmaku_trace():
            return await function(*args, **kwargs)
    return wrapped
