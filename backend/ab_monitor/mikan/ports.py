from __future__ import annotations

import datetime as dt
import time
from contextlib import AbstractContextManager
from typing import Any, Protocol
from urllib.request import Request

from ..capabilities.cache import MetadataCache
from ..capabilities.metadata import ResponseBody


class MikanCache(MetadataCache, Protocol):
    def get_entry(self, section: str, key: str) -> dict[str, Any] | None: ...


class MikanConfiguration(Protocol):
    @property
    def retries(self) -> int: ...
    @property
    def retry_delay_seconds(self) -> float: ...
    @property
    def request_timeout_seconds(self) -> float: ...
    @property
    def cache_ttl_seconds(self) -> int: ...


class MikanTransport(Protocol):
    def open(self, request: Request, *, timeout: float) -> AbstractContextManager[ResponseBody]: ...


class MikanMetadata(Protocol):
    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None: ...


class MikanCovers(Protocol):
    def cached_cover_url(self, url: str | None, fetch_missing: bool = False) -> str | None: ...
    def prefetch_cover(self, url: str | None) -> bool: ...


class Clock(Protocol):
    def time(self) -> float: ...
    def iso(self) -> str: ...


class SystemClock:
    def time(self) -> float:
        return time.time()

    def iso(self) -> str:
        return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")
