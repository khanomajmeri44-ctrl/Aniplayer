from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class CacheReadWrite(Protocol):
    def get(self, section: str, key: str, ttl: int) -> Any | None: ...
    def set(self, section: str, key: str, value: Any) -> None: ...


class MetadataCache(CacheReadWrite, Protocol):
    def get_any(self, section: str, key: str) -> Any | None: ...


@dataclass(frozen=True, slots=True)
class MetadataCacheView:
    _read: Callable[[str, str, int], Any]
    _read_any: Callable[[str, str], Any]
    _write: Callable[[str, str, Any], None]

    @staticmethod
    def _check(section: str) -> None:
        if section == "background_jobs":
            raise ValueError("background jobs belong to the task service")

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        self._check(section)
        return self._read(section, key, ttl)

    def get_any(self, section: str, key: str) -> Any | None:
        self._check(section)
        return self._read_any(section, key)

    def set(self, section: str, key: str, value: Any) -> None:
        self._check(section)
        self._write(section, key, value)
