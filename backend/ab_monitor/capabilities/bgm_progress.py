"""Identity, catalog and transport boundary for Bangumi progress sync."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class BgmProgressNetwork(Protocol):
    async def request(self, method: str, url: str, *, headers: dict[str, str], data: dict[str, str] | None = None,
                      timeout: float, follow_redirects: bool = False) -> httpx.Response: ...


@dataclass(frozen=True, slots=True)
class BgmProgressCapabilities:
    preferences: Callable[[str], dict[str, Any]]
    catalog_item: Callable[[int], dict[str, Any] | None]
    network: BgmProgressNetwork


class BgmProgressRuntime(Protocol):
    @property
    def bgm_progress(self) -> BgmProgressCapabilities: ...
