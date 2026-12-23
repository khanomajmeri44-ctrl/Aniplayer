"""Thread-local write admission for cooperative background maintenance.

SQL owners remain unchanged. A maintenance round supplies its checkpoint;
normal Web/Worker operations have no binding and retain their existing rules.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_WRITE_CHECK: ContextVar[Callable[[], None] | None] = ContextVar("background_write_check", default=None)
_RECEIPT: ContextVar[Callable[[str, str, str], None] | None] = ContextVar("background_receipt", default=None)


def external_operation_receipts_enabled() -> bool:
    return _RECEIPT.get() is not None


def completed_external_operation(provider: str, operation: str, identity: str) -> None:
    """Record only an already accepted mutation, never authorize another one."""
    callback = _RECEIPT.get()
    if callback is not None:
        callback(provider, operation, identity)


@contextmanager
def completed_operation_receipts(callback: Callable[[str, str, str], None]) -> Iterator[None]:
    binding = _RECEIPT.set(callback)
    try:
        yield
    finally:
        _RECEIPT.reset(binding)


def check_background_write() -> None:
    checkpoint = _WRITE_CHECK.get()
    if checkpoint is not None:
        checkpoint()


@contextmanager
def background_write_control(checkpoint: Callable[[], None] | None) -> Iterator[None]:
    binding = _WRITE_CHECK.set(checkpoint)
    try:
        yield
    finally:
        _WRITE_CHECK.reset(binding)
