#!/usr/bin/env python3
"""AutoBangumi/qBittorrent/Bangumi.tv monitor.

The status dashboard is read-mostly: it never writes AutoBangumi data. The
optional manual upload endpoint writes only into qB/AB known download paths,
then asks qBittorrent to recheck and resume the matching task.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import datetime as dt
import email.utils
import errno
import gzip
import hashlib
import hmac
import html
import http.cookiejar
import http.server
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable

try:
    from ab_monitor.api import compatibility_handler as _compatibility_handler
    from ab_monitor.api import http_rules as _http_rules
    from ab_monitor.api.compatibility_ports import CompatibilityCapabilities as _CompatibilityCapabilities, CompatibilityJobs as _CompatibilityJobs, TrafficAccounting as _TrafficAccounting
    from ab_monitor.playback.presentation import PlaybackPresentationService as _PlaybackPresentationService
except ModuleNotFoundError:
    from backend.ab_monitor.api import compatibility_handler as _compatibility_handler
    from backend.ab_monitor.api import http_rules as _http_rules
    from backend.ab_monitor.api.compatibility_ports import CompatibilityCapabilities as _CompatibilityCapabilities, CompatibilityJobs as _CompatibilityJobs, TrafficAccounting as _TrafficAccounting
    from backend.ab_monitor.playback.presentation import PlaybackPresentationService as _PlaybackPresentationService

# Keep the legacy standalone entry usable without PYTHONPATH=backend.
try:
    from ab_monitor.outbound_proxy import CONFIG_KEY, ExplicitProxyHandler, build_outbound_opener, build_purpose_opener, default_config, invalidate_proxy_config_cache, normalize_host, proxy_for, validate_config
except ModuleNotFoundError:
    from backend.ab_monitor.outbound_proxy import CONFIG_KEY, ExplicitProxyHandler, build_outbound_opener, build_purpose_opener, default_config, normalize_host, proxy_for, validate_config

# Bangumi 元数据/检索域已独立(backend/ab_monitor/metadata); 旧核心经
# BangumiClient 兼容门面借用新服务, 新域不反向导入本文件。
try:
    from ab_monitor.capabilities.external import EXTERNAL_EXECUTION_CHECK, EXTERNAL_EXECUTION_COMMIT
    from ab_monitor.metadata import CREDITS_TTL_SECONDS, PERSON_TTL_SECONDS, BangumiMetadataService
except ModuleNotFoundError:
    from backend.ab_monitor.capabilities.external import EXTERNAL_EXECUTION_CHECK, EXTERNAL_EXECUTION_COMMIT
    from backend.ab_monitor.metadata import CREDITS_TTL_SECONDS, PERSON_TTL_SECONDS, BangumiMetadataService

# 图片资源与磁盘缓存规则域已独立(backend/ab_monitor/images); 旧核心经
# MikanClient 兼容门面借用新服务并与 HTML 请求共用同一节流门, 新域不
# 反向导入本文件。
try:
    from ab_monitor.images import (
        MIKAN_MIN_REQUEST_INTERVAL as _IMAGES_MIN_REQUEST_INTERVAL,
        MikanRequestGate,
        cache_ext_for,
    )
    from ab_monitor.images import ImageAssetService as _ImageAssetService
except ModuleNotFoundError:
    from backend.ab_monitor.images import (
        MIKAN_MIN_REQUEST_INTERVAL as _IMAGES_MIN_REQUEST_INTERVAL,
        MikanRequestGate,
        cache_ext_for,
    )
    from backend.ab_monitor.images import ImageAssetService as _ImageAssetService

try:
    from ab_monitor.mikan import parsing as _mikan_parsing
    from ab_monitor.mikan.service import MikanCatalogService as _MikanCatalogService
except ModuleNotFoundError:
    from backend.ab_monitor.mikan import parsing as _mikan_parsing
    from backend.ab_monitor.mikan.service import MikanCatalogService as _MikanCatalogService

try:
    from ab_monitor.rules import episodes as _rules_episodes, sources as _rules_sources, paths as _rules_paths, installments as _rules_installments
except ModuleNotFoundError:
    from backend.ab_monitor.rules import episodes as _rules_episodes, sources as _rules_sources, paths as _rules_paths, installments as _rules_installments

try:
    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.configuration.service import AppSettingsStore as _ConfigurationStore
    from ab_monitor.notifications import assembly as _notification_assembly, rules as _notification_rules
    from ab_monitor.notifications.service import NotificationService as _NotificationService
    from ab_monitor.persistence import clock as _persistence_clock
    import ab_monitor.catalog.matching as _catalog_matching
    import ab_monitor.catalog.seeds as _catalog_seeds
    import ab_monitor.catalog.build as _catalog_build
    import ab_monitor.catalog.scanning as _catalog_scanning
    import ab_monitor.catalog.projection as _catalog_projection
    import ab_monitor.catalog.episode_mapping as _catalog_mapping
    import ab_monitor.downloads.history as _replacement_records
    import ab_monitor.downloads.execution as _download_execution
    import ab_monitor.uploads.installation as _upload_installation
    import ab_monitor.uploads.finalization as _upload_finalization
    import ab_monitor.uploads.execution as _upload_execution
    from ab_monitor.playback.sources import PlaybackSourcesService as _PlaybackSourcesService
    from ab_monitor.playback.subtitles import SubtitleService as _SubtitleService
    from ab_monitor.playback.opensubtitles import OpenSubtitlesService as _OpenSubtitlesService
    from ab_monitor.playback import transcode_store as _transcode_store
    from ab_monitor.playback.transcoding import TranscodeConfiguration as _TranscodeConfiguration, TranscodeInputs as _TranscodeInputs, TranscodeService as _TranscodeService
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService as _TranscodePlaybackService
    from ab_monitor.playback.subtitle_providers import OpenSubtitlesProvider as _OpenSubtitlesProvider
    from ab_monitor.playback.probe import MediaProbeService as _MediaProbeService
    from ab_monitor.playback.fonts import FontCatalogService as _FontCatalogService
    from ab_monitor.playback.embedded import EmbeddedMediaService as _EmbeddedMediaService, EmbeddedMediaConfiguration as _EmbeddedMediaConfiguration
    from ab_monitor.playback import embedded_rules as _embedded_rules
    from ab_monitor.playback import transcode_rules as _transcode_rules
    from ab_monitor.playback import font_rules as _font_rules
    from ab_monitor.playback import rules as _playback_rules
    from ab_monitor.uploads.conflicts import UploadConflictService as _UploadConflictService
    from ab_monitor.jobs.store import CacheJobStore as _CacheJobStore
    from ab_monitor.jobs.service import BackgroundJobService as _BackgroundJobService
    from ab_monitor.jobs.legacy_bridge import MonitorJobsBridgeMixin as _MonitorJobsBridgeMixin
    from ab_monitor.jobs.legacy_execution import LegacyJobExecutionAdapter as _LegacyJobExecutionAdapter, LegacyExecutionCallbacks as _LegacyExecutionCallbacks
    import ab_monitor.subscriptions.browse as _follow_browse
    import ab_monitor.subscriptions.queue as _follow_queue
    import ab_monitor.subscriptions.selection as _follow_selection
    import ab_monitor.subscriptions.service as _subscription_service
    from ab_monitor.catalog.snapshot import CatalogSnapshotService as _CatalogSnapshotService
    from ab_monitor.catalog.storage import FileSnapshotStore as _FileSnapshotStore
    from ab_monitor.configuration import assembly as _configuration_assembly
    from ab_monitor.configuration import effective as _configuration_effective
    from ab_monitor.configuration import environment as _configuration_environment
    from ab_monitor.configuration import defaults as _configuration_defaults
    from ab_monitor.configuration import service as _configuration_service
    from ab_monitor.configuration import secrets as _configuration_secrets
    from ab_monitor.identity.service import AuthStore as _IdentityAuthStore
    from ab_monitor.identity.ports import IdentityClockCallbacks as _IdentityClockCallbacks
    from ab_monitor.identity import policy as _identity_policy
    from ab_monitor.persistence import files as _durable_files
    from ab_monitor.integrations.model_client import OpenAICompatClient as _ModelProviderClient, DEFAULT_AI_BASE_URL as _PROVIDER_AI_BASE_URL, DEFAULT_AI_MODEL as _PROVIDER_AI_MODEL
    from ab_monitor.integrations.model_ports import ModelRoutesCallbacks as _ModelRoutesCallbacks
    from ab_monitor.integrations import model_trace as _model_trace
    from ab_monitor.integrations.rss import RssClient as _RssProviderClient
    from ab_monitor.rules import xml as _rules_xml
    from ab_monitor.integrations.qb import QbClient as _QbProviderClient, QbCredentialsFile as _QbProviderCredentials
    from ab_monitor.integrations import qb_paths as _qb_provider_paths
except ModuleNotFoundError:
    from backend.ab_monitor.capabilities.external import ContextExternalExecution
    from backend.ab_monitor.configuration.service import AppSettingsStore as _ConfigurationStore
    from backend.ab_monitor.notifications import assembly as _notification_assembly, rules as _notification_rules
    from backend.ab_monitor.notifications.service import NotificationService as _NotificationService
    from backend.ab_monitor.persistence import clock as _persistence_clock
    import backend.ab_monitor.catalog.matching as _catalog_matching
    import backend.ab_monitor.catalog.seeds as _catalog_seeds
    import backend.ab_monitor.catalog.build as _catalog_build
    import backend.ab_monitor.catalog.scanning as _catalog_scanning
    import backend.ab_monitor.catalog.projection as _catalog_projection
    import backend.ab_monitor.catalog.episode_mapping as _catalog_mapping
    import backend.ab_monitor.downloads.history as _replacement_records
    import backend.ab_monitor.downloads.execution as _download_execution
    import backend.ab_monitor.uploads.installation as _upload_installation
    import backend.ab_monitor.uploads.finalization as _upload_finalization
    import backend.ab_monitor.uploads.execution as _upload_execution
    from backend.ab_monitor.playback.sources import PlaybackSourcesService as _PlaybackSourcesService
    from backend.ab_monitor.playback.subtitles import SubtitleService as _SubtitleService
    from backend.ab_monitor.playback.opensubtitles import OpenSubtitlesService as _OpenSubtitlesService
    from backend.ab_monitor.playback import transcode_store as _transcode_store
    from backend.ab_monitor.playback.transcoding import TranscodeConfiguration as _TranscodeConfiguration, TranscodeInputs as _TranscodeInputs, TranscodeService as _TranscodeService
    from backend.ab_monitor.playback.transcode_clients import TranscodePlaybackService as _TranscodePlaybackService
    from backend.ab_monitor.playback.subtitle_providers import OpenSubtitlesProvider as _OpenSubtitlesProvider
    from backend.ab_monitor.playback.probe import MediaProbeService as _MediaProbeService
    from backend.ab_monitor.playback.fonts import FontCatalogService as _FontCatalogService
    from backend.ab_monitor.playback.embedded import EmbeddedMediaService as _EmbeddedMediaService, EmbeddedMediaConfiguration as _EmbeddedMediaConfiguration
    from backend.ab_monitor.playback import embedded_rules as _embedded_rules
    from backend.ab_monitor.playback import transcode_rules as _transcode_rules
    from backend.ab_monitor.playback import font_rules as _font_rules
    from backend.ab_monitor.playback import rules as _playback_rules
    from backend.ab_monitor.uploads.conflicts import UploadConflictService as _UploadConflictService
    from backend.ab_monitor.jobs.store import CacheJobStore as _CacheJobStore
    from backend.ab_monitor.jobs.service import BackgroundJobService as _BackgroundJobService
    from backend.ab_monitor.jobs.legacy_bridge import MonitorJobsBridgeMixin as _MonitorJobsBridgeMixin
    from backend.ab_monitor.jobs.legacy_execution import LegacyJobExecutionAdapter as _LegacyJobExecutionAdapter, LegacyExecutionCallbacks as _LegacyExecutionCallbacks
    import backend.ab_monitor.subscriptions.browse as _follow_browse
    import backend.ab_monitor.subscriptions.queue as _follow_queue
    import backend.ab_monitor.subscriptions.selection as _follow_selection
    import backend.ab_monitor.subscriptions.service as _subscription_service
    from backend.ab_monitor.catalog.snapshot import CatalogSnapshotService as _CatalogSnapshotService
    from backend.ab_monitor.catalog.storage import FileSnapshotStore as _FileSnapshotStore
    from backend.ab_monitor.configuration import assembly as _configuration_assembly
    from backend.ab_monitor.configuration import effective as _configuration_effective
    from backend.ab_monitor.configuration import environment as _configuration_environment
    from backend.ab_monitor.configuration import defaults as _configuration_defaults
    from backend.ab_monitor.configuration import service as _configuration_service
    from backend.ab_monitor.configuration import secrets as _configuration_secrets
    from backend.ab_monitor.identity.service import AuthStore as _IdentityAuthStore
    from backend.ab_monitor.identity.ports import IdentityClockCallbacks as _IdentityClockCallbacks
    from backend.ab_monitor.identity import policy as _identity_policy
    from backend.ab_monitor.persistence import files as _durable_files
    from backend.ab_monitor.integrations.model_client import OpenAICompatClient as _ModelProviderClient, DEFAULT_AI_BASE_URL as _PROVIDER_AI_BASE_URL, DEFAULT_AI_MODEL as _PROVIDER_AI_MODEL
    from backend.ab_monitor.integrations.model_ports import ModelRoutesCallbacks as _ModelRoutesCallbacks
    from backend.ab_monitor.integrations import model_trace as _model_trace
    from backend.ab_monitor.integrations.rss import RssClient as _RssProviderClient
    from backend.ab_monitor.rules import xml as _rules_xml
    from backend.ab_monitor.integrations.qb import QbClient as _QbProviderClient, QbCredentialsFile as _QbProviderCredentials
    from backend.ab_monitor.integrations import qb_paths as _qb_provider_paths

# The standalone core accepts explicit execution checks from modern adapters.
# Context-local propagation keeps concurrent jobs isolated and avoids changing
# every mature read-client signature. No job lifecycle rules live here.
_DOMAIN_CHECK: ContextVar[Callable[[], None] | None] = ContextVar("legacy_domain_check", default=None)
_DOMAIN_COMMIT: ContextVar[Callable[[], None] | None] = ContextVar("legacy_domain_commit", default=None)


def _check_domain_execution() -> None:
    check = _DOMAIN_CHECK.get()
    if check is not None:
        check()


def _domain_retry_wait(seconds: float) -> None:
    if _DOMAIN_CHECK.get() is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        _check_domain_execution()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))


def _begin_domain_commit() -> None:
    _check_domain_execution()
    begin = _DOMAIN_COMMIT.get()
    if begin is not None:
        begin()


@contextmanager
def _domain_execution_scope(check: Callable[[], None] | None, begin: Callable[[], None] | None = None) -> Iterator[None]:
    check_binding = _DOMAIN_CHECK.set(check) if check is not None else None
    commit_binding = _DOMAIN_COMMIT.set(begin) if begin is not None else None
    try:
        _check_domain_execution()
        yield
    finally:
        if commit_binding is not None:
            _DOMAIN_COMMIT.reset(commit_binding)
        if check_binding is not None:
            _DOMAIN_CHECK.reset(check_binding)


# Compatibility exports; storage protection is owned by the independent module.
try:
    from ab_monitor.media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageGuard, MediaStorageHang
except ModuleNotFoundError:
    from backend.ab_monitor.media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageGuard, MediaStorageHang


try:
    from ab_monitor.uploads import rules as _upload_rules
    from ab_monitor.uploads.planning import UploadPlanningService as _UploadPlanningService
except ModuleNotFoundError:
    from backend.ab_monitor.uploads import rules as _upload_rules
    from backend.ab_monitor.uploads.planning import UploadPlanningService as _UploadPlanningService


APP_VERSION = "0.1.1"
VIDEO_EXTENSIONS = _catalog_build.VIDEO_EXTENSIONS
SUB_EXTENSIONS = _upload_rules.SUB_EXTENSIONS
FONT_EXTENSIONS = _font_rules.FONT_EXTENSIONS
FONT_ARCHIVE_EXTENSIONS = _font_rules.FONT_ARCHIVE_EXTENSIONS
HIGH_FIDELITY_TEXT_SUBTITLE_CODECS = _embedded_rules.HIGH_FIDELITY_TEXT_SUBTITLE_CODECS
IMAGE_SUBTITLE_CODECS = _embedded_rules.IMAGE_SUBTITLE_CODECS
INVALID_SUBTITLE_CODECS = _embedded_rules.INVALID_SUBTITLE_CODECS
FONT_ATTACHMENT_CODECS = _embedded_rules.FONT_ATTACHMENT_CODECS
MAX_EMBEDDED_FONT_COUNT = _embedded_rules.MAX_EMBEDDED_FONT_COUNT
MAX_EMBEDDED_FONT_BYTES = _embedded_rules.MAX_EMBEDDED_FONT_BYTES
MAX_EMBEDDED_FONT_TOTAL_BYTES = _embedded_rules.MAX_EMBEDDED_FONT_TOTAL_BYTES
SYSTEM_FONT_DIRS = _font_rules.SYSTEM_FONT_DIRS
USER_AGENT = "AniPlayer/0.1 (AutoBangumi status dashboard)"
OPENSUBTITLES_API_BASE = _configuration_defaults.OPENSUBTITLES_API_BASE
QB_ALIAS_DIRNAME = _rules_paths.QB_ALIAS_DIRNAME
MIKAN_BASE_URL = "https://mikanani.me"
MIKAN_DAY_MAP = {
    "Sun": 0,
    "Sat": 6,
    "Fri": 5,
    "Thu": 4,
    "Wed": 3,
    "Tue": 2,
    "Mon": 1,
    "Mov": 7,
    "OVA": 8,
}
MIKAN_DAY_LABELS = {
    "Sun": "Sun 星期日",
    "Sat": "Sat 星期六",
    "Fri": "Fri 星期五",
    "Thu": "Thu 星期四",
    "Wed": "Wed 星期三",
    "Tue": "Tue 星期二",
    "Mon": "Mon 星期一",
    "Mov": "Mov 剧场版",
    "OVA": "OVA OVA",
}
MIKAN_DETAIL_TTL = 24 * 60 * 60
MIKAN_SEARCH_TTL = 30 * 60
MIKAN_MIN_REQUEST_INTERVAL = _IMAGES_MIN_REQUEST_INTERVAL
DEFAULT_MAGNET_TRACKERS = _rules_sources.DEFAULT_MAGNET_TRACKERS
INITIAL_FOLLOW_DOWNLOAD_LIMIT = _follow_selection.INITIAL_FOLLOW_DOWNLOAD_LIMIT
DEFAULT_FOLLOW_REQUIREMENTS = _configuration_defaults.DEFAULT_FOLLOW_REQUIREMENTS
PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS = _configuration_defaults.PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS
LEGACY_DEFAULT_FOLLOW_REQUIREMENTS = _configuration_defaults.LEGACY_DEFAULT_FOLLOW_REQUIREMENTS
DEFAULT_AI_BASE_URL = _PROVIDER_AI_BASE_URL
DEFAULT_AI_MODEL = _PROVIDER_AI_MODEL
# 历史版默认资源站三件套: 存量设置恰好等于它时自动升级为最新默认站列表。
DEFAULT_RESOURCE_SITES_LEGACY = _configuration_defaults.DEFAULT_RESOURCE_SITES_LEGACY

# 本线程最近一次实际成功返回的 AI 模型名(备用切换后即备用模型)。
# 线程隔离: 工具并行走子线程, 不会污染主循环记录的值。
_AI_MODEL_TRACE = _model_trace.MODEL_TRACE


def _record_model_trace(model: str) -> None:
    _model_trace.record_model_trace(model)


def current_model_trace() -> str:
    return _model_trace.current_model_trace()

# 一键快速自动追番的内置默认提示词; 设置里的自定义值留空时使用。
# 自定义提示词会整体替换对应环节, 服务端硬规则初筛与 JSON 契约校验不受影响。
DEFAULT_AI_FOLLOW_GROUP_PROMPT = _follow_selection.DEFAULT_AI_FOLLOW_GROUP_PROMPT
DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT = _subscription_service.DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT


def now_iso() -> str:
    return _persistence_clock.now_iso()


def today() -> dt.date:
    return dt.datetime.now().date()


def parse_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_iso_timestamp(value: str | None) -> float | None:
    return _persistence_clock.parse_iso_timestamp(value)


def env_int(name: str, default: int, min_value: int | None = None, max_value: int | None = None) -> int:
    return _configuration_environment.env_int(name, default, min_value, max_value)


def env_float(name: str, default: float, min_value: float | None = None, max_value: float | None = None) -> float:
    return _configuration_environment.env_float(name, default, min_value, max_value)


def unique_temp_path(path: Path, suffix: str='.tmp') -> Path:
    return _durable_files.unique_temp_path(path, suffix)


def fsync_directory(path: Path) -> None:
    return _durable_files.fsync_directory(path)


def fsync_file(path: Path) -> None:
    return _durable_files.fsync_file(path)


def atomic_write_json(path: Path, value: Any, mode: int | None=None) -> None:
    return _durable_files.atomic_write_json(path, value, mode)


_INTERNAL_PATH_PREFIXES: list[str] = []


def register_internal_path(value: Any) -> None:
    """Register a server-side path prefix to be scrubbed from error payloads."""
    text = str(value or "").strip()
    if len(text) >= 4 and text not in _INTERNAL_PATH_PREFIXES:
        _INTERNAL_PATH_PREFIXES.append(text)
        _INTERNAL_PATH_PREFIXES.sort(key=len, reverse=True)


def scrub_internal_payload(value: Any) -> Any:
    return _http_rules.scrub_internal_payload(value, tuple(_INTERNAL_PATH_PREFIXES))


def parse_untrusted_xml(data: Any) -> 'ET.Element':
    return _rules_xml.parse_untrusted_xml(data)


json_response = _compatibility_handler.json_response


text_response = _compatibility_handler.text_response


Settings = _configuration_environment.Settings


class JsonCache:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {
            "subjects": {},
            "episodes": {},
            "search": {},
            "rss": {},
            "mikan_calendar": {},
            "mikan_detail": {},
            "mikan_search": {},
            "replacement_history": {},
            "manual_uploads": {},
            "user_follows": {},
            "video_meta": {},
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                value = json.load(f)
            if isinstance(value, dict):
                self.data.update(value)
        except Exception:
            pass

    def save(self) -> None:
        with self.lock:
            atomic_write_json(self.path, self.data)

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        entry = self.data.get(section, {}).get(key)
        if not isinstance(entry, dict):
            return None
        age = time.time() - float(entry.get("ts", 0))
        if age < -300 or age > ttl:
            return None
        return entry.get("value")

    def get_any(self, section: str, key: str) -> Any | None:
        entry = self.data.get(section, {}).get(key)
        if not isinstance(entry, dict):
            return None
        return entry.get("value")

    def get_entry(self, section: str, key: str) -> dict[str, Any] | None:
        entry = self.data.get(section, {}).get(key)
        if not isinstance(entry, dict):
            return None
        return copy.deepcopy(entry)

    def set(self, section: str, key: str, value: Any) -> None:
        with self.lock:
            self.data.setdefault(section, {})[key] = {"ts": time.time(), "value": value}
            atomic_write_json(self.path, self.data)

    def update(self, section: str, key: str, mutator) -> Any:
        with self.lock:
            section_data = self.data.setdefault(section, {})
            entry = section_data.get(key)
            current = entry.get("value") if isinstance(entry, dict) else None
            updated = mutator(copy.deepcopy(current))
            section_data[key] = {"ts": time.time(), "value": updated}
            atomic_write_json(self.path, self.data)
            return copy.deepcopy(updated)


PERMISSION_GROUPS = _identity_policy.PERMISSION_GROUPS
PERMISSION_TREE = _identity_policy.PERMISSION_TREE
_TREE_LEAVES = _identity_policy._TREE_LEAVES
ALL_PERMISSIONS = _identity_policy.ALL_PERMISSIONS
DEFAULT_USER_PERMISSIONS = _identity_policy.DEFAULT_USER_PERMISSIONS


def _tree_leaves(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _identity_policy._tree_leaves(nodes)


def redact_server_details(payload: dict[str, Any]) -> dict[str, Any]:
    return _http_rules.redact_server_details(payload)


class AuthStore(_IdentityAuthStore):
    def __init__(self, path: Path):
        super().__init__(path, clock=_IdentityClockCallbacks(time.time, now_iso, today))


def _openlist_admin_password_file(settings_path: Path) -> Path:
    return _configuration_secrets._openlist_admin_password_file(settings_path)


def write_openlist_admin_password(settings_path: Path, value: str) -> None:
    return _configuration_secrets.write_openlist_admin_password(settings_path, value)


def read_openlist_admin_password(settings_path: Path) -> str:
    return _configuration_secrets.read_openlist_admin_password(settings_path)


def delete_openlist_admin_password(settings_path: Path) -> None:
    return _configuration_secrets.delete_openlist_admin_password(settings_path)


def migrate_openlist_admin_password(data: dict[str, Any], settings_path: Path) -> None:
    return _configuration_secrets.migrate_openlist_admin_password(data, settings_path)


class AppSettingsStore(_ConfigurationStore):
    def __init__(self, path: Path):
        super().__init__(path)


class _BangumiFacadeConfiguration:
    """旧 Settings 到新服务配置端口的边界适配; 属性在调用时动态读取。"""

    def __init__(self, client: "BangumiClient") -> None:
        self._client = client

    @property
    def api_base(self) -> str:
        return self._client.settings.bgm_api

    @property
    def retries(self) -> int:
        return self._client.settings.bgm_retries

    @property
    def retry_delay_seconds(self) -> float:
        return self._client.settings.bgm_retry_delay_seconds

    @property
    def cache_ttl_seconds(self) -> int:
        return self._client.settings.cache_ttl_seconds

    @property
    def fetch_episode_detail(self) -> bool:
        return bool(self._client.settings.fetch_episode_detail)


class _BangumiFacadeNetwork:
    """旧 opener 到新服务网络端口的边界适配; 调用时读取 client.opener。"""

    def __init__(self, client: "BangumiClient") -> None:
        self._client = client

    @property
    def timeout_seconds(self) -> float:
        return float(self._client.settings.bgm_timeout_seconds)

    def open(self, request: Any, *, purpose: str, timeout: float) -> Any:
        return self._client.opener.open(request, timeout=timeout)


class _BangumiFacadeExecution:
    """执行控制端口: 优先旧域检查 contextvar, 未设置时回看现代外部检查。"""

    def checkpoint(self) -> None:
        if _DOMAIN_CHECK.get() is not None:
            _check_domain_execution()
            return
        modern = EXTERNAL_EXECUTION_CHECK.get()
        if modern is not None:
            modern()

    def wait(self, seconds: float) -> None:
        if _DOMAIN_CHECK.get() is None and EXTERNAL_EXECUTION_CHECK.get() is None:
            time.sleep(seconds)
            return
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    def commit(self, callback: Callable[[], None]) -> None:
        self.checkpoint()
        commit = EXTERNAL_EXECUTION_COMMIT.get()
        if commit is not None:
            commit(callback)
        else:
            # Standalone compatibility callers have cooperative checks but no
            # modern job generation to fence. They must still check pre-write.
            callback()


class BangumiClient:
    """兼容门面: Bangumi 元数据/检索的实现与规则已迁入 ab_monitor.metadata。

    本类只保留旧入口(构造签名、settings/cache/opener 属性与原方法名), 全部
    委托 self.service。现代运行时一律经 monitor.bgm.service 持有新服务;
    新代码不得调用门面方法(架构门禁拦截 .bgm.* 除 .bgm.service 外的访问)。
    """

    CREDITS_TTL_SECONDS = CREDITS_TTL_SECONDS
    PERSON_TTL_SECONDS = PERSON_TTL_SECONDS

    def __init__(self, settings: Settings, cache: JsonCache):
        self.settings = settings
        self.cache = cache
        self.opener = build_purpose_opener(settings, "bangumi")
        self.direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.service = BangumiMetadataService(
            cache=cache,
            configuration=_BangumiFacadeConfiguration(self),
            network=_BangumiFacadeNetwork(self),
            execution=_BangumiFacadeExecution(),
        )

    def is_retryable(self, exc: BaseException) -> bool:
        return BangumiMetadataService.is_retryable(exc)

    def request_json(self, method: str, path: str, body: Any | None = None) -> Any:
        return self.service.request_json(method, path, body)

    def search_subject(self, query: str, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.service.search_subject(query, force_refresh=force_refresh)

    def search_subjects_by_tag(
        self,
        keyword: str,
        tags: list[str],
        year_from: int | None = None,
        year_to: int | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any] | None:
        return self.service.search_subjects_by_tag(keyword, tags, year_from, year_to, force_refresh=force_refresh)

    def search_persons(self, query: str, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.service.search_persons(query, force_refresh=force_refresh)

    def calendar(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.calendar(force_refresh=force_refresh)

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.service.subject(subject_id, force_refresh=force_refresh)

    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.episodes(subject_id, force_refresh=force_refresh)

    def characters(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.characters(subject_id, force_refresh=force_refresh)

    def subject_persons(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.subject_persons(subject_id, force_refresh=force_refresh)

    def related_subjects(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.related_subjects(subject_id, force_refresh=force_refresh)

    def person(self, person_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.service.person(person_id, force_refresh=force_refresh)

    def person_subjects(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.person_subjects(person_id, force_refresh=force_refresh)

    def person_characters(self, person_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.service.person_characters(person_id, force_refresh=force_refresh)


def xml_local_name(tag: str) -> str:
    return _rules_xml.xml_local_name(tag)


def xml_child_text(element: ET.Element, name: str) -> str:
    return _rules_xml.xml_child_text(element, name)


def xml_child_attr(element: ET.Element, name: str, attr_name: str) -> str:
    return _rules_xml.xml_child_attr(element, name, attr_name)


class _RssFacadeExecution(ContextExternalExecution):
    def checkpoint(self) -> None:
        _check_domain_execution()
        super().checkpoint()

    def wait(self, seconds: float) -> None:
        if _DOMAIN_CHECK.get() is None and EXTERNAL_EXECUTION_CHECK.get() is None:
            time.sleep(seconds)
            return
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))


class RssClient(_RssProviderClient):
    def __init__(self, settings: Settings, cache: JsonCache):
        self.settings = settings
        super().__init__(configuration=settings, cache=cache, transport=build_purpose_opener(settings, "general"),
                         purpose_transport=lambda purpose: build_purpose_opener(settings, purpose), execution=_RssFacadeExecution())


def compact_text(value: str | None) -> str:
    return _mikan_parsing.compact_text(value)


def html_attr(attrs: str, name: str) -> str:
    return _mikan_parsing.html_attr(attrs, name)


def mikan_absolute_url(value: str | None) -> str | None:
    return _mikan_parsing.mikan_absolute_url(value)


def mikan_relative_url(path: str) -> str:
    return _mikan_parsing.mikan_relative_url(path)


def validate_mikan_id(value: Any) -> int:
    return _mikan_parsing.validate_mikan_id(value)


def validate_subgroup_id(value: Any) -> int:
    return _follow_browse.validate_subgroup_id(value)


def mikan_rss_ids(url: str | None) -> tuple[int | None, int | None]:
    return _rules_sources.mikan_rss_ids(url)


def rss_follow_key(url: str | None) -> str | None:
    return _notification_rules.rss_follow_key(url)


def user_follow_identity_keys(item: dict[str, Any]) -> list[str]:
    return _notification_rules.user_follow_identity_keys(item)


def user_follow_card_keys(item: dict[str, Any]) -> list[str]:
    return _notification_rules.user_follow_card_keys(item)


def filter_matches_title(title: str, filter_text: str) -> bool:
    return _rules_sources.filter_matches_title(title, filter_text)


def ab_filter_values(value: Any) -> list[str]:
    return _rules_sources.ab_filter_values(value)


def target_episode_list(value: Any, fallback: Any=None) -> list[int | float]:
    return _download_execution.target_episode_list(value, fallback)


def sanitize_filters(values: Any, defaults: list[str] | None=None) -> list[str]:
    return _subscription_service.sanitize_filters(values, defaults)


def sanitize_requirements(value: Any) -> str:
    return _rules_sources.sanitize_requirements(value)


def filters_from_requirements(requirements: str, filters: list[str]) -> list[str]:
    return _follow_selection.filters_from_requirements(requirements, filters)


def requirement_flags(requirements: str) -> dict[str, bool]:
    return _rules_sources.requirement_flags(requirements)


def title_quality_markers(title: str) -> dict[str, bool]:
    return _rules_sources.title_quality_markers(title)


def item_requirement_rejections(item: dict[str, Any], requirements: str, filters: list[str] | None=None, target_episode: int | None=None) -> list[str]:
    return _rules_sources.item_requirement_rejections(item, requirements, filters, target_episode)


def source_quality_score(item: dict[str, Any]) -> float:
    return _rules_sources.source_quality_score(item)


def initial_episode_sources(items: list[dict[str, Any]], requirements: str, filters: list[str] | None=None, limit: int=INITIAL_FOLLOW_DOWNLOAD_LIMIT) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return _follow_selection.initial_episode_sources(items, requirements, filters, limit)


def title_language_variant(title: str) -> str | None:
    return _rules_sources.title_language_variant(title)


def auto_variant_filters_for_selected_sources(items: list[dict[str, Any]], selected_sources: list[dict[str, Any]]) -> list[str]:
    return _follow_selection.auto_variant_filters_for_selected_sources(items, selected_sources)


def ab_safe_path_segment(value: str) -> str:
    return _rules_paths.ab_safe_path_segment(value)


def path_text_is_suspicious(value: str | None) -> bool:
    return _subscription_service.path_text_is_suspicious(value)


def image_cache_ext(url: str) -> str:
    # 实现已迁入 ab_monitor.images(兼容导出, 行为基线由 parity transcript 锁定)。
    return cache_ext_for(url)


def mikan_search_queries(query: str) -> list[str]:
    return _mikan_parsing.mikan_search_queries(query)


class _MikanFacadeImageConfiguration:
    """旧 Settings 到图片服务的配置端口; 属性在调用时动态读取, 不做快照。"""

    def __init__(self, client: "MikanClient") -> None:
        self._client = client

    @property
    def static_dir(self) -> Path:
        return self._client.settings.static_dir

    @property
    def retries(self) -> int:
        return self._client.settings.bgm_retries

    @property
    def retry_delay_seconds(self) -> float:
        return self._client.settings.bgm_retry_delay_seconds

    @property
    def request_timeout_seconds(self) -> float:
        # 不做 float() 转换: 旧实现把 settings 的 int 超时原样传给 opener,
        # 行为基线(parity transcript)按原值记录。
        return self._client.settings.bgm_timeout_seconds

    @property
    def cache_ttl_seconds(self) -> int:
        return self._client.settings.cache_ttl_seconds

    @property
    def mikan_images_proxied(self) -> bool:
        return proxy_for(self._client.settings, "mikan") is not None


class _MikanFacadeCatalogMetadata:
    def __init__(self, client: "MikanClient") -> None:
        self._client = client

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self._client.bgm.service.subject(subject_id, force_refresh=force_refresh)


class _MikanFacadeImageTransport:
    """旧 purpose opener 到图片服务传输端口的边界适配; 调用时读取 client.opener。"""

    def __init__(self, client: "MikanClient") -> None:
        self._client = client

    def open(self, request: Any, *, timeout: float) -> Any:
        return self._client.opener.open(request, timeout=timeout)


class MikanClient:
    """Compatibility facade; discovery and image rules are owned by independent services."""
    images = None
    service = None

    def __init__(self, settings: Settings, cache: JsonCache, bgm: BangumiClient):
        self.settings = settings
        self.cache = cache
        self.bgm = bgm
        self.opener = build_purpose_opener(settings, "mikan")
        # HTML 与图片共用同一节流门: lock/last_request_at/最小间隔语义不变。
        self._request_gate = MikanRequestGate(execution=_BangumiFacadeExecution())
        self.images = _ImageAssetService(
            configuration=_MikanFacadeImageConfiguration(self),
            transport=_MikanFacadeImageTransport(self),
            gate_provider=lambda: self._request_gate,
            execution=_BangumiFacadeExecution(),
        )
        self.service = _MikanCatalogService(
            configuration=_MikanFacadeImageConfiguration(self), cache=cache,
            transport=_MikanFacadeImageTransport(self),
            direct_transport=build_purpose_opener(settings, "general"),
            metadata=_MikanFacadeCatalogMetadata(self),
            images=self.images, gate=self._request_gate, execution=_BangumiFacadeExecution(),
        )

    @property
    def request_gate(self) -> MikanRequestGate:
        """共享节流门(Web 侧图片服务经 provider 与 HTML 请求共用此门)。"""
        return self._request_gate

    @property
    def lock(self) -> threading.Lock:
        return self._request_gate.lock

    @property
    def last_request_at(self) -> float:
        return self._request_gate.last_request_at

    @last_request_at.setter
    def last_request_at(self, value: float) -> None:
        self._request_gate.last_request_at = value

    def image_cache_path(self, url: str) -> Path:
        return self.images.image_cache_path(url)

    def static_image_url(self, path: Path) -> str:
        return self.images.static_image_url(path)

    def cached_cover_url(self, url: str | None, fetch_missing: bool = False) -> str | None:
        return self.images.cached_cover_url(url, fetch_missing=fetch_missing)

    def localize_card(self, item: dict[str, Any]) -> dict[str, Any]:
        return self.service.localize_card(item)

    def localize_detail(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.service.localize_detail(payload)

    def prefetch_cover(self, url: str | None) -> bool:
        return self.images.prefetch_cover(url)

    def _throttle(self, priority: bool = False) -> None:
        return self.service._throttle(priority)

    def _request_text(self, url: str, priority: bool = False) -> str:
        return self.service._request_text(url, priority)

    def calendar(
        self,
        day: str | None = None,
        force_refresh: bool = False,
        allow_stale: bool = False,
    ) -> dict[str, Any]:
        return self.service.calendar(day, force_refresh, allow_stale)

    def parse_calendar(self, raw: str) -> dict[str, Any]:
        return self.service.parse_calendar(raw)

    def search(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
        return self.service.search(query, force_refresh)

    def search_calendar_fallback(self, query: str) -> list[dict[str, Any]]:
        return self.service.search_calendar_fallback(query)

    def detail(
        self,
        mikan_id: int,
        force_refresh: bool = False,
        refresh_bangumi: bool = False,
        priority: bool = False,
    ) -> dict[str, Any]:
        return self.service.detail(mikan_id, force_refresh, refresh_bangumi, priority)

    def apply_subject_to_detail(
        self,
        payload: dict[str, Any],
        subject: dict[str, Any],
    ) -> dict[str, Any]:
        return self.service.apply_subject_to_detail(payload, subject)

    def hydrate_detail_bangumi_from_cache(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.service.hydrate_detail_bangumi_from_cache(payload)

    def refresh_detail_bangumi(self, payload: dict[str, Any], force_refresh: bool = False) -> dict[str, Any]:
        return self.service.refresh_detail_bangumi(payload, force_refresh)

    def prefetch_cards(self, items: list[dict[str, Any]], include_details: bool = True, limit: int | None = None) -> dict[str, int]:
        return self.service.prefetch_cards(items, include_details, limit)

    def prefetch_calendar_assets(
        self,
        day: str | None = None,
        include_details: bool = True,
        detail_limit: int | None = None,
    ) -> dict[str, int]:
        return self.service.prefetch_calendar_assets(day, include_details, detail_limit)

    def parse_bangumi_cards(self, raw: str) -> list[dict[str, Any]]:
        return self.service.parse_bangumi_cards(raw)

    def parse_detail(self, raw: str, mikan_id: int, fetch_bangumi: bool = True) -> dict[str, Any]:
        return self.service.parse_detail(raw, mikan_id, fetch_bangumi)





UploadSizeMismatchError = _upload_rules.UploadSizeMismatchError


FontConflictError = _font_rules.FontConflictError







class OpenAICompatClient(_ModelProviderClient):
    def __init__(self, settings: dict[str, Any], proxy: str | None = None, route_settings: Any = None):
        routes = _ModelRoutesCallbacks(
            lambda base, enabled: proxy_for(route_settings, "ai_model", base, ai_proxy_enabled=enabled),
            lambda enabled: build_purpose_opener(route_settings, "ai_model", ai_proxy_enabled=enabled),
        ) if route_settings is not None else None
        super().__init__(settings, proxy=proxy, routes=routes, execution=_RssFacadeExecution(),
                         fallback_factory=lambda values: OpenAICompatClient(values, proxy=proxy, route_settings=route_settings))


def build_test_ai_settings(current: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    return _configuration_service.build_test_ai_settings(current, payload)

class _QbFacadeExecution(ContextExternalExecution):
    def checkpoint(self) -> None:
        _check_domain_execution()
        super().checkpoint()


class QbClient(_QbProviderClient):
    """Standalone compatibility construction; all requests belong to the new provider."""
    def __init__(self, settings: Settings):
        self.settings = settings
        execution = _QbFacadeExecution()
        super().__init__(configuration=settings, credentials=_QbProviderCredentials(settings),
                         save_paths=_qb_provider_paths.QbPathAliases(settings, mount=bind_mount_alias, execution=execution),
                         execution=execution)




def load_overrides(path: Path) -> dict[str, Any]:
    return _catalog_seeds.load_overrides(path)


def host_path_from_container(settings: Settings, path_value: str | None) -> Path | None:
    return _rules_paths.host_path_from_container(settings, path_value)


def qb_file_entries(settings: Settings, torrent: dict[str, Any], files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _rules_paths.qb_file_entries(settings, torrent, files)


def path_samefile(left: Path, right: Path) -> bool:
    return _qb_provider_paths.path_samefile(left, right)


def can_bind_mount() -> bool:
    return _qb_provider_paths.can_bind_mount()


def bind_mount_alias(host_target: Path, alias_path: Path) -> bool:
    return _qb_provider_paths.bind_mount_alias(host_target, alias_path)


def qb_safe_save_path(settings: Settings, save_path: str | None) -> str | None:
    return _qb_provider_paths.QbPathAliases(settings, mount=bind_mount_alias, execution=_QbFacadeExecution()).resolve(save_path)


def safe_basename(filename: str) -> str:
    return _rules_paths.safe_basename(filename)


def torrent_hash_from_url(url: str | None) -> str | None:
    return _rules_sources.torrent_hash_from_url(url)


def torrent_url_candidates(url: str | None) -> list[str]:
    return _rules_sources.torrent_url_candidates(url)


def torrent_row_hash(row: dict[str, Any]) -> str | None:
    return _catalog_projection.torrent_row_hash(row)


def magnet_from_source(name: str | None, url: str | None, info_hash: str | None=None) -> str | None:
    return _rules_sources.magnet_from_source(name, url, info_hash)


def magnet_from_torrent_row(row: dict[str, Any]) -> str | None:
    return _catalog_projection.magnet_from_torrent_row(row)


def extract_rss_episode_span(text: str) -> tuple[int, int] | None:
    return _rules_episodes.extract_rss_episode_span(text)


def is_collection_title(text: str) -> bool:
    return _rules_episodes.is_collection_title(text)


def extract_decimal_episode_label(text: str) -> str | None:
    return _rules_episodes.extract_decimal_episode_label(text)


def extract_rss_episode_number(text: str) -> int | None:
    return _rules_episodes.extract_rss_episode_number(text)


def extract_rss_episode_label(text: str) -> str | None:
    return _rules_episodes.extract_rss_episode_label(text)


def extract_special_episode_number(text: Any) -> int | None:
    return _rules_episodes.extract_special_episode_number(text)


_CHINESE_NUMERAL_DIGITS = _rules_episodes._CHINESE_NUMERAL_DIGITS


def chinese_numeral_value(text: str) -> int | None:
    return _rules_episodes.chinese_numeral_value(text)


def build_special_episode_statuses(special_episodes: list[dict[str, Any]], local: dict[str, Any], qb_related: list[dict[str, Any]], related_torrents: list[dict[str, Any]], rss_sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _catalog_projection.build_special_episode_statuses(special_episodes, local, qb_related, related_torrents, rss_sources, today_fn=today)


def torrent_source_from_row(row: dict[str, Any]) -> dict[str, Any] | None:
    return _catalog_projection.torrent_source_from_row(row)


def bdecode(data: bytes, index: int = 0) -> tuple[Any, int]:
    return _upload_rules.bdecode(data, index)


def decode_torrent_text(value: Any) -> str:
    return _upload_rules.decode_torrent_text(value)


def torrent_content_entries(data: bytes) -> list[dict[str, Any]]:
    return _upload_rules.torrent_content_entries(data)


def torrent_content_paths(data: bytes) -> list[str]:
    return _upload_rules.torrent_content_paths(data)


def choose_torrent_content_path(content_paths: list[str], upload_name: str) -> str:
    return _upload_rules.choose_torrent_content_path(content_paths, upload_name)


def choose_torrent_content_entry(content_entries: list[dict[str, Any]], upload_name: str) -> dict[str, Any]:
    return _upload_rules.choose_torrent_content_entry(content_entries, upload_name)


def upload_size_mismatch(expected_size: int | None, upload_size: int | None) -> bool:
    return _upload_rules.upload_size_mismatch(expected_size, upload_size)


def unique_upload_copy_target(settings: Settings, target: Path, upload_name: str) -> Path:
    return _upload_rules.unique_upload_copy_target(settings, target, upload_name)


def ensure_under_download_root(settings: Settings, target: Path, *, files: Any = None) -> Path:
    return _rules_paths.ensure_under_download_root(settings, target, files=files)


def ensure_under_directory(root: Path, target: Path, message: str, *, files: Any = None) -> Path:
    return _rules_paths.ensure_under_directory(root, target, message, files=files)


def parse_http_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    return _http_rules.parse_http_byte_range(header, size)


def video_cache_key(path: Path, variant: str | None = None) -> str:
    return _playback_rules.video_cache_key(path, variant)


try:
    from ab_monitor.playback import subtitle_rules as _subtitle_rules
except ModuleNotFoundError:
    from backend.ab_monitor.playback import subtitle_rules as _subtitle_rules


def ffmpeg_filter_path(value: Path) -> str:
    return _subtitle_rules.ffmpeg_filter_path(value)


def subtitle_render_mode_for_codec(codec: Any) -> str:
    return _embedded_rules.subtitle_render_mode_for_codec(codec)


def ffmpeg_text_subtitle_filter(subtitle_path: Path, fonts_dir: Path, codec: Any, source_width: int | None=None, source_height: int | None=None, stream_ordinal: int | None=None) -> str:
    return _subtitle_rules.ffmpeg_text_subtitle_filter(subtitle_path, fonts_dir, codec, source_width, source_height, stream_ordinal)


def ffmpeg_subtitle_timeline_chain(subtitle_filter: str, video_filter: str, source_start: float=0.0) -> str:
    return _subtitle_rules.ffmpeg_subtitle_timeline_chain(subtitle_filter, video_filter, source_start)


def subtitle_font_catalog_stamp(fonts_dir: Path) -> str:
    return _font_rules.subtitle_font_catalog_stamp(fonts_dir)


def quality_label(height: int | None) -> str:
    return _playback_rules.quality_label(height)


def infer_video_height_from_name(name: str) -> int | None:
    return _playback_rules.infer_video_height_from_name(name)


def video_quality_options(source_height: int | None) -> list[dict[str, Any]]:
    return _playback_rules.video_quality_options(source_height)


# Bounded-bitrate playback ladder. Every tier caps both the average and the
# peak (VBV) video bitrate so weak-network clients can trust the declared
# budgets; the legacy CRF-only path stays available for manual quality
# requests that do not carry a profile_id.
TRANSCODE_ENCODE_POLICY_VERSION = _transcode_rules.TRANSCODE_ENCODE_POLICY_VERSION

TRANSCODE_PROFILES = _transcode_rules.TRANSCODE_PROFILES

# Ordered weakest -> strongest; "auto" lets a multi-variant master playlist
# (pilot) serve real ABR when the server allows it.
TRANSCODE_PROFILE_ORDER = _transcode_rules.TRANSCODE_PROFILE_ORDER


def transcode_profile_ladder(source_height: int | None=None) -> list[dict[str, Any]]:
    return _transcode_rules.transcode_profile_ladder(source_height)


def resolve_transcode_profile(profile_value: Any, source_height: int | None=None) -> tuple[dict[str, Any] | None, str]:
    return _transcode_rules.resolve_transcode_profile(profile_value, source_height)


def profile_for_height(height: int | None) -> dict[str, Any] | None:
    return _transcode_rules.profile_for_height(height)


def transcode_multi_variant_tiers(source_height: int | None) -> list[dict[str, Any]]:
    return _transcode_rules.transcode_multi_variant_tiers(source_height)


def transcode_variant_prefix(target_height: int, profile: dict[str, Any] | None, profile_kind: str, multi_variant_tiers: list[dict[str, Any]]) -> list[str]:
    return _transcode_rules.transcode_variant_prefix(target_height, profile, profile_kind, multi_variant_tiers)


def _playlist_segment_files_present(text: str, directory: Path) -> bool:
    """每个已宣告的分片文件必须真实存在（临时文件发布语义下尤其如此）。"""
    for line in text.splitlines():
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        if not (directory / name).is_file():
            return False
    return True


def read_transcode_playlist_state(playlist: Path, directory: Path) -> dict[str, Any]:
    return _transcode_store.read_transcode_playlist_state(playlist, directory)


# Browser decoders (Chromium/Firefox in particular) cannot play these audio
# codecs from a direct MKV stream; they require the AAC compatibility transcode.
INCOMPATIBLE_AUDIO_CODECS = _transcode_rules.INCOMPATIBLE_AUDIO_CODECS


def video_requires_compat_transcode(codec_name: Any, pixel_format: Any, audio_codec: Any=None) -> bool:
    return _transcode_rules.video_requires_compat_transcode(codec_name, pixel_format, audio_codec)


def subtitle_public_id(path: Path) -> str:
    return _subtitle_rules.subtitle_public_id(path)


def subtitle_stream_public_id(video_path: Path, stream_index: int) -> str:
    return _embedded_rules.subtitle_stream_public_id(video_path, stream_index)


def subtitle_language_label(name: str) -> str:
    return _embedded_rules.subtitle_language_label(name)


def subtitle_track_role(value: Any) -> str:
    return _embedded_rules.subtitle_track_role(value)


def subtitle_vtt_is_usable(value: Any) -> bool:
    return _subtitle_rules.subtitle_vtt_is_usable(value)


def safe_subtitle_upload_name(video_path: Path, filename: str) -> str:
    return _subtitle_rules.safe_subtitle_upload_name(video_path, filename)


def safe_font_upload_name(filename: str) -> str:
    return _font_rules.safe_font_upload_name(filename)


def safe_font_archive_name(filename: str) -> str:
    return _font_rules.safe_font_archive_name(filename)


def unique_font_target(settings: Settings, filename: str) -> Path:
    return _font_rules.unique_font_target(settings, filename)


def font_target(settings: Settings, filename: str) -> Path:
    return _font_rules.font_target(settings, filename)


def parse_subtitle_time(value: str) -> float | None:
    return _subtitle_rules.parse_subtitle_time(value)


def format_vtt_time(seconds: float) -> str:
    return _subtitle_rules.format_vtt_time(seconds)


def subtitle_vtt_settings(line: float | None=None, position: float | None=None, align: str | None=None, size: float | None=None, color: str | None=None, font: str | None=None, bold: bool | None=None, italic: bool | None=None, region: str | None=None, writing: str | None=None) -> str:
    return _subtitle_rules.subtitle_vtt_settings(line, position, align, size, color, font, bold, italic, region, writing)


def adjust_vtt_for_player(body: str, offset: float=0, line: float | None=None, size: float | None=None) -> str:
    return _subtitle_rules.adjust_vtt_for_player(body, offset, line, size)


def subtitle_player_timeline_offset(user_offset: float, source_start: float) -> float:
    return _subtitle_rules.subtitle_player_timeline_offset(user_offset, source_start)


def ass_alignment_settings(value: Any) -> dict[str, Any]:
    return _subtitle_rules.ass_alignment_settings(value)


def ass_inline_alignment(value: str) -> int | None:
    return _subtitle_rules.ass_inline_alignment(value)


def ass_font_is_vertical(value: Any) -> bool:
    return _subtitle_rules.ass_font_is_vertical(value)


def ass_inline_writing_mode(value: str) -> str | None:
    return _subtitle_rules.ass_inline_writing_mode(value)


def is_image_subtitle_codec(codec: Any) -> bool:
    return _embedded_rules.is_image_subtitle_codec(codec)


def ass_color_to_css(value: Any) -> str | None:
    return _subtitle_rules.ass_color_to_css(value)


def ass_bool(value: Any) -> bool | None:
    return _subtitle_rules.ass_bool(value)


def ass_style_settings(style: dict[str, Any], play_res_y: float | None=None) -> dict[str, Any]:
    return _subtitle_rules.ass_style_settings(style, play_res_y)


def ass_inline_style_settings(value: str, play_res_x: float | None=None, play_res_y: float | None=None) -> dict[str, Any]:
    return _subtitle_rules.ass_inline_style_settings(value, play_res_x, play_res_y)


def clean_ass_text(value: str) -> str:
    return _subtitle_rules.clean_ass_text(value)


def read_subtitle_text(path: Path) -> str:
    return _subtitle_rules.read_subtitle_text(path)


def srt_to_vtt(text: str) -> str:
    return _subtitle_rules.srt_to_vtt(text)


def sbv_to_vtt(text: str) -> str:
    return _subtitle_rules.sbv_to_vtt(text)


def microdvd_to_vtt(text: str, fps: float=23.976) -> str:
    return _subtitle_rules.microdvd_to_vtt(text, fps)


def mpl2_to_vtt(text: str) -> str:
    return _subtitle_rules.mpl2_to_vtt(text)


def lrc_to_vtt(text: str) -> str:
    return _subtitle_rules.lrc_to_vtt(text)


def sami_to_vtt(text: str) -> str:
    return _subtitle_rules.sami_to_vtt(text)


def ttml_to_vtt(text: str) -> str:
    return _subtitle_rules.ttml_to_vtt(text)


def ass_to_vtt(text: str) -> str:
    return _subtitle_rules.ass_to_vtt(text)


def subtitle_file_to_vtt(path: Path) -> str:
    return _subtitle_rules.subtitle_file_to_vtt(path)


def extract_subtitle_archive(data: bytes, fallback_name: str) -> tuple[str, bytes]:
    return _subtitle_rules.extract_subtitle_archive(data, fallback_name)


def normalize_transcode_height(value: Any, source_height: int | None=None) -> int:
    return _transcode_rules.normalize_transcode_height(value, source_height)


def normalize_transcode_start(value: Any, duration: float | None=None) -> float:
    return _transcode_rules.normalize_transcode_start(value, duration)


def quantize_transcode_start(start_time: float, segment_seconds: int) -> float:
    return _transcode_rules.quantize_transcode_start(start_time, segment_seconds)


TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS = _transcode_store.TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS
TRANSCODE_REUSE_COVER_MARGIN_SECONDS = _transcode_store.TRANSCODE_REUSE_COVER_MARGIN_SECONDS


def find_covering_transcode_session(transcode_dir: Path, *, path: Path, variant_for: Callable[[float], str], position: float, read_status: Callable[[str], dict[str, Any]], limit: int=5000) -> dict[str, Any] | None:
    return _transcode_store.find_covering_transcode_session(transcode_dir, path=path, variant_for=variant_for, position=position, read_status=read_status, limit=limit)


def safe_hls_name(name: str) -> str:
    return _transcode_rules.safe_hls_name(name)


def manual_upload_key(path: Path | str) -> str:
    return _upload_installation.manual_upload_key(path)


def episode_alias_pairs(text: str) -> list[tuple[int, int]]:
    return _rules_episodes.episode_alias_pairs(text)


def extract_episode_number(text: str) -> int | float | None:
    return _rules_episodes.extract_episode_number(text)


def safe_episode_number(value: Any) -> float | None:
    return _rules_episodes.safe_episode_number(value)


def same_episode_number(left: Any, right: Any) -> bool:
    return _rules_episodes.same_episode_number(left, right)


def is_video(path: Path) -> bool:
    return _playback_rules.is_video(path)


def alternate_season_names(name: str) -> list[str]:
    return _catalog_scanning.alternate_season_names(name)


def scan_path_candidates(path: Path | None) -> list[Path]:
    return _catalog_scanning.scan_path_candidates(path)


def scan_files(
    path: Path | None,
    qb_by_host_path: dict[str, dict[str, Any]],
    manual_uploads: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _catalog_scanning.scan_files(path, qb_by_host_path, manual_uploads)


ACTIVE_QB_STATES = _catalog_projection.ACTIVE_QB_STATES


def safe_episode_int(value: Any) -> int | None:
    return _catalog_projection.safe_episode_int(value)


def qb_episode_number(qb: dict[str, Any]) -> int | None:
    return _catalog_projection.qb_episode_number(qb)


def torrent_episode_number(row: dict[str, Any]) -> int | None:
    return _catalog_projection.torrent_episode_number(row)


def expected_episode_numbers(expected_count: int, main_episodes: list[dict[str, Any]], known_numbers: set[int]) -> list[float]:
    return _catalog_projection.expected_episode_numbers(expected_count, main_episodes, known_numbers)


def official_episode_numbers(main_episodes: list[dict[str, Any]]) -> set[float]:
    return _rules_episodes.official_episode_numbers(main_episodes)


def detect_global_numbering(expected_count: int, main_episodes: list[dict[str, Any]], known_numbers: set[int]) -> dict[str, Any]:
    return _catalog_projection.detect_global_numbering(expected_count, main_episodes, known_numbers)


def official_expected_count(subject: dict[str, Any] | None, main_episodes: list[dict[str, Any]], aired_episodes: list[dict[str, Any]]) -> int:
    return _catalog_projection.official_expected_count(subject, main_episodes, aired_episodes)


def remap_local_season_episode_aliases(local_by_episode: dict[int, list[dict[str, Any]]], official_numbers: set[int], explicit_aliases: dict[int, int] | None=None) -> dict[int, list[dict[str, Any]]]:
    return _catalog_projection.remap_local_season_episode_aliases(local_by_episode, official_numbers, explicit_aliases)


def local_episode_aliases_from_texts(texts: Iterable[str]) -> dict[int, int]:
    return _rules_episodes.local_episode_aliases_from_texts(texts)


def episode_numbering_plan(main_episodes: list[dict[str, Any]], texts: Iterable[str]) -> tuple[dict[int, int], list[dict[str, Any]]]:
    return _rules_episodes.episode_numbering_plan(main_episodes, texts)


def local_episode_aliases_from_qb_sizes(local_by_episode: dict[int, list[dict[str, Any]]], qb_by_episode: dict[int, list[dict[str, Any]]], official_max: int) -> dict[int, int]:
    return _catalog_projection.local_episode_aliases_from_qb_sizes(local_by_episode, qb_by_episode, official_max)


def episode_number_from_detail(row: dict[str, Any]) -> int | float | None:
    return _rules_episodes.episode_number_from_detail(row)


def episode_air_sets(main_episodes: list[dict[str, Any]]) -> tuple[set[float], set[float], set[float], dict[float, dict[str, Any]]]:
    return _catalog_projection.episode_air_sets(main_episodes, today_fn=today)


def format_size(value: Any) -> str:
    return _rules_sources.format_size(value)


def format_speed(value: Any) -> str:
    return _rules_sources.format_speed(value)


def download_progress_line(qbs: list[dict[str, Any]]) -> str:
    return _catalog_projection.download_progress_line(qbs)


def aggregate_qb_progress(qbs: list[dict[str, Any]]) -> dict[str, Any]:
    return _rules_sources.aggregate_qb_progress(qbs)


def aggregate_completed_file_progress(files: list[dict[str, Any]]) -> dict[str, Any]:
    return _catalog_projection.aggregate_completed_file_progress(files)


def download_progress_line_without_recursing(ratio: float, completed: int, total_size: int, speed: int) -> str:
    return _rules_sources.download_progress_line_without_recursing(ratio, completed, total_size, speed)


def episode_matches_season(row: dict[str, Any], season: int | None, expected_count: int) -> bool:
    return _catalog_projection.episode_matches_season(row, season, expected_count)


def build_episode_statuses(expected_count: int, main_episodes: list[dict[str, Any]], local: dict[str, Any], qb_related: list[dict[str, Any]], related_torrents: list[dict[str, Any]], rss_sources: list[dict[str, Any]], rss_collection_sources: list[dict[str, Any]] | None=None, *, season: int | None=None, include_special_rows: bool=False, auto_refresh_download: Callable[[], bool] | None=None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return _catalog_projection.build_episode_statuses(expected_count, main_episodes, local, qb_related, related_torrents, rss_sources, rss_collection_sources, season=season, include_special_rows=include_special_rows, today_fn=today, auto_refresh_download=auto_refresh_download)


def score_subject(candidate: dict[str, Any], ab: dict[str, Any], query: str) -> float:
    return _catalog_matching.score_subject(candidate, ab, query)


def normalize_title(value: str) -> str:
    return _mikan_parsing.normalize_title(value)


_SEASON_TITLE_PATTERNS = _rules_installments._SEASON_TITLE_PATTERNS
_ENGLISH_ORDINAL_SEASONS = _rules_installments._ENGLISH_ORDINAL_SEASONS
_EAST_ASIAN_DIGITS = _rules_installments._EAST_ASIAN_DIGITS


def parse_season_number(value: Any) -> int | None:
    return _rules_installments.parse_season_number(value)


def season_identity_from_title(value: Any) -> dict[str, Any] | None:
    return _rules_installments.season_identity_from_title(value)


_INSTALLMENT_TITLE_PATTERNS = _rules_installments._INSTALLMENT_TITLE_PATTERNS

# Split-cour arc suffixes such as 「第四季 丧失篇」/「Season 2 Part 2」/「第二季 第二章」
# name an arc of the SAME work. They must never leak into the series base title,
# or every arc becomes its own series card and one season shows up as several
# cards all labelled 「第 N 季」. Only applied after an explicit season marker was
# found, so arc-like words in titles without season markers keep their identity.
_ARC_SUFFIX_PATTERNS = _rules_installments._ARC_SUFFIX_PATTERNS


def strip_installment_arc(base_title: str) -> tuple[str, str]:
    return _rules_installments.strip_installment_arc(base_title)


def installment_identity(title: Any, season: Any=1, save_path: Any='') -> dict[str, Any]:
    return _rules_installments.installment_identity(title, season, save_path)


# Provider identities for titles whose punctuation encodes a sequel instead of
# an explicit season number. Never infer this from punctuation alone: unrelated
# adaptations and specials must retain their own identities.
_BANGUMI_INSTALLMENT_IDENTITIES = _rules_installments._BANGUMI_INSTALLMENT_IDENTITIES


def provider_installment_identity(item: dict[str, Any]) -> dict[str, Any]:
    return _rules_installments.provider_installment_identity(item)


def annotate_series_installments(items: list[dict[str, Any]]) -> None:
    return _rules_installments.annotate_series_installments(items)


def matching_episode_source(sources: list[dict[str, Any]], episode: int | float, source_url: str | None = None, source_hash: str | None = None) -> dict[str, Any] | None:
    return _download_execution.matching_episode_source(sources, episode, source_url, source_hash)






def limited_settings_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return _configuration_effective.limited_settings_payload(payload)


class Monitor(_MonitorJobsBridgeMixin):
    _standalone_jobs = True
    def _register_internal_paths(self) -> None:
        settings = self.settings
        for value in (
            getattr(settings, "downloads_host", None),
            getattr(settings, "static_dir", None),
            getattr(settings, "transcode_dir", None),
            "/opt/ab-bangumi-monitor",
        ):
            register_internal_path(value)

    def __init__(self, settings: Settings):
        raise RuntimeError(
            "legacy Monitor construction was removed in the de-AB sunset; "
            "use ab_monitor.runtime.factory.build_runtime"
        )

    def _transcode_configuration(self) -> _TranscodeConfiguration:
        return _TranscodeConfiguration(
            transcode_dir=Path(self.settings.transcode_dir), static_dir=Path(self.settings.static_dir),
            ffmpeg_path=self.settings.ffmpeg_path, transcode_max_active=self.settings.transcode_max_active,
            transcode_segment_seconds=self.settings.transcode_segment_seconds, transcode_preset=self.settings.transcode_preset,
            transcode_threads=self.settings.transcode_threads, transcode_readrate=self.settings.transcode_readrate,
            transcode_multi_variant=self.settings.transcode_multi_variant)

    def _transcode_coordination_path(self) -> Path:
        return Path(self.settings.static_dir).parent / "transcode-lifecycle.lock"

    def _build_transcode_service(self) -> None:
        execution = _RssFacadeExecution()
        self.transcode_service = _TranscodeService(
            configuration=self._transcode_configuration,
            inputs=_TranscodeInputs(
                video=self.playback_sources.video_payload, metadata=self.media_probe.video_metadata,
                duration=self.media_probe.video_duration_seconds, resolve_subtitle=self.subtitles.resolve_subtitle_for_transcode,
                subtitle_streams=self.embedded_media.embedded_subtitle_streams,
                font_bundle=self.embedded_media.ensure_subtitle_font_bundle,
                versioned_video=self.playback_sources.video_payload_for_version,
                selected_video_subtitle=self.subtitles.resolve_subtitle_for_selected_video),
            execution=execution, coordination_path=self._transcode_coordination_path)
        self.transcode_playback = _TranscodePlaybackService(self.transcode_service, execution=execution)
        self.transcode_sessions = self.transcode_service.sessions

    def _build_background_job_service(self) -> None:
        repository = getattr(self, "state_repository", None)
        if repository is None:
            read_document = lambda: self.cache.get_any("background_jobs", "items")
        else:
            def read_document():
                entry = repository.get_cache_entry("background_jobs", "items")
                return entry.get("value") if isinstance(entry, dict) else {}
        self._background_job_store = _CacheJobStore(
            read_document, lambda rows: self.cache.set("background_jobs", "items", rows), self.job_lock)
        self.background_jobs = _BackgroundJobService(
            self._background_job_store, clock_iso=lambda: now_iso(), id_factory=lambda: secrets.token_urlsafe(12))

    def _build_background_job_execution(self) -> None:
        self._job_execution = _LegacyJobExecutionAdapter(_LegacyExecutionCallbacks(
            background_jobs=self.background_jobs,
            subscribe_mikan_payload=self.subscription_service.subscribe_mikan_payload,
            finalize_uploaded_qb_media=self.upload_finalization.finalize_uploaded_qb_media,
            start_background_refresh=self.catalog_snapshot.start_background_refresh,
            record_user_mikan_follow=self.follow_service.record_user_mikan_follow,
            summarize_background_job_error=self.subscription_service.summarize_background_job_error,
            remove_user_mikan_follow_if_job=self.follow_service.remove_user_mikan_follow_if_job))

    def _build_upload_conflict_service(self) -> None:
        self.upload_conflicts = _UploadConflictService(
            self.background_jobs.find, execution=_RssFacadeExecution())

    def _build_catalog_snapshot_service(self) -> None:
        self.catalog_snapshot = _CatalogSnapshotService(
            _FileSnapshotStore(lambda: self.settings.status_cache_path), lambda: int(self.settings.refresh_interval_seconds),
            lambda: self.configuration_service.runtime_payload(), lambda force: self.catalog_builder.build(force_refresh=force),
            lambda limit: self.follow_queue.process_smart_follow_queue(limit), lambda: self.follow_queue.public_smart_follow_queue(),
            lambda payload: self.notification_service.sweep_episode_release_notifications(payload), APP_VERSION,
            execution=_RssFacadeExecution())

    @property
    def status_lock(self) -> Any:
        return self.catalog_snapshot.status_lock

    @status_lock.setter
    def status_lock(self, value: Any) -> None:
        self.catalog_snapshot.status_lock = value

    @property
    def latest_status(self) -> dict[str, Any] | None:
        return self.catalog_snapshot.latest_status

    @latest_status.setter
    def latest_status(self, value: dict[str, Any] | None) -> None:
        self.catalog_snapshot.latest_status = value

    @property
    def latest_status_ts(self) -> float:
        return self.catalog_snapshot.latest_status_ts

    @latest_status_ts.setter
    def latest_status_ts(self, value: float) -> None:
        self.catalog_snapshot.latest_status_ts = value

    @property
    def refreshing(self) -> bool:
        return self.catalog_snapshot.refreshing

    @refreshing.setter
    def refreshing(self, value: bool) -> None:
        self.catalog_snapshot.refreshing = value

    @property
    def refresh_started_at(self) -> str | None:
        return self.catalog_snapshot.refresh_started_at

    @refresh_started_at.setter
    def refresh_started_at(self, value: str | None) -> None:
        self.catalog_snapshot.refresh_started_at = value

    @property
    def last_refresh_error(self) -> str | None:
        return self.catalog_snapshot.last_refresh_error

    @last_refresh_error.setter
    def last_refresh_error(self, value: str | None) -> None:
        self.catalog_snapshot.last_refresh_error = value

    def _build_notification_services(self) -> None:
        self.follow_service, self.notification_service = _notification_assembly.services(
            self.cache, self._notification_users, self._forward_episode_release,
            lambda item_id: self.status_item_by_id(item_id), execution=_RssFacadeExecution())

    def _notification_users(self) -> list[dict[str, Any]]:
        auth = getattr(self, "auth", None)
        return auth.list_users() if auth is not None else []

    def _forward_episode_release(self, owner: str, entry: dict[str, Any]) -> None:
        callback = getattr(self, "episode_release_forwarder", None)
        if callable(callback):
            callback(owner, entry)

    def _build_configuration_service(self) -> None:
        self.configuration_service = _configuration_assembly.file_service(
            self.settings, self.app_settings, self.cache,
            lambda: self.font_catalog.subtitle_font_entries(), self._rebuild_runtime_clients, execution=_RssFacadeExecution())

    def _rebuild_runtime_clients(self) -> None:
        self.bgm = BangumiClient(self.settings, self.cache)
        self.rss = RssClient(self.settings, self.cache)
        self.mikan = MikanClient(self.settings, self.cache, self.bgm)
        self.qb = QbClient(self.settings)


    def apply_service_settings(self) -> None:
        return self.configuration_service.apply_service_settings()

    def service_settings_payload(self) -> dict[str, Any]:
        return self.configuration_service.service_settings_payload()


    def refresh_proxy_configuration(self) -> None:
        return self.configuration_service.refresh_proxy_configuration()

    def refresh_runtime_clients(self) -> None:
        return self.configuration_service.refresh_runtime_clients()

    def _settings_payload(self) -> dict[str, Any]:
        return self.configuration_service.runtime_payload()

    def _empty_status(self):
        return self.catalog_snapshot._empty_status()

    def app_settings_payload(self) -> dict[str, Any]:
        return self.configuration_service.app_settings_payload()

    def update_app_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.configuration_service.update_app_settings_payload(payload)

    def test_ai_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.configuration_service.test_ai_settings_payload(payload)

    def test_opensubtitles_settings_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.opensubtitles_service.test_opensubtitles_settings_payload(payload)

    def upload_filename_check_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.upload_planning.upload_filename_check_payload(payload)

    def upload_preflight_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.upload_planning.upload_preflight_payload(payload)

    def status_item_by_id(self, bangumi_id: int):
        return self.catalog_snapshot.status_item_by_id(bangumi_id)

    def video_candidates_for_item(self, item: dict[str, Any], episode: float, episode_kind: str = "tv") -> list[dict[str, Any]]:
        return self.playback_sources.video_candidates_for_item(item, episode, episode_kind)

    def ensure_media_file_path(self, target: Path) -> Path:
        return self.playback_sources.ensure_media_file_path(target)

    def unique_media_subtitle_target(self, video_path: Path, filename: str) -> Path:
        return self.subtitles.unique_media_subtitle_target(video_path, filename)

    def video_payload(self, bangumi_id: int, episode: float, file_index: int = 0, episode_kind: str = "tv") -> dict[str, Any]:
        return self.playback_sources.video_payload(bangumi_id, episode, file_index, episode_kind)

    def video_metadata(self, path: Path) -> dict[str, Any]:
        return self.media_probe.video_metadata(path)

    def video_duration_seconds(self, path: Path) -> float | None:
        return self.media_probe.video_duration_seconds(path)

    def subtitle_font_entries(self) -> list[dict[str, Any]]:
        return self.font_catalog.subtitle_font_entries()

    def system_font_roots(self) -> list[Path]:
        return self.font_catalog.system_font_roots()

    def system_subtitle_font_entries(self) -> list[dict[str, Any]]:
        return self.font_catalog.system_subtitle_font_entries()

    def resolve_system_font_path(self, font_id: str) -> Path:
        return self.font_catalog.resolve_system_font_path(font_id)

    def _read_font_upload(self, content_length: int, max_size: int, stream: Any) -> bytes:
        return self.font_catalog._read_font_upload(content_length, max_size, stream)

    def _write_uploaded_font(self, filename: str, data: bytes, conflict: str, result: dict[str, Any]) -> Path | None:
        return self.font_catalog._write_uploaded_font(filename, data, conflict, result)

    def upload_subtitle_font_payload(self, filename: str, content_length: int, stream: Any, conflict: str = "error") -> dict[str, Any]:
        return self.font_catalog.upload_subtitle_font_payload(filename, content_length, stream, conflict)

    def embedded_subtitle_assets(self, path: Path) -> dict[str, list[dict[str, Any]]]:
        return self.embedded_media.embedded_subtitle_assets(path)

    def embedded_subtitle_streams(self, path: Path) -> list[dict[str, Any]]:
        return self.embedded_media.embedded_subtitle_streams(path)

    def embedded_font_attachments(self, path: Path) -> list[dict[str, Any]]:
        return self.embedded_media.embedded_font_attachments(path)

    def ensure_subtitle_font_bundle(self, video_path: Path) -> Path:
        return self.embedded_media.ensure_subtitle_font_bundle(video_path)

    def subtitle_extraction_lock(self, key: str) -> threading.Lock:
        return self.embedded_media.subtitle_extraction_lock(key)

    def embedded_subtitle_vtt(self, video_path: Path, stream: dict[str, Any]) -> str:
        return self.subtitles.embedded_subtitle_vtt(video_path, stream)

    def video_meta_payload(self, bangumi_id: int, episode: int, file_index: int = 0) -> dict[str, Any]:
        return self.presentation_service.video_meta_payload(bangumi_id, episode, file_index)

    def subtitle_health_status(self, video_path: Path, subtitle_id: str) -> str:
        return self.subtitles.subtitle_health_status(video_path, subtitle_id)

    def record_subtitle_health(self, video_path: Path, subtitle_id: str, status: str, detail: str = "") -> None:
        return self.subtitles.record_subtitle_health(video_path, subtitle_id, status, detail)

    def subtitle_entries_for_video_payload(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        return self.subtitles.subtitle_entries_for_video_payload(payload)

    def resolve_subtitle_for_transcode(
        self, bangumi_id: int, episode: int | float, file_index: int, subtitle_id: str, episode_kind: str = "tv"
    ) -> tuple[str, Path | int, str]:
        return self.subtitles.resolve_subtitle_for_transcode(bangumi_id, episode, file_index, subtitle_id, episode_kind)

    def subtitle_payload(self, bangumi_id: int, episode: int, file_index: int = 0) -> dict[str, Any]:
        return self.subtitles.subtitle_payload(bangumi_id, episode, file_index)

    def resolve_subtitle_path(self, bangumi_id: int, episode: int, file_index: int, subtitle_id: str) -> Path:
        return self.subtitles.resolve_subtitle_path(bangumi_id, episode, file_index, subtitle_id)

    def subtitle_vtt_payload(self, bangumi_id: int, episode: int, file_index: int, subtitle_id: str) -> str:
        return self.subtitles.subtitle_vtt_payload(bangumi_id, episode, file_index, subtitle_id)

    def upload_subtitle_payload(
        self,
        bangumi_id: int,
        episode: int,
        file_index: int,
        filename: str,
        content_length: int,
        stream: Any,
    ) -> dict[str, Any]:
        return self.subtitles.upload_subtitle_payload(bangumi_id, episode, file_index, filename, content_length, stream)

    def delete_subtitle_payload(self, bangumi_id: int, episode: int, file_index: int, subtitle_id: str) -> dict[str, Any]:
        return self.subtitles.delete_subtitle_payload(bangumi_id, episode, file_index, subtitle_id)

    def opensubtitles_settings(self) -> dict[str, Any]:
        return self.opensubtitles_service.opensubtitles_settings()

    def curl_request_bytes(self, url: str, headers: dict[str, str], *, data: bytes | None = None, timeout: int = 20) -> bytes:
        return self.opensubtitles_service.provider.raw_request(url, headers, data=data, timeout=timeout)

    def opensubtitles_request(self, path: str, *, data: dict[str, Any] | None = None, query: dict[str, Any] | None = None) -> Any:
        return self.opensubtitles_service.opensubtitles_request(path, data=data, query=query)

    def opensubtitles_download_bytes(self, url: str) -> bytes:
        return self.opensubtitles_service.opensubtitles_download_bytes(url)

    def search_opensubtitles_payload(self, bangumi_id: int, episode: int, file_index: int) -> dict[str, Any]:
        return self.opensubtitles_service.search_opensubtitles_payload(bangumi_id, episode, file_index)

    def download_opensubtitles_payload(self, bangumi_id: int, episode: int, file_index: int) -> dict[str, Any]:
        return self.opensubtitles_service.download_opensubtitles_payload(bangumi_id, episode, file_index)

    def transcode_paths(self, key: str) -> tuple[Path, Path, Path, Path]:
        return self.transcode_service.transcode_paths(key)

    def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
        return self.transcode_service.transcode_pid_running(key, status)

    def collect_active_transcode_keys_locked(self) -> set[str]:
        return self.transcode_service.active_keys()

    def read_transcode_status(self, key: str) -> dict[str, Any]:
        return self.transcode_service.read_transcode_status(key)

    def write_transcode_status(self, key: str, value: dict[str, Any]) -> None:
        self.transcode_service.write_transcode_status(key, value)

    def transcode_status_payload(self, key: str, client_id: Any=None) -> dict[str, Any]:
        return self.transcode_playback.transcode_status_payload(key, client_id)

    def transcode_heartbeat_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.transcode_playback.transcode_heartbeat_payload(payload)

    def touch_transcode_activity(self, key: str) -> None:
        self.transcode_playback.touch_transcode_activity(key)

    def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.transcode_playback.stop_transcode_payload(payload)

    def start_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.transcode_playback.start_transcode_payload(payload)

    def bulk_upload_plan_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.upload_planning.bulk_upload_plan_payload(payload)

    def follow_requirements_default(self) -> str:
        return self.subscription_selection.follow_requirements_default()













    def _user_follow_id(self, user: dict[str, Any] | str) -> str:
        return _notification_rules.user_follow_id(user)

    def _user_follow_store(self, user: dict[str, Any] | str) -> dict[str, Any]:
        return self.follow_service._user_follow_store(user)

    def _user_follow_keys(self, user: dict[str, Any] | str) -> set[str]:
        return self.follow_service._user_follow_keys(user)

    def annotate_user_follows(self, payload: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
        return self.follow_service.annotate_user_follows(payload, user)

    def _set_user_follow_keys(
        self,
        user: dict[str, Any] | str,
        keys: list[str],
        record: dict[str, Any],
        *,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        return self.follow_service._set_user_follow_keys(user, keys, record, overwrite=overwrite)

    def _remove_user_follow_keys(self, user: dict[str, Any] | str, keys: list[str]) -> dict[str, Any]:
        return self.follow_service._remove_user_follow_keys(user, keys)

    def record_user_mikan_follow(
        self,
        user: dict[str, Any] | str,
        mikan_id: Any,
        title: str = "",
        *,
        source_job_id: str | None = None,
        overwrite: bool = True,
    ) -> None:
        return self.follow_service.record_user_mikan_follow(user, mikan_id, title, source_job_id=source_job_id, overwrite=overwrite)

    def remove_user_mikan_follow_if_job(self, user: dict[str, Any] | str, mikan_id: Any, job_id: str) -> None:
        return self.follow_service.remove_user_mikan_follow_if_job(user, mikan_id, job_id)

    # ------------------------------------------------------------------
    # 追番新集提醒: 每个刷新周期后扫描在追番剧的新落盘剧集, 追加进每用户
    # 通知 feed; 客户端轮询 /api/v1/notifications 后发系统通知(端上可关)。

    EPISODE_RELEASE_FEED_LIMIT = _NotificationService.EPISODE_RELEASE_FEED_LIMIT
    EPISODE_RELEASE_FEED_TTL_SECONDS = _NotificationService.EPISODE_RELEASE_FEED_TTL_SECONDS

    def episode_release_signature(self, episode_statuses: Any) -> tuple[list[float], str]:
        return _notification_rules.episode_release_signature(episode_statuses)

    def sweep_episode_release_notifications(self, payload: dict[str, Any]) -> None:
        return self.notification_service.sweep_episode_release_notifications(payload)

    def _append_episode_release_entries(self, follower_ids: list[str], item: dict[str, Any], episodes: list[float]) -> None:
        return self.notification_service._append_episode_release_entries(follower_ids, item, episodes)

    def notifications_payload(self, user: dict[str, Any]) -> dict[str, Any]:
        return self.notification_service.notifications_payload(user)

    def mark_notifications_read(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        return self.notification_service.mark_notifications_read(payload, user)

    def user_follow_payload(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        return self.follow_service.user_follow_payload(payload, user)



    def ensure_upload_targets_available(self, torrent_hashes: Iterable[str]) -> None:
        return self.upload_conflicts.ensure_available(torrent_hashes)

    def finalize_uploaded_qb_media(self, torrent_hashes: Iterable[str], *, save_path: str = "", reannounce: bool = False, execution_check: Callable[[], None] | None = None) -> list[str]:
        return self.upload_finalization.finalize_uploaded_qb_media(torrent_hashes, save_path=save_path, reannounce=reannounce, execution_check=execution_check)

    def _finalize_uploaded_qb_media_impl(
        self,
        torrent_hashes: Iterable[str],
        *,
        save_path: str = "",
        reannounce: bool = False,
    ) -> list[str]:
        return self.upload_finalization._finalize_uploaded_qb_media_impl(torrent_hashes, save_path=save_path, reannounce=reannounce)



    def smart_follow_queue(self) -> dict[str, Any]:
        return self.follow_queue.smart_follow_queue()

    def save_smart_follow_queue(self, queue: dict[str, Any]) -> None:
        return self.follow_queue.save_smart_follow_queue(queue)

    def public_smart_follow_queue(self) -> list[dict[str, Any]]:
        return self.follow_queue.public_smart_follow_queue()

    def add_smart_follow_wait(
        self,
        detail: dict[str, Any],
        requirements: str,
        filters: list[str],
        message: str,
    ) -> dict[str, Any]:
        return self.follow_queue.add_smart_follow_wait(detail, requirements, filters, message)

    def waiting_follow_response(
        self,
        detail: dict[str, Any],
        requirements: str,
        filters: list[str],
        candidates: list[dict[str, Any]],
        dry_run: bool,
        reason: str,
        parse_errors: list[str] | None = None,
        queue_if_waiting: bool = True,
    ) -> dict[str, Any]:
        return self.follow_queue.waiting_follow_response(detail, requirements, filters, candidates, dry_run, reason, parse_errors, queue_if_waiting)

    def process_smart_follow_queue(self, limit: int = 2) -> dict[str, Any]:
        return self.follow_queue.process_smart_follow_queue(limit)

    def _load_status_cache(self):
        return self.catalog_snapshot._load_status_cache()

    def _save_status_cache(self, payload: dict[str, Any], ts: float):
        return self.catalog_snapshot._save_status_cache(payload, ts)

    def start_background_refresh(self, force_refresh: bool=False):
        return self.catalog_snapshot.start_background_refresh(force_refresh)

    def start_mikan_prefetch(self) -> None:
        return self.subscription_browse.start_mikan_prefetch()

    def start_mikan_asset_prefetch(self, day: str | None=None, include_details: bool=True, detail_limit: int | None=None) -> bool:
        return self.subscription_browse.start_mikan_asset_prefetch(day, include_details, detail_limit)

    def start_mikan_items_prefetch(self, items: list[dict[str, Any]], include_details: bool=True) -> bool:
        return self.subscription_browse.start_mikan_items_prefetch(items, include_details)

    def _refresh_worker(self, force_refresh: bool):
        return self.catalog_snapshot._refresh_worker(force_refresh)

    def try_adopt_persisted_status(self):
        return self.catalog_snapshot.try_adopt_persisted_status()

    def status_snapshot(self, refresh_now: bool=False, force_refresh: bool=False):
        return self.catalog_snapshot.status_snapshot(refresh_now, force_refresh)

    def default_rss_filters(self) -> list[str]:
        return self.subscription_selection.default_rss_filters()

    def default_downloader_path(self) -> str:
        return self.configuration_service.default_downloader_path()

    def existing_rss_by_url(self) -> dict[str, dict[str, Any]]:
        return self.subscription_selection.existing_rss_by_url()

    def existing_mikan_subscriptions(self, mikan_id: int) -> list[dict[str, Any]]:
        return self.subscription_selection.existing_mikan_subscriptions(mikan_id)

    def mikan_calendar_payload(self, day: str | None=None, force_refresh: bool=False) -> dict[str, Any]:
        return self.subscription_browse.mikan_calendar_payload(day, force_refresh)

    def enrich_mikan_cards(self, cards: list[dict[str, Any]], limit: int=8, network: bool=True) -> list[dict[str, Any]]:
        return self.subscription_browse.enrich_mikan_cards(cards, limit, network)

    def mikan_search_payload(self, query: str, force_refresh: bool=False) -> dict[str, Any]:
        return self.subscription_browse.mikan_search_payload(query, force_refresh)

    def mikan_detail_payload(self, mikan_id: int, subgroup_id: int | None=None, force_refresh: bool=False) -> dict[str, Any]:
        return self.subscription_browse.mikan_detail_payload(mikan_id, subgroup_id, force_refresh)

    def refresh_mikan_payload(self) -> dict[str, Any]:
        return self.subscription_browse.refresh_mikan_payload()

    def ai_client(self) -> OpenAICompatClient:
        return OpenAICompatClient(self.app_settings.private_payload(), route_settings=self.settings)

    def resolve_low_confidence_episode_mappings(self, local: dict[str, Any], main_episodes: list[dict[str, Any]], special_episodes: list[dict[str, Any]], subject: dict[str, Any] | None) -> None:
        return self.episode_mapping.resolve_low_confidence_episode_mappings(local, main_episodes, special_episodes, subject)


    def summarize_background_job_error(self, job: dict[str, Any], payload: dict[str, Any], error_text: str) -> dict[str, Any]:
        return self.subscription_service.summarize_background_job_error(job, payload, error_text)

    def rss_payload_for_group(self, detail: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:
        return self.subscription_service.rss_payload_for_group(detail, group)

    def score_group_items(self, group: dict[str, Any], items: list[dict[str, Any]], requirements: str, filters: list[str] | None=None, target_episode: int | None=None, error: str | None=None) -> dict[str, Any]:
        return self.subscription_selection.score_group_items(group, items, requirements, filters, target_episode, error)

    def group_quality_candidates(self, detail: dict[str, Any], groups: list[dict[str, Any]], requirements: str, filters: list[str] | None=None) -> list[dict[str, Any]]:
        return self.subscription_selection.group_quality_candidates(detail, groups, requirements, filters)

    def ai_choose_follow_group(self, detail: dict[str, Any], candidates: list[dict[str, Any]], requirements: str) -> dict[str, Any] | None:
        return self.subscription_selection.ai_choose_follow_group(detail, candidates, requirements)

    def sanitize_ai_ab_data(self, value: dict[str, Any], detail: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:
        return self.subscription_service.sanitize_ai_ab_data(value, detail, group)

    def ai_translate_ab_analysis(self, detail: dict[str, Any], group: dict[str, Any], rss: dict[str, Any], items: list[dict[str, Any]], requirements: str, parse_error: str) -> dict[str, Any] | None:
        return self.subscription_service.ai_translate_ab_analysis(detail, group, rss, items, requirements, parse_error)

    def prepare_ab_bangumi_data(self, data: dict[str, Any], detail: dict[str, Any], group: dict[str, Any], filters: list[str]) -> dict[str, Any]:
        return self.subscription_service.prepare_ab_bangumi_data(data, detail, group, filters)

    def submit_subscription(self, data: dict[str, Any], rss: dict[str, Any]) -> dict[str, Any]:
        return self.subscription_service.submit_subscription(data, rss)

    def subscribe_mikan_payload(self, payload: dict[str, Any], *, execution_check: Callable[[], None] | None=None, begin_commit: Callable[[], None] | None=None) -> dict[str, Any]:
        with _domain_execution_scope(execution_check, begin_commit):
            return self.subscription_service.subscribe_mikan_payload(payload, execution_check=execution_check, begin_commit=begin_commit)

    def _subscribe_mikan_payload_impl(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.subscription_service._subscribe_mikan_payload_impl(payload)

    def ab_bangumi_row(self, bangumi_id: int) -> dict[str, Any]:
        return self.download_service.ab_bangumi_row(bangumi_id)

    def replacement_context(self, bangumi_id: int) -> tuple[dict[str, Any], int, int | None, dict[str, Any]]:
        return self.download_service.replacement_context(bangumi_id)

    def replacement_history(self, bangumi_id: int) -> dict[str, Any]:
        return self.replacement_records.replacement_history(bangumi_id)

    def manual_uploads(self) -> dict[str, Any]:
        return self.upload_installation.manual_uploads()

    def record_manual_upload(self, target: Path, size: int, filename: str, torrent_hash: str | None=None, validation: dict[str, Any] | None=None) -> None:
        return self.upload_installation.record_manual_upload(target, size, filename, torrent_hash, validation)

    @property
    def media_upload_journal_dir(self) -> Path:
        return self.upload_installation.media_upload_journal_dir

    @property
    def media_lock_dir(self) -> Path:
        return self.upload_installation.media_upload_journal_dir.parent / '.ab-media-locks'

    @staticmethod
    def media_file_identity(path: Path) -> tuple[int, int, int, int]:
        return _upload_installation.file_identity(path)

    @staticmethod
    def media_journal_identity(raw: Any) -> tuple[int, int, int, int] | None:
        return _upload_installation.UploadInstallationService.media_journal_identity(raw)

    def safe_media_journal_path(self, raw: Any) -> Path:
        return self.upload_installation.safe_media_journal_path(raw)

    def write_media_upload_journal(self, path: Path, value: dict[str, Any]) -> None:
        return self.upload_installation.write_media_upload_journal(path, value)

    def media_target_thread_lock(self, target: Path) -> threading.RLock:
        return self.upload_installation.files.thread_lock(target)

    def media_target_lock(self, target: Path) -> Iterator[None]:
        return self.upload_installation.media_target_lock(target)

    def replay_media_upload_record(self, journal: dict[str, Any], target: Path) -> None:
        return self.upload_installation.replay_media_upload_record(journal, target)

    def recover_media_upload_journal(self, journal_path: Path) -> bool:
        return self.upload_installation.recover_media_upload_journal(journal_path)

    def recover_interrupted_media_uploads(self) -> int:
        return self.upload_installation.recover_interrupted_media_uploads()

    def install_uploaded_media(self, target: Path, temporary: Path, filename: str, *, torrent_hash: str | None=None, validation: dict[str, Any] | None=None) -> None:
        return self.upload_installation.install_uploaded_media(target, temporary, filename, torrent_hash=torrent_hash, validation=validation)

    @staticmethod
    def write_uploaded_stream(temporary: Path, content_length: int, stream: Any) -> int:
        return _upload_installation.write_uploaded_stream(temporary, content_length, stream)

    def pause_qb_tasks_for_media_replace(self, torrent_hashes: Iterable[str]) -> list[str]:
        return self.upload_finalization.pause_qb_tasks_for_media_replace(torrent_hashes)

    def finish_qb_media_replace(self, torrent_hashes: Iterable[str]) -> list[str]:
        return self.upload_finalization.finish_qb_media_replace(torrent_hashes)

    def resume_qb_if_media_unchanged(
        self,
        torrent_hashes: Iterable[str],
        target: Path,
        existed_before: bool,
        identity_before: tuple[int, int, int, int] | None,
    ) -> None:
        return self.upload_finalization.resume_qb_if_media_unchanged(torrent_hashes, target, existed_before, identity_before)

    def record_replacement_history(
        self,
        ab: dict[str, Any],
        group: dict[str, Any],
        submitted: list[dict[str, Any]],
    ) -> None:
        return self.replacement_records.record_replacement_history(ab, group, submitted)

    def subtitle_info_for(self, ab: dict[str, Any]) -> dict[str, Any]:
        return self.replacement_records.subtitle_info_for(ab)

    def replacement_history_sources(self, ab: dict[str, Any]) -> list[dict[str, Any]]:
        return self.replacement_records.replacement_history_sources(ab)

    def replacement_options_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.download_service.replacement_options_payload(payload)

    def replacement_sources(self, ab: dict[str, Any], group: dict[str, Any], episodes: list[int], filters: list[str], total_episodes: int | None=None) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
        return self.download_service.replacement_sources(ab, group, episodes, filters, total_episodes)

    def initial_sources_for_group(self, group: dict[str, Any], requirements: str, filters: list[str], force_refresh: bool=False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.subscription_selection.initial_sources_for_group(group, requirements, filters, force_refresh)

    def initial_sources_across_candidates(self, candidates: list[dict[str, Any]], requirements: str, filters: list[str], *, preferred_group_id: int, limit: int=INITIAL_FOLLOW_DOWNLOAD_LIMIT) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self.subscription_selection.initial_sources_across_candidates(candidates, requirements, filters, preferred_group_id=preferred_group_id, limit=limit)

    def public_download_plan(self, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self.subscription_service.public_download_plan(sources)

    def add_download_source_to_qb(self, *, source_url: str | None, magnet: str | None, title: str | None, info_hash: str | None, save_path: str) -> dict[str, Any]:
        return self.download_service.add_download_source_to_qb(source_url=source_url, magnet=magnet, title=title, info_hash=info_hash, save_path=save_path)

    def wait_for_qb_hash(self, info_hash: str | None, timeout: float=5.0) -> dict[str, Any] | None:
        return self.download_service.wait_for_qb_hash(info_hash, timeout)

    def finalize_qb_download(self, info_hash: str | None, save_path: str, *, force_start: bool=False) -> dict[str, Any]:
        return self.download_service.finalize_qb_download(info_hash, save_path, force_start=force_start)

    def fallback_metadata_download_with_torrent(self, *, source_url: str | None, title: str | None, info_hash: str | None, save_path: str) -> dict[str, Any]:
        return self.download_service.fallback_metadata_download_with_torrent(source_url=source_url, title=title, info_hash=info_hash, save_path=save_path)

    def ensure_initial_downloads(self, sources: list[dict[str, Any]], save_path: str, dry_run: bool=False) -> dict[str, Any]:
        return self.download_service.ensure_initial_downloads(sources, save_path, dry_run)

    def submit_replacement_source(self, source: dict[str, Any], save_path: str, dry_run: bool) -> dict[str, Any]:
        return self.download_service.submit_replacement_source(source, save_path, dry_run)

    def replacement_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.download_service.replacement_download_payload(payload)

    def upload_for_torrent(self, torrent_hash: str, filename: str, content_length: int, stream: Any, overwrite: bool=True, confirm_size_mismatch: bool=False, conflict_policy: str='replace', validation: dict[str, Any] | None=None) -> dict[str, Any]:
        return self.upload_execution.upload_for_torrent(torrent_hash, filename, content_length, stream, overwrite, confirm_size_mismatch, conflict_policy, validation)

    def cached_retry_source(self, bangumi_id: int, episode: int, source_url: str | None, source_hash: str | None) -> dict[str, Any] | None:
        return self.download_service.cached_retry_source(bangumi_id, episode, source_url, source_hash)

    def rss_source_context(self, bangumi_id: int, episode: int, source_url: str | None=None, source_hash: str | None=None) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.download_service.rss_source_context(bangumi_id, episode, source_url, source_hash)

    def source_upload_context(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.upload_planning.source_upload_context(payload)

    def upload_for_source(self, payload: dict[str, Any], filename: str, content_length: int, stream: Any, overwrite: bool=True, confirm_size_mismatch: bool=False, conflict_policy: str='replace', validation: dict[str, Any] | None=None) -> dict[str, Any]:
        return self.upload_execution.upload_for_source(payload, filename, content_length, stream, overwrite, confirm_size_mismatch, conflict_policy, validation)

    def upload_for_episode_file(self, bangumi_id: int, episode: int, filename: str, content_length: int, stream: Any, conflict_policy: str='replace', validation: dict[str, Any] | None=None) -> dict[str, Any]:
        return self.upload_execution.upload_for_episode_file(bangumi_id, episode, filename, content_length, stream, conflict_policy, validation)

    def torrent_context(self, torrent_id: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
        return self.download_service.torrent_context(torrent_id)

    def prepare_existing_qb_retry(self, info_hash: str | None, save_path: str) -> dict[str, Any]:
        return self.download_service.prepare_existing_qb_retry(info_hash, save_path)

    def retry_download(self, torrent_id: int, dry_run: bool=False) -> dict[str, Any]:
        return self.download_service.retry_download(torrent_id, dry_run)

    def retry_download_from_source(self, bangumi_id: int, episode: int, source_url: str | None=None, source_hash: str | None=None, dry_run: bool=False) -> dict[str, Any]:
        return self.download_service.retry_download_from_source(bangumi_id, episode, source_url, source_hash, dry_run)

    def retry_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.download_service.retry_download_payload(payload)

    def load_ab(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        return self.catalog_seed.load_ab()

    def choose_subject(self, ab: dict[str, Any], overrides: dict[str, Any], force_refresh: bool) -> dict[str, Any] | None:
        return self.catalog_matching.choose_subject(ab, overrides, force_refresh)

    def build(self, force_refresh: bool = False) -> dict[str, Any]:
        return self.catalog_builder.build(force_refresh)


def state_counts(qb_torrents: list[dict[str, Any]]) -> dict[str, int]:
    return _catalog_projection.state_counts(qb_torrents)


def unresolved_active_qb(active_qb: list[dict[str, Any]], episode_statuses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _catalog_projection.unresolved_active_qb(active_qb, episode_statuses)


def completed_local_qb_hashes(episode_statuses: list[dict[str, Any]]) -> set[str]:
    return _catalog_projection.completed_local_qb_hashes(episode_statuses)


def compact_qb(qb: dict[str, Any]) -> dict[str, Any]:
    return _catalog_projection.compact_qb(qb)


def compact_torrent(row: dict[str, Any], qb_by_hash: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return _catalog_projection.compact_torrent(row, qb_by_hash)




class Handler(_compatibility_handler.CompatibilityHandler):
    """Standalone import/launch facade with fixed bindings to the new domains."""
    monitor: Monitor
    auth: AuthStore

    @property
    def services(self) -> _CompatibilityCapabilities:
        monitor = self.monitor
        return _CompatibilityCapabilities(
            web_auth=self.auth, update_user=self.auth.update_user,
            traffic=_TrafficAccounting(self.auth.traffic_remaining_bytes, self.auth.record_traffic),
            configuration=monitor.configuration_service, catalog=monitor.catalog_snapshot,
            follows=monitor.follow_service, browse=monitor.subscription_browse,
            subscriptions=monitor.subscription_service, downloads=monitor.download_service,
            planning=monitor.upload_planning, uploads=monitor.upload_execution,
            sources=monitor.playback_sources, video_meta=monitor.presentation_service.video_meta_payload,
            subtitles=monitor.subtitles, opensubtitles=monitor.opensubtitles_service, fonts=monitor.font_catalog,
            transcodes=monitor.transcode_playback, transcode_store=monitor.transcode_service.sessions,
            jobs=_CompatibilityJobs(monitor.jobs_payload, monitor.job_action_payload,
                                    monitor.enqueue_subscribe_job, monitor.enqueue_upload_finalize_job),
            static_root=lambda: monitor.settings.static_dir,
            private_paths=lambda: tuple(_INTERNAL_PATH_PREFIXES))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    settings = Settings.from_env()
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port

    settings.cache_path.parent.mkdir(parents=True, exist_ok=True)
    settings.status_cache_path.parent.mkdir(parents=True, exist_ok=True)
    settings.auth_path.parent.mkdir(parents=True, exist_ok=True)
    settings.app_settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings.static_dir.mkdir(parents=True, exist_ok=True)
    settings.transcode_dir.mkdir(parents=True, exist_ok=True)
    Handler.auth = AuthStore(settings.auth_path)
    Handler.monitor = Monitor(settings)
    Handler.monitor.start_background_refresh(force_refresh=False)
    Handler.monitor.start_mikan_prefetch()

    class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    with ThreadingServer((settings.host, settings.port), Handler) as server:
        print(f"ab-bangumi-monitor {APP_VERSION} listening on {settings.host}:{settings.port}")
        server.serve_forever()


if __name__ == "__main__":
    main()
