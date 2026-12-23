from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol


class ReplacementHistoryStore(Protocol):
    def read(self, bangumi_key: str) -> Any: ...
    def update(self, bangumi_key: str, mutation: Callable[[Any], dict[str, Any]]) -> Any: ...


class AtomicRecordCache(Protocol):
    def get_any(self, namespace: str, key: str) -> Any: ...
    def update(self, namespace: str, key: str, mutation: Callable[[Any], Any]) -> Any: ...
