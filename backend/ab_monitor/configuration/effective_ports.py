from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol


class EffectiveRuntimeSettings(Protocol):
    downloads_host: Path
    static_dir: Path
    transcode_dir: Path
    qb_url: str
    qb_username: str
    qb_password: str
    bgm_api: str
    downloader_path: str
    outbound_proxy: str | None
    ai_proxy: str | None
    proxy_config_provider: Callable[[], dict[str, Any]]
    path_aliases: dict[str, str]


class EffectiveSettingsStore(Protocol):
    def private_payload(self) -> dict[str, Any]: ...
    def public_payload(self) -> dict[str, Any]: ...
    def update_from_payload(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class StatusCacheRead(Protocol):
    def get_any(self, namespace: str, key: str) -> Any: ...


class ConfigurationFileFacts(Protocol):
    def journal_counts(self) -> tuple[int, int]: ...
