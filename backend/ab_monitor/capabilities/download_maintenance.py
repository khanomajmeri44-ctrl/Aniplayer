from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorage
from ..uploads.ports import ManualUploadCache
from .configuration import ConfigurationRead
from .episode_queue import QueueRepository


class DownloadStateRepository(Protocol):
    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None: ...
    def set_cache(self, namespace: str, key: str, value: Any, *, ts: float | None = None) -> None: ...


class TorrentInventory(Protocol):
    def torrents(self) -> list[dict[str, Any]]: ...


class DuplicateQb(TorrentInventory, Protocol):
    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]: ...
    def delete(self, torrent_hash: str, delete_files: bool = False) -> None: ...


class SeededQb(DuplicateQb, Protocol):
    def endpoint(self) -> str: ...
    def pause(self, torrent_hash: str) -> None: ...
    def resume(self, torrent_hash: str) -> None: ...
    def recheck(self, torrent_hash: str) -> None: ...


class SeededPaths(Protocol):
    @property
    def downloads_host(self) -> Path: ...
    @property
    def transcode_dir(self) -> Path: ...
    @property
    def ffmpeg_path(self) -> str: ...
    @property
    def ffprobe_path(self) -> str: ...
    def host_path(self, container_path: str) -> Path | None: ...


@dataclass(frozen=True, slots=True)
class DuplicateCapabilities:
    configuration: ConfigurationRead
    qb: DuplicateQb
    extract_episode: Callable[[str], int | float | None]
    default_downloader_path: Callable[[], str] = lambda: ""
    subscription_records: Callable[[], tuple[list[dict[str, Any]], list[dict[str, Any]]]] = lambda: ([], [])
    host_path: Callable[[str], Path | None] | None = None


@dataclass(frozen=True, slots=True)
class SeededCapabilities:
    configuration: ConfigurationRead
    qb: SeededQb
    paths: SeededPaths
    upload_records: ManualUploadCache
    storage: MediaStorage = MEDIA_STORAGE_GUARD


class DuplicateRepository(QueueRepository, Protocol):
    def renew_lease(self, key: str, owner: str, seconds: float) -> bool: ...


class DuplicateRuntime(Protocol):
    @property
    def repository(self) -> DuplicateRepository: ...
    @property
    def duplicate_episodes(self) -> DuplicateCapabilities: ...


class SeededRuntime(Protocol):
    @property
    def repository(self) -> DownloadStateRepository: ...
    @property
    def seeded_media(self) -> SeededCapabilities: ...
