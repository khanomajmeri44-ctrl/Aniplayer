"""Provider bundle: refresh publishes one complete set of modern clients."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..capabilities.external import ExecutionControl
from ..configuration.environment import Settings
from ..images import ImageAssetService, MikanRequestGate
from ..integrations.qb import QbClient, QbCredentialsFile
from ..integrations.qb_paths import QbPathAliases
from ..integrations.rss import RssClient
from ..metadata import BangumiMetadataService
from ..mikan.service import MikanCatalogService
from ..outbound_proxy import build_purpose_opener, proxy_for
from ..persistence.cache import SqliteCacheAdapter


@dataclass(frozen=True, slots=True)
class ProviderConfiguration:
    settings: Settings

    @property
    def api_base(self) -> str:
        return self.settings.bgm_api

    @property
    def retries(self) -> int:
        return self.settings.bgm_retries

    @property
    def retry_delay_seconds(self) -> float:
        return self.settings.bgm_retry_delay_seconds

    @property
    def cache_ttl_seconds(self) -> int:
        return self.settings.cache_ttl_seconds

    @property
    def fetch_episode_detail(self) -> bool:
        return self.settings.fetch_episode_detail

    @property
    def static_dir(self) -> Path:
        return self.settings.static_dir

    @property
    def request_timeout_seconds(self) -> float:
        return int(self.settings.bgm_timeout_seconds)

    @property
    def mikan_images_proxied(self) -> bool:
        return proxy_for(self.settings, 'mikan') is not None


@dataclass(frozen=True, slots=True)
class PurposeNetwork:
    settings: Settings
    opener: Any

    @property
    def timeout_seconds(self) -> float:
        return float(self.settings.bgm_timeout_seconds)

    def open(self, request: Any, *, purpose: str, timeout: float) -> Any:
        return self.opener.open(request, timeout=timeout)


@dataclass(frozen=True, slots=True)
class DynamicImageTransport:
    opener_provider: Callable[[], Any]

    def open(self, request: Any, *, timeout: float) -> Any:
        return self.opener_provider().open(request, timeout=timeout)


@dataclass(frozen=True, slots=True)
class ClientBundle:
    metadata: BangumiMetadataService
    catalog: MikanCatalogService
    covers: ImageAssetService
    rss: RssClient
    qb: QbClient
    gate: MikanRequestGate
    mikan_transport: Any


def new_qb(settings: Settings, execution: ExecutionControl) -> QbClient:
    return QbClient(configuration=settings, credentials=QbCredentialsFile(settings),
                    save_paths=QbPathAliases(settings, execution=execution), execution=execution)


def build_clients(settings: Settings, cache: SqliteCacheAdapter, execution: ExecutionControl) -> ClientBundle:
    configuration = ProviderConfiguration(settings)
    metadata = BangumiMetadataService(cache=cache, configuration=configuration,
        network=PurposeNetwork(settings, build_purpose_opener(settings, 'bangumi')), execution=execution)
    transport = build_purpose_opener(settings, 'mikan')
    direct_transport = build_purpose_opener(settings, 'general')
    gate = MikanRequestGate(execution=execution)
    covers = ImageAssetService(configuration=configuration, transport=transport,
                               gate_provider=lambda: gate, execution=execution)
    mikan = MikanCatalogService(configuration=configuration, cache=cache, transport=transport,
                               direct_transport=direct_transport,
                               metadata=metadata, images=covers, gate=gate, execution=execution)
    rss = RssClient(configuration=settings, cache=cache,
        transport=direct_transport,
        purpose_transport=lambda purpose: build_purpose_opener(settings, purpose), execution=execution)
    return ClientBundle(metadata, mikan, covers, rss, new_qb(settings, execution), gate, transport)
