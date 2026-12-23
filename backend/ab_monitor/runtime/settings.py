"""Composition state added without changing historical Settings dataclass fields."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from ..configuration.environment import EnvironmentRead, Settings, SystemEnvironment
from ..rules.paths import DownloadMounts


class RuntimeSettings(Settings):
    _runtime_proxy_provider: Callable[[], dict[str, Any]]
    qb_endpoint_configured_in_environment: bool = True
    media_download_mounts_provider: Callable[[], DownloadMounts] | None = None

    @property
    def media_download_mounts(self) -> DownloadMounts:
        provider = self.media_download_mounts_provider
        return provider() if provider is not None else {}

    @property
    def proxy_config_provider(self) -> Callable[[], dict[str, Any]]:
        return self._runtime_proxy_provider

    @proxy_config_provider.setter
    def proxy_config_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._runtime_proxy_provider = provider

    @classmethod
    def from_env(cls, *, environment: EnvironmentRead | None = None) -> RuntimeSettings:
        source = environment if environment is not None else SystemEnvironment()
        settings = cast(RuntimeSettings, super().from_env(environment=source))
        settings.qb_endpoint_configured_in_environment = bool(source.get("AB_MONITOR_QB_URL"))
        return settings
