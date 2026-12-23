from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class IdentityClock(Protocol):
    def time(self) -> float: ...
    def now_iso(self) -> str: ...
    def today(self) -> dt.date: ...


@dataclass(frozen=True, slots=True)
class IdentityClockCallbacks:
    timestamp: Callable[[], float]
    iso: Callable[[], str]
    date: Callable[[], dt.date]

    def time(self) -> float:
        return self.timestamp()

    def now_iso(self) -> str:
        return self.iso()

    def today(self) -> dt.date:
        return self.date()


class AuthStorage(Protocol):
    def read(self) -> Any: ...
    def write(self, value: dict[str, Any]) -> None: ...


class AuthRepository(Protocol):
    def load_auth(self) -> dict[str, Any] | None: ...
    def save_auth(self, value: dict[str, Any]) -> None: ...
    def get_preferences(self, user_id: str) -> dict[str, Any]: ...
    def patch_preferences(self, user_id: str, patch: dict[str, Any]) -> dict[str, Any]: ...
