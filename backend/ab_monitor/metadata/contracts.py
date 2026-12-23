"""Data contracts for the Bangumi metadata domain.

契约原则: 返回值保持 provider 原生 JSON 形状(条目/章节/人物行), 迁移前后
逐字节一致; TypedDict 只固化字段承诺, 不做运行时重塑。服务层的规范化仅限
isinstance 级别的形状防护(非列表收敛为空列表等), 与迁移前相同。

编号语义(不可破坏): 条目/人物以 provider 数字 ID 为键; 章节行的 sort/ep 是
provider 编号, 与资源/播放键 episode、provider 官方编号 official_episode、
展示编号 display_episode 是三套体系, 展示编号绝不能作为播放、下载或进度键。
"""
from __future__ import annotations

from typing import Any, TypedDict

# 缓存命名空间与键: 与迁移前完全一致, 历史缓存直接可读。
NAMESPACE_SUBJECTS = "subjects"
NAMESPACE_EPISODES = "episodes"
NAMESPACE_SEARCH = "search"
NAMESPACE_SEARCH_BY_TAG = "search_by_tag"
NAMESPACE_PERSON_SEARCH = "person_search"
NAMESPACE_CALENDAR = "bgm_calendar"
NAMESPACE_CHARACTERS = "bangumi_characters"
NAMESPACE_SUBJECT_PERSONS = "bangumi_subject_persons"
NAMESPACE_RELATED_SUBJECTS = "related_subjects"
NAMESPACE_PERSON = "bangumi_person"
NAMESPACE_PERSON_SUBJECTS = "bangumi_person_subjects"
NAMESPACE_PERSON_CHARACTERS = "bangumi_person_characters"

# 日历是全局单键; 稳定关系(演职员/人物)沿用 365 天 TTL。
CALENDAR_CACHE_KEY = "home"
CREDITS_TTL_SECONDS = 365 * 24 * 60 * 60
PERSON_TTL_SECONDS = 365 * 24 * 60 * 60

EPISODE_PAGE_SIZE = 100
TAG_SEARCH_LIMIT = 50
TAG_SEARCH_MAX_TAGS = 3


class SubjectRow(TypedDict, total=False):
    id: int
    name: str
    name_cn: str
    date: str
    eps: int
    total_episodes: int
    type: int
    images: dict[str, Any]
    rating: dict[str, Any]
    platform: dict[str, Any]
    infobox: list[dict[str, Any]]
    tags: list[dict[str, Any]]


class EpisodeRow(TypedDict, total=False):
    id: int
    subject_id: int
    ep: float
    sort: float
    type: int
    name: str
    name_cn: str
    airdate: str
    comment: int
    duration: str


class CharacterRow(TypedDict, total=False):
    """条目角色行(GET /v0/subjects/{id}/characters, RelatedCharacter)。"""

    id: int
    name: str
    summary: str
    type: int
    images: dict[str, Any]
    relation: str
    actors: list[dict[str, Any]]


class PersonRow(TypedDict, total=False):
    id: int
    name: str
    type: int
    career: list[str]
    images: dict[str, Any]
    summary: str


class PersonCharacterRow(TypedDict, total=False):
    """人物角色行(GET /v0/persons/{id}/characters, PersonCharacter)。"""

    id: int
    name: str
    type: int
    images: dict[str, Any]
    staff: str
    subject_id: int
    subject_type: int
    subject_name: str
    subject_name_cn: str


class PersonSubjectRelation(TypedDict, total=False):
    """人物参与作品行(GET /v0/persons/{id}/subjects, v0_RelatedSubject)。

    官方 v0 schema 是扁平行: 职位字段为 staff, 封面为单字符串 image,
    没有 date, 也没有嵌套 subject —— 与条目相关作品行是两种形状。
    """

    id: int
    type: int
    staff: str
    eps: str
    name: str
    name_cn: str
    image: str


class RelatedSubjectRow(TypedDict, total=False):
    """条目相关作品行(GET /v0/subjects/{id}/subjects, v0_subject_relation)。

    同样是扁平行: 有 name/name_cn/images(dict)/relation, 没有 date,
    没有嵌套 subject。
    """

    id: int
    type: int
    name: str
    name_cn: str
    images: dict[str, Any]
    relation: str


class CalendarDay(TypedDict, total=False):
    weekday: dict[str, Any]
    items: list[SubjectRow]


class SubjectSearchResult(TypedDict, total=False):
    data: list[dict[str, Any]]
    total: int
    limit: int
    offset: int
