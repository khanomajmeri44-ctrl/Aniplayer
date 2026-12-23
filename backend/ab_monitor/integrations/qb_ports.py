from __future__ import annotations

import time
from typing import Any, Protocol


class QbConfiguration(Protocol):
    @property
    def qb_url(self) -> str: ...


class QbCredentialConfiguration(Protocol):
    @property
    def qb_username(self) -> str: ...
    @property
    def qb_password(self) -> str: ...


class QbCredentials(Protocol):
    def read(self) -> tuple[str, str]: ...


class QbSavePaths(Protocol):
    def resolve(self, value: str | None) -> str | None: ...


class QbTransport(Protocol):
    def open(self, request: Any, *, timeout: float) -> Any: ...


class Clock(Protocol):
    def time(self) -> float: ...


class SystemClock:
    def time(self) -> float:
        return time.time()
