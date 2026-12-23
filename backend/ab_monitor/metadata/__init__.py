"""Independent Bangumi metadata domain (元数据与检索域).

对外出口: 数据契约、端口、Provider 适配器与元数据服务。本包不依赖旧
Monitor 核心; 旧核心经 ab_bangumi_monitor.BangumiClient 兼容门面借用本域,
现代运行时在 integrations/legacy.py 组装时直接持有服务实例。
"""
from __future__ import annotations

from .contracts import (
    CALENDAR_CACHE_KEY,
    CREDITS_TTL_SECONDS,
    EPISODE_PAGE_SIZE,
    PERSON_TTL_SECONDS,
    TAG_SEARCH_LIMIT,
    TAG_SEARCH_MAX_TAGS,
    CalendarDay,
    CharacterRow,
    EpisodeRow,
    PersonCharacterRow,
    PersonRow,
    PersonSubjectRelation,
    RelatedSubjectRow,
    SubjectRow,
    SubjectSearchResult,
)
from .ports import BangumiConfiguration, Clock, MetadataCache, MetadataExecution, MetadataNetwork, SystemClock
from .provider import BANGUMI_USER_AGENT, BangumiProvider, JsonTransport
from .service import SWR_FAILURE_BACKOFF_SECONDS, BangumiMetadataService

__all__ = [
    "BANGUMI_USER_AGENT",
    "CALENDAR_CACHE_KEY",
    "CREDITS_TTL_SECONDS",
    "EPISODE_PAGE_SIZE",
    "PERSON_TTL_SECONDS",
    "SWR_FAILURE_BACKOFF_SECONDS",
    "TAG_SEARCH_LIMIT",
    "TAG_SEARCH_MAX_TAGS",
    "BangumiConfiguration",
    "BangumiMetadataService",
    "BangumiProvider",
    "CalendarDay",
    "CharacterRow",
    "Clock",
    "EpisodeRow",
    "JsonTransport",
    "MetadataCache",
    "MetadataExecution",
    "MetadataNetwork",
    "PersonCharacterRow",
    "PersonRow",
    "PersonSubjectRelation",
    "RelatedSubjectRow",
    "SubjectRow",
    "SubjectSearchResult",
    "SystemClock",
]
