from __future__ import annotations

from typing import Any, Protocol


class SubscriptionFeed(Protocol):
    def __call__(
        self, url: str, *, force_refresh: bool = False, purpose: str | None = None
    ) -> list[dict[str, Any]]: ...


class InitialDownloads(Protocol):
    def __call__(self, sources: list[dict[str, Any]], save_path: str, *, dry_run: bool = False) -> dict[str, Any]: ...


class WaitingResponse(Protocol):
    def __call__(
        self,
        detail: dict[str, Any],
        requirements: str,
        filters: list[str],
        candidates: list[dict[str, Any]],
        dry_run: bool,
        reason: str,
        *,
        parse_errors: list[str] | None = None,
        queue_if_waiting: bool = True,
    ) -> dict[str, Any]: ...


class SubscriptionRefresh(Protocol):
    def __call__(self, *, force_refresh: bool = False) -> Any: ...
