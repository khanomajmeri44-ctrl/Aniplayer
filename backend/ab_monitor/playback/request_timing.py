"""Bounded header-path timings, excluding media transfer and private payloads."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

LOG = logging.getLogger('uvicorn.error.playback_timing')
STAGES = frozenset({'auth', 'selection', 'catalog_item', 'file_candidates', 'catalog_lookup',
                    'projection_content', 'projection_build', 'projection_reuse', 'series_review', 'quota',
                    'metadata_probe', 'metadata_duration', 'metadata_cover', 'quality_recipe', 'transcode_start'})


@dataclass
class _Trace:
    identity_hash: str
    started: float
    thread_id: int
    stages: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False
    dropped: int = 0

    def publish(self, outcome: str, status_code: int | None = None) -> None:
        if self.closed or self.thread_id != threading.get_ident():
            return
        self.closed = True
        with contextlib.suppress(Exception):
            LOG.info(json.dumps({'event': 'playback_request_timing', 'request_id_hash': self.identity_hash,
                                 'headers_ms': round((time.perf_counter() - self.started) * 1000, 3),
                                 'outcome': outcome, 'status_code': status_code,
                                 'stages': self.stages, 'dropped_stages': self.dropped}, separators=(',', ':')))


_CURRENT: ContextVar[_Trace | None] = ContextVar('playback_request_timing', default=None)


@contextlib.contextmanager
def playback_trace(request_id: str) -> Iterator[None]:
    # A supplied request id may contain credentials; never log its raw value.
    trace = _Trace(hashlib.sha256(request_id.encode('utf-8', 'surrogatepass')).hexdigest(), time.perf_counter(), threading.get_ident())
    token = _CURRENT.set(trace)
    outcome = 'complete'
    try:
        yield
    except BaseException:
        outcome = 'error'
        raise
    finally:
        trace.publish(outcome)
        _CURRENT.reset(token)


@contextlib.contextmanager
def playback_stage(stage: str) -> Iterator[None]:
    trace = _CURRENT.get()
    if trace is None or trace.closed or trace.thread_id != threading.get_ident() or stage not in STAGES:
        yield
        return
    started = time.perf_counter()
    outcome = 'ok'
    try:
        yield
    except BaseException:
        outcome = 'error'
        raise
    finally:
        if not trace.closed:
            if len(trace.stages) < 64:
                trace.stages.append({'stage': stage, 'elapsed_ms': round((time.perf_counter() - started) * 1000, 3), 'outcome': outcome})
            else:
                trace.dropped += 1


def playback_headers_ready(status_code: int = 200) -> None:
    trace = _CURRENT.get()
    if trace is not None:
        trace.publish('headers-ready', status_code)
