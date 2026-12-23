"""Shared lease checks, guarded commits and interruptible retry waits for agent jobs."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Protocol, TypeVar

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK
from ..jobs.execution import JobExecutionContext


class FetchPage(Protocol):
    """Lease-aware fetcher using the application public network gateway."""

    def __call__(
        self,
        value: str,
        *,
        max_bytes: int,
        accepted_types: tuple[str, ...],
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        proxy: str | None = None,
    ) -> tuple[str, str, bytes]: ...


_SOURCE_EXECUTION: ContextVar[JobExecutionContext | None] = ContextVar("agent_source_execution", default=None)
_T = TypeVar("_T")

_SOURCE_CHECK = EXTERNAL_EXECUTION_CHECK


def _check_source_execution() -> None:
    check = _SOURCE_CHECK.get()
    if check is not None:
        check()


def _source_commit(callback: Callable[[], _T]) -> _T:
    control = _SOURCE_EXECUTION.get()
    if control is not None:
        return control.commit(callback)
    _check_source_execution()
    return callback()


def _source_retry_wait(seconds: float) -> None:
    if _SOURCE_CHECK.get() is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while True:
        _check_source_execution()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))
