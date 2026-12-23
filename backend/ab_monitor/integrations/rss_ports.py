from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol
from urllib.request import Request

from ..capabilities.metadata import ResponseBody


class RssConfiguration(Protocol):
    @property
    def cache_ttl_seconds(self) -> int: ...
    @property
    def bgm_retries(self) -> int: ...
    @property
    def bgm_retry_delay_seconds(self) -> float: ...
    @property
    def bgm_timeout_seconds(self) -> float: ...


class RssTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> AbstractContextManager[ResponseBody]: ...

    def open_public(self, request: Request, *, timeout: float,
                    pin_target: Callable[[str], tuple[str, str]]) -> AbstractContextManager[ResponseBody]: ...


class Clock(Protocol):
    def monotonic(self) -> float: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()
