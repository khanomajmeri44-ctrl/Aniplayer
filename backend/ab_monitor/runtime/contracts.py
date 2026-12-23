"""Declared runtime capabilities; no legacy module or Monitor handles."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ..acoustic import AcousticService
from ..aisubs import AiSubtitleService
from ..capabilities.agent import (
    AccountManagement,
    AgentDownloadCapabilities,
    AgentIdentity,
    AgentResearchCapabilities,
    SourceSelectionCapabilities,
    SubscriptionCapabilities,
)
from ..capabilities.bgm_progress import BgmProgressCapabilities
from ..capabilities.cache import MetadataCache
from ..capabilities.configuration import (
    AgentSettingsCapabilities,
    AIAdministrationCapabilities,
    ConfigurationWrite,
)
from ..capabilities.credits import CreditsCapabilities
from ..capabilities.download_maintenance import DuplicateCapabilities, SeededCapabilities
from ..capabilities.episode_queue import EpisodeQueueCapabilities
from ..capabilities.maintenance import JobExecution, WorkerMaintenanceCapabilities
from ..capabilities.media import MediaCatalogCapabilities
from ..capabilities.metadata import TmdbCapabilities
from ..capabilities.netdisk import PikPakCapabilities, QuarkCapabilities
from ..capabilities.playback import DanmakuCapabilities
from ..capabilities.qr_login import QrLoginCapabilities
from ..capabilities.transcodes import TranscodeCapabilities
from ..capabilities.web import (
    DownloadStatusCapabilities,
    WebAuthCapabilities,
    WebCatalogCapabilities,
    WebNetwork,
    WebNotificationCapabilities,
    WebPlaybackCapabilities,
    WebPushCapabilities,
)
from ..catalog.build import CatalogBuildService
from ..catalog.episode_mapping import EpisodeMappingService
from ..catalog.matching import SubjectMatchingService
from ..catalog.projection import CatalogProjectionService
from ..catalog.seeds import CatalogSeedService
from ..catalog.snapshot import CatalogSnapshotService
from ..config import AppConfig
from ..downloads.execution import DownloadExecutionService
from ..downloads.history import ReplacementHistoryService
from ..hardsub import HardsubService
from ..images import ImageAssetService
from ..jobs.ports import JobCapabilities
from ..playback.embedded import EmbeddedMediaService
from ..playback.fonts import FontCatalogService
from ..playback.hardware_runtime import HardwareRuntime
from ..playback.opensubtitles import OpenSubtitlesService
from ..playback.probe import MediaProbeService
from ..playback.quality_jobs import QualityAnalysisJobs
from ..playback.sources import PlaybackSourcesService
from ..playback.subtitles import SubtitleService
from ..playback.thumbnails import PlaybackThumbnailService
from ..playback.transcode_clients import TranscodePlaybackService
from ..repositories.state import StateRepository
from ..services.media_library import MediaLibraryService
from ..services.qb_queue_policy import QbQueuePolicyService
from ..services.transcodes import (
    TranscodeSupervisor,
)
from ..subscriptions.browse import SubscriptionBrowseService
from ..subscriptions.engine import SubscriptionEngine
from ..subscriptions.queue import SmartFollowQueueService
from ..subscriptions.selection import SubscriptionSelectionService
from ..subscriptions.service import SubscriptionService
from ..subscriptions.store import SqliteSubscriptionStore
from ..uploads.conflicts import UploadConflictService
from ..uploads.execution import UploadExecutionService
from ..uploads.finalization import UploadFinalizationService
from ..uploads.installation import UploadInstallationService
from ..uploads.planning import UploadPlanningService


@dataclass(slots=True)
class Runtime:
    config: AppConfig
    repository: StateRepository
    web_auth: WebAuthCapabilities = field(kw_only=True)
    web_catalog: WebCatalogCapabilities = field(kw_only=True)
    catalog_snapshot: CatalogSnapshotService = field(kw_only=True)
    catalog_matching: SubjectMatchingService = field(kw_only=True)
    catalog_seed: CatalogSeedService = field(kw_only=True)
    catalog_projection: CatalogProjectionService = field(kw_only=True)
    episode_mapping: EpisodeMappingService = field(kw_only=True)
    catalog_builder: CatalogBuildService = field(kw_only=True)
    replacement_records: ReplacementHistoryService = field(kw_only=True)
    upload_installation: UploadInstallationService = field(kw_only=True)
    upload_finalization: UploadFinalizationService = field(kw_only=True)
    upload_planning: UploadPlanningService = field(kw_only=True)
    playback_sources: PlaybackSourcesService = field(kw_only=True)
    media_probe: MediaProbeService = field(kw_only=True)
    font_catalog: FontCatalogService = field(kw_only=True)
    thumbnails: PlaybackThumbnailService = field(kw_only=True)
    embedded_media: EmbeddedMediaService = field(kw_only=True)
    subtitles: SubtitleService = field(kw_only=True)
    opensubtitles: OpenSubtitlesService = field(kw_only=True)
    upload_execution: UploadExecutionService = field(kw_only=True)
    upload_conflicts: UploadConflictService = field(kw_only=True)
    follow_queue: SmartFollowQueueService = field(kw_only=True)
    subscription_selection: SubscriptionSelectionService = field(kw_only=True)
    subscription_browse: SubscriptionBrowseService = field(kw_only=True)
    subscription_service: SubscriptionService = field(kw_only=True)
    subscription_engine: SubscriptionEngine = field(kw_only=True)
    download_service: DownloadExecutionService = field(kw_only=True)
    subscription_store: SqliteSubscriptionStore = field(kw_only=True)
    download_status: DownloadStatusCapabilities = field(kw_only=True)
    web_playback: WebPlaybackCapabilities = field(kw_only=True)
    notifications: WebNotificationCapabilities = field(kw_only=True)
    web_push: WebPushCapabilities = field(kw_only=True)
    web_network: WebNetwork = field(kw_only=True)
    images_provider: Callable[[], ImageAssetService] = field(kw_only=True)
    research: AgentResearchCapabilities = field(kw_only=True)
    subscriptions: SubscriptionCapabilities = field(kw_only=True)
    downloads: AgentDownloadCapabilities = field(kw_only=True)
    accounts: AccountManagement | None = field(kw_only=True)
    identity: AgentIdentity | None = field(kw_only=True)
    cache: MetadataCache = field(kw_only=True)
    source_rules: SourceSelectionCapabilities = field(kw_only=True)
    configuration: ConfigurationWrite = field(kw_only=True)
    ai_admin: AIAdministrationCapabilities = field(kw_only=True)
    maintenance: WorkerMaintenanceCapabilities = field(kw_only=True)
    job_execution: JobExecution = field(kw_only=True)
    media_catalog: MediaCatalogCapabilities = field(kw_only=True)
    episode_queue: EpisodeQueueCapabilities = field(kw_only=True)
    tmdb: TmdbCapabilities = field(kw_only=True)
    quark: QuarkCapabilities = field(kw_only=True)
    pikpak: PikPakCapabilities = field(kw_only=True)
    danmaku: DanmakuCapabilities = field(kw_only=True)
    credits: CreditsCapabilities = field(kw_only=True)
    transcodes: TranscodeCapabilities = field(kw_only=True)
    transcode_playback: TranscodePlaybackService = field(kw_only=True)
    qr_login: QrLoginCapabilities = field(kw_only=True)
    bgm_progress: BgmProgressCapabilities = field(kw_only=True)
    refresh_proxy: Callable[[], None] = field(kw_only=True)
    refresh_clients: Callable[[], None] = field(kw_only=True)
    qb_queue_policy: QbQueuePolicyService = field(kw_only=True)
    duplicate_episodes: DuplicateCapabilities = field(kw_only=True)
    seeded_media: SeededCapabilities = field(kw_only=True)
    transcode_supervisor: TranscodeSupervisor | None = None
    media_library: MediaLibraryService | None = None
    jobs: JobCapabilities | None = None
    quality_jobs: QualityAnalysisJobs | None = None
    hardware: HardwareRuntime | None = None
    ai_subtitles: AiSubtitleService | None = None
    hardsub: HardsubService | None = None
    acoustic: AcousticService | None = None
    settings_admin: AgentSettingsCapabilities | None = None

    _close: Callable[[], None] = field(kw_only=True)
    _compatibility_url: Callable[[], str] = field(kw_only=True)
    _compatibility_ready: Callable[[], bool] = field(kw_only=True)

    @property
    def compatibility_url(self) -> str:
        return self._compatibility_url()

    def compatibility_ready(self) -> bool:
        return self._compatibility_ready()


    @property
    def images(self) -> ImageAssetService:
        return self.images_provider()

    def close(self) -> None:
        self._close()
