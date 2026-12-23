"""Context-local cooperative check shared by declared external adapters."""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

EXTERNAL_EXECUTION_CHECK: ContextVar[Callable[[], None] | None] = ContextVar("external_execution_check", default=None)

EXTERNAL_EXECUTION_COMMIT: ContextVar[Callable[[Callable[[], None]], object] | None] = ContextVar("external_execution_commit", default=None)


@contextmanager
def external_execution(check: Callable[[], None], commit: Callable[[Callable[[], None]], object] | None = None) -> Iterator[None]:
    binding = EXTERNAL_EXECUTION_CHECK.set(check)
    commit_binding = EXTERNAL_EXECUTION_COMMIT.set(commit)
    try:
        check()
        yield
        check()
    finally:
        EXTERNAL_EXECUTION_COMMIT.reset(commit_binding)
        EXTERNAL_EXECUTION_CHECK.reset(binding)


class ExecutionControl(Protocol):
    def checkpoint(self) -> None: ...
    def wait(self, seconds: float) -> None: ...
    def commit(self, callback: Callable[[], None]) -> None: ...


class ContextExternalExecution:
    """共享外部执行端口: 从调用上下文读取现代外部检查(contextvar), 不保存任务态。

    无绑定上下文(Web 请求线程/独立调用)时 checkpoint no-op、wait 直接睡,
    commit 先检查再执行, 与旧实现的独立调用语义一致。
    """

    def checkpoint(self) -> None:
        check = EXTERNAL_EXECUTION_CHECK.get()
        if check is not None:
            check()

    def wait(self, seconds: float) -> None:
        if EXTERNAL_EXECUTION_CHECK.get() is None:
            time.sleep(seconds)
            return
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    def commit(self, callback: Callable[[], None]) -> None:
        self.checkpoint()
        commit = EXTERNAL_EXECUTION_COMMIT.get()
        if commit is not None:
            commit(callback)
        else:
            callback()
