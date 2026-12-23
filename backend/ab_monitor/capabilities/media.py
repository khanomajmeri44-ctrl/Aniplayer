"""Ports consumed by catalog scanning and media metadata matching."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..jobs.ports import JobCapabilities
from ..repositories.state import StateRepository
from .cache import MetadataCache
from .configuration import ConfigurationRead
from .metadata import TmdbCapabilities


class MediaMetadataSource(Protocol):
    def search_subject(
        self, query: str, force_refresh: bool = False, types: list[int] | None = None
    ) -> dict[str, Any] | None: ...
    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None: ...
    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]: ...
    def related_subjects(self, subject_id: int) -> list[dict[str, Any]]: ...
    def cached_related_subjects(self, subject_id: int) -> list[dict[str, Any]] | None: ...


class MediaModel(Protocol):
    def available(self) -> bool: ...
    def chat_json(self, messages: list[dict[str, Any]], max_tokens: int = 900) -> dict[str, Any]: ...


class MediaRootControl(Protocol):
    def host_path(self) -> Path: ...
    def downloader_path(self) -> str: ...
    def ab_sync_ready(self) -> bool: ...
    def apply(self, host: str, downloader: str, *, sync_external: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class MediaCatalogCapabilities:
    roots: MediaRootControl
    bangumi: MediaMetadataSource
    cache: MetadataCache
    configuration: ConfigurationRead
    model: Callable[[], MediaModel]
    video_metadata: Callable[[Path], dict[str, Any]]
    ffmpeg_path: Callable[[], str]
    static_dir: Callable[[], Path]
    provider_identity: Callable[[dict[str, Any]], dict[str, Any]]


class MediaRuntime(Protocol):
    @property
    def repository(self) -> StateRepository: ...
    @property
    def jobs(self) -> JobCapabilities | None: ...
    @property
    def media_catalog(self) -> MediaCatalogCapabilities: ...
    @property
    def tmdb(self) -> TmdbCapabilities: ...
