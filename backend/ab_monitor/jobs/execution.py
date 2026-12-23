"""Execution ownership and cooperative stopping, independent of the old core."""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeVar

from .contracts import UpdateOutcome

T = TypeVar("T")


class StopSignal(Protocol):
    def is_set(self) -> bool: ...


class ExecutionLost(InterruptedError):
    """This executor must not perform another business operation or writeback."""


class ExecutionCanceled(InterruptedError):
    """The current executor must acknowledge the accepted cancellation."""


def check_stop(stop: StopSignal | None) -> None:
    """Checkpoint for transport loops accepting a cooperative stop capability."""
    if stop is not None and stop.is_set():
        raise InterruptedError("后台任务传输已中断")


class ExecutionScope:
    """A dispatch lease is linked to the exact claim made inside its handler."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._revoke: Callable[[], bool] | None = None

    def bind(self, revoke: Callable[[], bool]) -> None:
        with self._lock:
            self._revoke = revoke
            already_stopped = self.stopped.is_set()
        if already_stopped:
            revoke()

    def revoke(self) -> None:
        self.stopped.set()
        with self._lock:
            callback = self._revoke
        if callback is not None:
            callback()


_SCOPE: ContextVar[ExecutionScope | None] = ContextVar("background_job_execution", default=None)


def current_scope(job_id: str) -> ExecutionScope | None:
    scope = _SCOPE.get()
    return scope if scope is not None and scope.job_id == job_id else None


@contextmanager
def dispatch_scope(scope: ExecutionScope) -> Iterator[None]:
    binding = _SCOPE.set(scope)
    try:
        yield
    finally:
        _SCOPE.reset(binding)


@dataclass(frozen=True, slots=True)
class JobExecutionContext:
    """A fixed job generation; callbacks expose no whole-service capability."""

    job_id: str
    token: str
    _state: Callable[[], str]
    _invalidate: Callable[[], bool]
    _commit: Callable[[Callable[[], None]], UpdateOutcome]
    _stop: StopSignal | None = None

    def checkpoint(self) -> None:
        if self._stop is not None and self._stop.is_set():
            self._invalidate()
            raise ExecutionLost("后台任务执行已中断")
        state = self._state()
        if state == "cancel-requested":
            raise ExecutionCanceled("任务已请求取消")
        if state != "active":
            raise ExecutionLost("后台任务执行权已失效")

    def commit(self, callback: Callable[[], T]) -> T:
        """Fence a short business write against recovery/cancel of this claim."""
        result: list[T] = []
        self.checkpoint()
        def guarded() -> None:
            self.checkpoint()
            result.append(callback())
        outcome = self._commit(guarded)
        if not outcome.ok:
            self.checkpoint()
            raise ExecutionLost("后台任务业务写入被拒绝")
        return result[0]

    def is_set(self) -> bool:
        try:
            self.checkpoint()
        except (ExecutionLost, ExecutionCanceled):
            return True
        return False
