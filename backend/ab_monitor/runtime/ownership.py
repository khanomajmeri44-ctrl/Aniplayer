"""Bind fixed callbacks to the runtime lifetime and the caller's execution."""
from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import ParamSpec, TypeVar

from ..capabilities.external import ExecutionControl

_P = ParamSpec('_P')
_T = TypeVar('_T')


def fenced_write(execution: ExecutionControl, operation: Callable[_P, _T]) -> Callable[_P, _T]:
    @wraps(operation)
    def invoke(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        result: list[_T] = []
        execution.commit(lambda: result.append(operation(*args, **kwargs)))
        return result[0]
    return invoke
