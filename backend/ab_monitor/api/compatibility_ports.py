"""Fixed transport bindings; no old-core object, mutable settings or reflective provider."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.web import WebAuthCapabilities
from ..catalog.snapshot import CatalogSnapshotService
from ..configuration.effective import EffectiveConfigurationService
from ..downloads.execution import DownloadExecutionService
from ..notifications.follows import UserFollowService
from ..playback.fonts import FontCatalogService
from ..playback.opensubtitles import OpenSubtitlesService
from ..playback.sources import PlaybackSourcesService
from ..playback.subtitles import SubtitleService
from ..playback.transcode_clients import TranscodePlaybackService
from ..playback.transcode_store import TranscodeSessionStore
from ..subscriptions.browse import SubscriptionBrowseService
from ..subscriptions.service import SubscriptionService
from ..uploads.execution import UploadExecutionService
from ..uploads.planning import UploadPlanningService


class UserUpdate(Protocol):
    def __call__(
        self,
        user_id: str,
        *,
        permissions: Any = None,
        enabled: bool | None = None,
        password: str | None = None,
        actor_id: str = "",
        daily_traffic_limit_gb: Any = None,
    ) -> dict[str, Any]: ...


class SubscribeSubmission(Protocol):
    def __call__(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]: ...


class FinalizeSubmission(Protocol):
    def __call__(
        self,
        torrent_hashes: list[str],
        user: dict[str, Any],
        title: str,
        *,
        save_path: str = "",
        reannounce: bool = False,
        start_thread: bool = False,
        expected_tasks: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class VideoMetadata(Protocol):
    def __call__(
        self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str,
        *, selected_video: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class CompatibilityJobs:
    list_owned: Callable[[dict[str, Any]], dict[str, Any]]
    apply_action: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    submit_subscription: SubscribeSubmission
    submit_finalization: FinalizeSubmission


@dataclass(frozen=True, slots=True)
class TrafficAccounting:
    remaining: Callable[[dict[str, Any]], int | None]
    record: Callable[[dict[str, Any], int], None]


def _no_user_subtitle_style(_user_id: str) -> dict[str, Any] | None:
    return None


@dataclass(frozen=True, slots=True)
class CompatibilityCapabilities:
    web_auth: WebAuthCapabilities
    update_user: UserUpdate
    traffic: TrafficAccounting
    configuration: EffectiveConfigurationService
    catalog: CatalogSnapshotService
    follows: UserFollowService
    browse: SubscriptionBrowseService
    subscriptions: SubscriptionService
    downloads: DownloadExecutionService
    planning: UploadPlanningService
    uploads: UploadExecutionService
    sources: PlaybackSourcesService
    video_meta: VideoMetadata
    subtitles: SubtitleService
    opensubtitles: OpenSubtitlesService
    fonts: FontCatalogService
    transcodes: TranscodePlaybackService
    transcode_store: TranscodeSessionStore
    jobs: CompatibilityJobs
    static_root: Callable[[], Path]
    private_paths: Callable[[], tuple[str, ...]]
    user_subtitle_style: Callable[[str], dict[str, Any] | None] = _no_user_subtitle_style
