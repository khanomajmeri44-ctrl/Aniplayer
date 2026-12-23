from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..capabilities.external import ExecutionControl
from .ports import FollowFeedStore


class GuardedFeedStore:
    """Bind a mutation to the caller's current execution authority."""

    def __init__(self, store: FollowFeedStore, execution: ExecutionControl) -> None:
        self.store, self.execution = store, execution

    def get_any(self, namespace: str, key: str) -> Any:
        return self.store.get_any(namespace, key)

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.execution.commit(lambda: self.store.set(namespace, key, value))

    def update(self, namespace: str, key: str, mutation: Callable[[Any], Any]) -> Any:
        result: list[Any] = []

        def write() -> None:
            result.append(self.store.update(namespace, key, mutation))

        self.execution.commit(write)
        return result[0]
