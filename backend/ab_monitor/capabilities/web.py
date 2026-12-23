"""Capabilities owned by authenticated Web flows, independent of Monitor."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..config import AppConfig
from ..images import ImageAssetService
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorage
from ..outbound_proxy import AsyncPurposeClient, ProxyEndpoint
from ..playback.bonus import Bonus
from ..playback.hardware_runtime import HardwareRuntime
from ..playback.thumbnails import PlaybackThumbnailService
from ..services.qb_queue_policy import QbQueuePolicyService
from ..uploads.execution import UploadExecutionService
from .agent import AgentRuntime, CatalogSource
from .bgm_progress import BgmProgressCapabilities
from .configuration import ConfigurationWrite
from .credits import CreditsCapabilities
from .playback import DanmakuCapabilities
from .qr_login import QrLoginCapabilities


@dataclass(frozen=True, slots=True)
class WebAuthCapabilities:
    COOKIE_NAME: str
    GUEST_DEVICE_COOKIE: str
    SESSION_SECONDS: int
    verify_session: Callable[[str | None], dict[str, Any] | None]
    has_permission: Callable[[dict[str, Any], str], bool]
    is_admin: Callable[[dict[str, Any]], bool]
    public_state: Callable[[dict[str, Any] | None], dict[str, Any]]
    make_session: Callable[[dict[str, Any]], str]
    session_cookie: Callable[[str], str]
    clear_cookie: Callable[[], str]
    has_users: Callable[[], bool]
    create_first_user: Callable[[str, str], dict[str, Any]]
    authenticate: Callable[[str, str], dict[str, Any]]
    bump_session_epoch: Callable[[str], None]
    safe_user: Callable[[dict[str, Any] | None], dict[str, Any] | None]
    delete_user: Callable[[str, str], dict[str, Any]]
    list_users: Callable[[], list[dict[str, Any]]]
    user_by_id: Callable[[str], dict[str, Any] | None]
    user_email_taken: Callable[[str, str], bool]
    set_user_email: Callable[[str, str], str]
    clear_user_email: Callable[[str], None]
    set_user_email_push: Callable[[str, bool], bool]
    user_by_email: Callable[[str], dict[str, Any] | None]
    create_user: Callable[[str, str, list[str], float], dict[str, Any]]
    make_guest_session: Callable[[str], str]
    guest_device_cookie: Callable[[str], str]
    resolve_guest_device: Callable[[str | None], str]
    guest_access_enabled: Callable[[], bool]
    set_guest_access: Callable[[bool], bool]
    guest_user: Callable[[str], dict[str, Any]]


    def user_by_name(self, username: str) -> dict[str, Any] | None:
        row = next((user for user in self.list_users()
                    if str(user.get("username") or "").lower() == str(username).lower()), None)
        return self.user_by_id(str(row["id"])) if row is not None else None


@dataclass(frozen=True, slots=True)
class WebCatalogCapabilities:
    source: CatalogSource
    revision: Callable[[], float]
    annotate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    remove_personal_follow_state: Callable[[str], None]


@dataclass(frozen=True, slots=True)
class DownloadStatusCapabilities:
    torrents: Callable[[], list[dict[str, Any]]]
    files: Callable[[str], list[dict[str, Any]]]
    entries: Callable[[dict[str, Any], list[dict[str, Any]]], list[dict[str, Any]]]
    aggregate: Callable[[list[dict[str, Any]]], dict[str, Any]]
    same_episode: Callable[[object, object], bool]
    save_path_matches: Callable[[object, object], bool]
    display_numbering: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class BonusAccess:
    entries: Callable[[int, Path | None], list[Bonus]]
    remaining: Callable[[dict[str, Any]], int | None]
    record: Callable[[dict[str, Any], int], None]
    activity: Callable[[], AbstractContextManager[None]]


@dataclass(frozen=True, slots=True)
class WebPlaybackCapabilities:
    video: Callable[[int, float, int, str], dict[str, Any]]
    candidates: Callable[[dict[str, Any], float, str], list[dict[str, Any]]]
    trusted_path: Callable[[Path], bool]
    cached_cover: Callable[[str], str | None]
    episodes: Callable[[int], list[dict[str, Any]]]
    fonts: Callable[[], list[dict[str, Any]]]
    static_dir: Callable[[], Path]
    ffmpeg_path: Callable[[], str]
    storage: MediaStorage = MEDIA_STORAGE_GUARD
    bonus: BonusAccess | None = None


@dataclass(frozen=True, slots=True)
class WebNotificationCapabilities:
    list: Callable[[dict[str, Any]], dict[str, Any]]
    read: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class WebPushCapabilities:
    config: Callable[[], dict[str, Any]]
    save_config: Callable[[dict[str, Any]], dict[str, Any]]
    registration: Callable[[str], dict[str, Any] | None]
    register: Callable[[str, str, str], dict[str, Any]]
    unregister: Callable[[str], None]


class WebNetwork(Protocol):
    def client(self, purpose: str, *, timeout: float = 20, follow_redirects: bool = False,
               max_response_bytes: int = 8 * 1024 * 1024, reuse_connections: bool = False) -> AsyncPurposeClient: ...
    def proxy(self, purpose: str) -> ProxyEndpoint | None: ...


class WebRuntime(AgentRuntime, Protocol):
    hardware: HardwareRuntime | None
    qb_queue_policy: QbQueuePolicyService
    thumbnails: PlaybackThumbnailService
    @property
    def upload_execution(self) -> UploadExecutionService: ...
    @property
    def config(self) -> AppConfig: ...
    @property
    def web_auth(self) -> WebAuthCapabilities: ...
    @property
    def web_catalog(self) -> WebCatalogCapabilities: ...
    @property
    def download_status(self) -> DownloadStatusCapabilities: ...
    @property
    def web_playback(self) -> WebPlaybackCapabilities: ...
    @property
    def images(self) -> ImageAssetService: ...
    @property
    def notifications(self) -> WebNotificationCapabilities: ...
    @property
    def web_push(self) -> WebPushCapabilities: ...
    @property
    def web_network(self) -> WebNetwork: ...
    @property
    def configuration(self) -> ConfigurationWrite: ...
    @property
    def danmaku(self) -> DanmakuCapabilities: ...
    @property
    def credits(self) -> CreditsCapabilities: ...
    @property
    def qr_login(self) -> QrLoginCapabilities: ...
    @property
    def bgm_progress(self) -> BgmProgressCapabilities: ...
    @property
    def refresh_clients(self) -> Callable[[], None]: ...
    @property
    def refresh_proxy(self) -> Callable[[], None]: ...
    @property
    def compatibility_url(self) -> str: ...
    def compatibility_ready(self) -> bool: ...
    def close(self) -> None: ...
