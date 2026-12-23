"""Explicit legacy bindings. Consumers receive ports, never the old Monitor."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.request import Request

import httpx

from ..capabilities.metadata import ResponseBody
from ..outbound_proxy import AsyncPurposeClient, ProxyEndpoint, build_purpose_opener, proxy_for


@dataclass(frozen=True, slots=True)
class ProxyConfigurationView:
    proxy_config_provider: Callable[[], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class LegacyWebNetworkAdapter:
    config: Callable[[], dict[str, Any]]

    def client(self, purpose: str, *, timeout: float = 20, follow_redirects: bool = False,
               max_response_bytes: int = 8 * 1024 * 1024, reuse_connections: bool = False) -> AsyncPurposeClient:
        return AsyncPurposeClient(ProxyConfigurationView(self.config), purpose, timeout=timeout,
                                  follow_redirects=follow_redirects, max_response_bytes=max_response_bytes, reuse_connections=reuse_connections)

    def proxy(self, purpose: str) -> ProxyEndpoint | None:
        return proxy_for(ProxyConfigurationView(self.config), purpose)


@dataclass(frozen=True, slots=True)
class LegacyMediaMetadataAdapter:
    search: Callable[..., dict[str, Any] | None]
    detail: Callable[[int, bool], dict[str, Any] | None]
    episode_rows: Callable[..., list[dict[str, Any]]]
    related: Callable[[int], list[dict[str, Any]]] | None = None
    cached_related: Callable[[int], list[dict[str, Any]] | None] | None = None

    def search_subject(
        self, query: str, force_refresh: bool = False, types: list[int] | None = None
    ) -> dict[str, Any] | None:
        return self.search(query, force_refresh, types)

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.detail(subject_id, force_refresh)

    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.episode_rows(subject_id, True) if force_refresh else self.episode_rows(subject_id)

    def related_subjects(self, subject_id: int) -> list[dict[str, Any]]:
        return self.related(subject_id) if self.related is not None else []

    def cached_related_subjects(self, subject_id: int) -> list[dict[str, Any]] | None:
        return self.cached_related(subject_id) if self.cached_related is not None else None



@dataclass(frozen=True, slots=True)
class LegacyMediaRootAdapter:
    host: Callable[[], Path]
    downloader: Callable[[], str]
    ready: Callable[[], bool]
    apply_root: Callable[[str, str, bool], None]

    def host_path(self) -> Path:
        return self.host()

    def downloader_path(self) -> str:
        return self.downloader()

    def ab_sync_ready(self) -> bool:
        return self.ready()

    def apply(self, host: str, downloader: str, *, sync_external: bool) -> None:
        self.apply_root(host, downloader, sync_external)


@dataclass(frozen=True, slots=True)
class LegacyStatusRefreshAdapter:
    interval: Callable[[], int]
    mark_started: Callable[[], bool | None]
    execute: Callable[[], None]
    last_error: Callable[[], str | None]
    cancel_started: Callable[[], None] = lambda: None

    def interval_seconds(self) -> int:
        return self.interval()

    def begin(self) -> bool | None:
        return self.mark_started()

    def run(self) -> None:
        self.execute()

    def error(self) -> str | None:
        return self.last_error()

    def abandon(self) -> None:
        self.cancel_started()


@dataclass(frozen=True, slots=True)
class LegacyCatalogAdapter:
    read: Callable[[bool, bool], dict[str, Any]]

    def snapshot(self, refresh_now: bool = False, force_refresh: bool = False) -> dict[str, Any]:
        return self.read(refresh_now, force_refresh)


@dataclass(frozen=True, slots=True)
class LegacyAccountManagementAdapter:
    users: Callable[[], list[dict[str, Any]]]
    update: Callable[[str, list[str] | None, bool | None, str], dict[str, Any]]

    def list_users(self) -> list[dict[str, Any]]:
        return self.users()

    def update_user(self, user_id: str, *, permissions: list[str] | None = None, enabled: bool | None = None,
                    actor_id: str = "") -> dict[str, Any]:
        return self.update(user_id, permissions, enabled, actor_id)


@dataclass(frozen=True, slots=True)
class LegacyAgentIdentityAdapter:
    user: Callable[[str], dict[str, Any] | None]
    admin: Callable[[dict[str, Any]], bool]
    permissions: Callable[[dict[str, Any]], list[str]]
    allowed: Callable[[dict[str, Any], str], bool]

    def user_by_id(self, user_id: str) -> dict[str, Any] | None:
        return self.user(user_id)

    def is_admin(self, user: dict[str, Any]) -> bool:
        return self.admin(user)

    def effective_permissions(self, user: dict[str, Any]) -> list[str]:
        return self.permissions(user)

    def has_permission(self, user: dict[str, Any], permission: str) -> bool:
        return self.allowed(user, permission)


@dataclass(frozen=True, slots=True)
class LegacyNetworkAdapter:
    configuration: ProxyConfigurationView
    read_timeout: Callable[[], float]
    refresh: Callable[[], None]

    @property
    def timeout_seconds(self) -> float:
        return float(self.read_timeout())

    def open(self, request: Request, *, purpose: str, timeout: float) -> AbstractContextManager[ResponseBody]:
        self.refresh()
        return cast(AbstractContextManager[ResponseBody], build_purpose_opener(self.configuration, purpose).open(request, timeout=timeout))


@dataclass(frozen=True, slots=True)
class LegacyQueueAdapter:
    read_torrents: Callable[[], list[dict[str, Any]]]
    prioritize: Callable[[str], None]

    def torrents(self) -> list[dict[str, Any]]:
        return self.read_torrents()

    def top_priority(self, torrent_hash: str) -> None:
        self.prioritize(torrent_hash)


@dataclass(frozen=True, slots=True)
class LegacyConfigurationAdapter:
    read: Callable[[], dict[str, Any]]
    patch: Callable[[dict[str, Any]], object]

    def private_payload(self) -> dict[str, Any]:
        return self.read()

    def patch_services(self, values: dict[str, Any]) -> object:
        return self.patch(values)


@dataclass(frozen=True, slots=True)
class LegacyDuplicateAdapter:
    read_torrents: Callable[[], list[dict[str, Any]]]
    read_files: Callable[[str], list[dict[str, Any]]]
    delete_torrent: Callable[[str, bool], None]

    def torrents(self) -> list[dict[str, Any]]:
        return self.read_torrents()

    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self.read_files(torrent_hash)

    def delete(self, torrent_hash: str, delete_files: bool = False) -> None:
        self.delete_torrent(torrent_hash, delete_files)


@dataclass(frozen=True, slots=True)
class LegacySeededAdapter(LegacyDuplicateAdapter):
    pause_torrent: Callable[[str], None]
    resume_torrent: Callable[[str], None]
    recheck_torrent: Callable[[str], None]
    qb_url: Callable[[], str]

    def endpoint(self) -> str:
        return self.qb_url()

    def pause(self, torrent_hash: str) -> None:
        self.pause_torrent(torrent_hash)

    def resume(self, torrent_hash: str) -> None:
        self.resume_torrent(torrent_hash)

    def recheck(self, torrent_hash: str) -> None:
        self.recheck_torrent(torrent_hash)


@dataclass(frozen=True, slots=True)
class LegacySeededPaths:
    download_root: Callable[[], Path]
    transcode_root: Callable[[], Path]
    ffmpeg: Callable[[], str]
    ffprobe: Callable[[], str]
    map_container: Callable[[str], Path | None]

    @property
    def downloads_host(self) -> Path:
        return self.download_root()

    @property
    def transcode_dir(self) -> Path:
        return self.transcode_root()

    @property
    def ffmpeg_path(self) -> str:
        return self.ffmpeg()

    @property
    def ffprobe_path(self) -> str:
        return self.ffprobe()

    def host_path(self, container_path: str) -> Path | None:
        return self.map_container(container_path)


@dataclass(frozen=True, slots=True)
class LegacyCreditsSource:
    read_characters: Callable[[int, bool], list[dict[str, Any]]]
    read_staff: Callable[[int, bool], list[dict[str, Any]]]
    read_person: Callable[[int, bool], dict[str, Any] | None]
    read_person_subjects: Callable[[int, bool], list[dict[str, Any]]]
    read_person_characters: Callable[[int, bool], list[dict[str, Any]]]
    read_subject: Callable[[int, bool], dict[str, Any] | None]

    def characters(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.read_characters(subject_id, force_refresh)

    def subject_persons(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.read_staff(subject_id, force_refresh)

    def person(self, person_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.read_person(person_id, force_refresh)

    def person_subjects(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.read_person_subjects(person_id, force_refresh)

    def person_characters(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.read_person_characters(person_id, force_refresh)

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.read_subject(subject_id, force_refresh)


@dataclass(frozen=True, slots=True)
class LegacyCoverSource:
    read_cover: Callable[[str, bool], str | None]
    fetch_cover: Callable[[str], bool]

    def cached_cover_url(self, remote: str, fetch_missing: bool = False) -> str | None:
        return self.read_cover(remote, fetch_missing)

    def prefetch_cover(self, remote: str) -> bool:
        return self.fetch_cover(remote)


@dataclass(frozen=True, slots=True)
class LegacyBgmProgressNetwork:
    create_client: Callable[[float, bool], AsyncPurposeClient]

    async def request(self, method: str, url: str, *, headers: dict[str, str], data: dict[str, str] | None = None,
                      timeout: float, follow_redirects: bool = False) -> httpx.Response:
        async with self.create_client(timeout, follow_redirects) as client:
            return cast(httpx.Response, await client.request(method, url, headers=headers, data=data))


@dataclass(frozen=True, slots=True)
class LegacyModelAdapter:
    model: str
    base_url: str
    _available: Callable[[], bool]
    _json: Callable[..., dict[str, Any]]
    _tools: Callable[..., dict[str, Any]]
    _stream: Callable[..., dict[str, Any]]
    _parse: Callable[[str], dict[str, Any]]

    def available(self) -> bool:
        return self._available()

    def supports_native_search(self) -> bool:
        from .model_client import base_url_supports_native_search

        return base_url_supports_native_search(self.base_url)

    def chat_json(self, messages: list[dict[str, Any]], max_tokens: int = 900, *,
                  enable_search: bool = False, require_search: bool = False,
                  enable_thinking: bool = False) -> dict[str, Any]:
        if require_search:
            try:
                return self._json(
                    messages,
                    max_tokens=max_tokens,
                    enable_search=enable_search,
                    require_search=True,
                    enable_thinking=enable_thinking,
                )
            except TypeError:
                pass
        return self._json(messages, max_tokens=max_tokens, enable_search=enable_search, enable_thinking=enable_thinking)

    def chat_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                   max_tokens: int = 1400, *, enable_thinking: bool = False) -> dict[str, Any]:
        return self._tools(messages, tools, max_tokens=max_tokens, enable_thinking=enable_thinking)

    def chat_tools_stream(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                          max_tokens: int = 1400, *, enable_thinking: bool = False,
                          on_delta: Callable[[str], None] | None = None) -> dict[str, Any]:
        return self._stream(messages, tools, max_tokens=max_tokens, enable_thinking=enable_thinking, on_delta=on_delta)

    def parse_json_content(self, content: str) -> dict[str, Any]:
        return self._parse(content)
