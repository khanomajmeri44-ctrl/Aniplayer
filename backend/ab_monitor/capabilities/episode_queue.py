from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .cache import CacheReadWrite
from .configuration import ConfigurationRead


class QueueQb(Protocol):
    def torrents(self) -> list[dict[str, Any]]: ...
    def top_priority(self, torrent_hash: str) -> None: ...


class QueueRepository(Protocol):
    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool: ...
    def release_lease(self, key: str, owner: str) -> None: ...
    def set_cache(self, namespace: str, key: str, value: Any, *, ts: float | None = None) -> None: ...
    def record_audit(self, request_id: str, actor_id: str | None, action: str, resource: str, details: dict[str, Any]) -> None: ...


@dataclass(frozen=True, slots=True)
class EpisodeQueueCapabilities:
    configuration: ConfigurationRead
    cache: CacheReadWrite
    qb: QueueQb


class EpisodeQueueRuntime(Protocol):
    @property
    def episode_queue(self) -> EpisodeQueueCapabilities: ...
    @property
    def repository(self) -> QueueRepository: ...
