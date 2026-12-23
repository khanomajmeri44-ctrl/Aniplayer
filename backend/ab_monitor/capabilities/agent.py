"""Explicit research, subscription and download capabilities for Agent tools."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..jobs.ports import JobCapabilities
from ..repositories.state import StateRepository
from .cache import MetadataCache
from .configuration import AgentSettingsCapabilities, ConfigurationRead
from .netdisk import PikPakCapabilities, QuarkCapabilities

if TYPE_CHECKING:
    from ..services.media_library import MediaLibraryService


class AgentModel(Protocol):
    @property
    def model(self) -> str: ...
    def available(self) -> bool: ...
    def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900, *, enable_search: bool = False,
                  enable_thinking: bool = False) -> dict[str, Any]: ...
    def chat_tools(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                   max_tokens: int = 1400, *, enable_thinking: bool = False) -> dict[str, Any]: ...
    def parse_json_content(self, content: str) -> dict[str, Any]: ...


class CatalogSource(Protocol):
    def snapshot(self, refresh_now: bool = False, force_refresh: bool = False) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class AgentMetadataCapabilities:
    search_subject: Callable[[str], dict[str, Any] | None]
    subject: Callable[[int, bool], dict[str, Any] | None]
    related_subjects: Callable[[int], list[dict[str, Any]]]
    calendar: Callable[[], list[dict[str, Any]]]
    search_subjects_by_tag: Callable[[str, list[str], int | None, int | None], dict[str, Any] | None]
    search_persons: Callable[[str], dict[str, Any] | None]
    person_subjects: Callable[[int], list[dict[str, Any]]]
    search_mikan: Callable[[str], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class AgentCoverCapabilities:
    prefetch: Callable[[str], bool]
    image_path: Callable[[str], Path]
    ffmpeg_path: Callable[[], str]
    cached_url: Callable[[str], str]


@dataclass(frozen=True, slots=True)
class AgentResearchCapabilities:
    metadata: AgentMetadataCapabilities
    catalog: CatalogSource
    model: Callable[[], AgentModel]
    public_proxy: Callable[[], str | None]
    covers: AgentCoverCapabilities
    model_trace: Callable[[], str]


@dataclass(frozen=True, slots=True)
class SourceSelectionCapabilities:
    rejections: Callable[[dict[str, Any], str, list[str]], list[str]] | None
    quality: Callable[[dict[str, Any]], float] | None
    span: Callable[[str], tuple[int, int] | None] | None
    special: Callable[[str], int | float | None] | None
    label: Callable[[str], str | None] | None
    episode: Callable[[str], int | float | None] | None


class AgentIdentity(Protocol):
    def user_by_id(self, user_id: str) -> dict[str, Any] | None: ...
    def is_admin(self, user: dict[str, Any]) -> bool: ...
    def effective_permissions(self, user: dict[str, Any]) -> list[str]: ...
    def has_permission(self, user: dict[str, Any], permission: str) -> bool: ...


class RecordFollow(Protocol):
    def __call__(self, user: dict[str, Any], mikan_id: object, title: str = "", *, source_job_id: str | None = None,
                 overwrite: bool = True) -> None: ...


@dataclass(frozen=True, slots=True)
class SubscriptionCapabilities:
    requirements: Callable[[], str]
    filters: Callable[[], list[str]]
    record_follow: RecordFollow
    user_follow_payload: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None


class RetryDownload(Protocol):
    def __call__(self, bangumi_id: int, episode: int | float, *, source_url: str | None = None, source_hash: str | None = None,
                 dry_run: bool = False) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class AgentTrialOperations:
    add_url: Callable[[str, str, str], object]
    add_torrent: Callable[[bytes, str, str, str], object]
    clear_tag: Callable[[str], object]
    match_save_path: Callable[[object, str], bool]


@dataclass(frozen=True, slots=True)
class AgentDownloadOperations:
    torrents: Callable[[], list[dict[str, Any]]]
    resume: Callable[[str], object]
    pause: Callable[[str], object]
    top_priority: Callable[[str], object]
    add_url: Callable[[str, str], object]
    add_torrent_bytes: Callable[[bytes, str, str], object]
    delete: Callable[[str, bool], object]
    torrent_files: Callable[[str], list[dict[str, Any]]]
    set_file_priority: Callable[[str, int, int], object]
    trial: AgentTrialOperations | None = None


@dataclass(frozen=True, slots=True)
class AgentDownloadCapabilities:
    qb: AgentDownloadOperations
    retry: RetryDownload
    download_root: Callable[[], str]
    safe_segment: Callable[[str], str]


class AccountManagement(Protocol):
    def list_users(self) -> list[dict[str, Any]]: ...
    def update_user(self, user_id: str, *, permissions: list[str] | None = None, enabled: bool | None = None,
                    actor_id: str = "") -> dict[str, Any]: ...


class ExternalFollowRepository(Protocol):
    def ensure_agent_external_follow(self, owner_id: str, proposal_id: str, title: str, original_title: str,
                                     bangumi_subject_id: int | None) -> tuple[dict[str, Any], bool]: ...


class AgentActionRuntime(Protocol):
    @property
    def subscriptions(self) -> SubscriptionCapabilities: ...
    @property
    def downloads(self) -> AgentDownloadCapabilities: ...
    @property
    def jobs(self) -> JobCapabilities | None: ...


class AgentToolRuntime(AgentActionRuntime, Protocol):
    @property
    def research(self) -> AgentResearchCapabilities: ...
    @property
    def accounts(self) -> AccountManagement | None: ...
    @property
    def repository(self) -> StateRepository: ...
    @property
    def media_library(self) -> MediaLibraryService | None: ...
    @property
    def settings_admin(self) -> AgentSettingsCapabilities | None: ...


class AgentRuntime(AgentToolRuntime, Protocol):
    @property
    def cache(self) -> MetadataCache: ...
    @property
    def configuration(self) -> ConfigurationRead: ...
    @property
    def source_rules(self) -> SourceSelectionCapabilities: ...
    @property
    def identity(self) -> AgentIdentity | None: ...
    @property
    def quark(self) -> QuarkCapabilities: ...
    @property
    def pikpak(self) -> PikPakCapabilities: ...
