"""Observe existing asyncio worker dispatch without changing resource ownership."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import TypeVar

_T = TypeVar('_T')


async def observed_thread(operation: Callable[[], _T], observations: dict[str, int | float]) -> _T:
    submitted = time.perf_counter()

    def perform() -> _T:
        started = time.perf_counter()
        observations['queue_ms'] = (started - submitted) * 1000
        try:
            return operation()
        finally:
            observations['work_ms'] = (time.perf_counter() - started) * 1000

    # to_thread preserves the caller context and the existing cancellation /
    # executor lifecycle. A cancelled active worker records only in this small
    # private dictionary; it cannot append to a closed foreground trace.
    return await asyncio.to_thread(perform)
