from __future__ import annotations

import html
import logging
import os
import re
import subprocess
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, ClassVar, cast

from ..capabilities.agent import AgentCoverCapabilities
from ..jobs import JobActor, resolve_job_capabilities
from ..rules.download_paths import series_save_directory
from ..rules.episodes import extract_episode_number, extract_special_episode_number
from ..rules.resources import resource_episode
from ..rules.sources import torrent_hash_from_url
from ..rules.torrent_metadata import verify_magnet_source, verify_torrent_source
from ..services.quark import QuarkCliError
from . import release_evidence as proof
from .contracts import AgentToolContext, AgentToolRegistry, AgentToolSpec
from .download_target import (
    DownloadTarget,
    files_conflict,
    qb_conflict,
    resolve_tool_target,
    scoped_candidates,
    web_title,
)
from .download_trial import TrialResult, run_download_trial
from .netdisk_backfill_tool import QuarkNetdiskBackfillTool
from .network import (
    MAGNET_PATTERN,
    WEB_PAGE_MAX_BYTES,
    SafeLinkParser,
    fetch_public_bytes,
    validate_public_url,
    validate_quark_share_url,
)
from .presentation import _clean_text
from .quark_netdisk_tools import QuarkNetdiskFetchTool
from .release_selection import (
    annotate_resource_row,
    classify_release,
    fallback_guidance,
    select_download_candidates,
)
from .scrape_review_tools import ListScrapeReviewsTool as ListScrapeReviewsTool
from .scrape_review_tools import ResolveScrapeReviewTool as ResolveScrapeReviewTool
from .work_identity import _base_work_title, _normalized

CleanText = Callable[[Any, int], str]
NormalizeText = Callable[[Any], str]

LOG = logging.getLogger("ab_monitor.agent_tools")

# 卡死/异常的 qB 任务状态: 长时间零速度的候选死种(metadata 卡住, 无人做种, 出错)。
DOWNLOAD_ISSUE_STATES = {"stalledDL", "metaDL", "error", "missingFiles"}

_DL_TEST_WINDOW_SECONDS = 15.0
_DL_TEST_POLL_STEP_SECONDS = 5.0
_DL_TEST_CANDIDATES = 5


def _magnet_info_hash(url: str) -> str:
    try:
        return verify_magnet_source(url)
    except ValueError:
        return ""


def _valid_agent_download_url(url: str) -> bool:
    """Only magnets or public .torrent links may be submitted from web results."""
    value = str(url or "").strip()
    if value.lower().startswith("magnet:"):
        return bool(_magnet_info_hash(value))
    if not urllib.parse.urlsplit(value).path.lower().endswith(".torrent"):
        return False
    try:
        validate_public_url(value)
    except Exception:
        return False
    return True


def _candidate_matches_work(url: str, query: str, season: int) -> bool:
    try:
        return DownloadTarget.resolve(query, {"season": season}, "", "").accepts(web_title(url))
    except ValueError:
        return False


def _torrent_info_hash(data: bytes, source_url: str = "", redirected_url: str = "") -> str:
    try:
        return verify_torrent_source(
            data, torrent_hash_from_url(source_url), torrent_hash_from_url(redirected_url)
        ).qb_id
    except ValueError:
        return ""


def _task_magnet(task: Mapping[str, Any]) -> str:
    """Build a clean magnet (xt+dn only) for a qB task row.

    优先用 qB 的 magnet_uri 剥掉 tracker/peer 参数(私有站 tracker 含个人
    passkey, 不能进对话); magnet_uri 缺失或过长时用 infohash+名称自造。
    """
    infohash = str(task.get("hash") or "").strip().lower()
    name = str(task.get("name") or "").strip()
    raw = str(task.get("magnet_uri") or "").strip()
    if not raw or len(raw) > 600 or "tr=" in raw:
        if not infohash:
            return ""
        raw = f"magnet:?xt=urn:btih:{infohash}" + (f"&dn={urllib.parse.quote(name)}" if name else "")
    # 剥 tr=/ws=/xs= 等参数: 只保留 xt 与 dn。
    keep = [
        part
        for part in raw.removeprefix("magnet:?").split("&")
        if part.startswith(("xt=", "dn="))
    ]
    return "magnet:?" + "&".join(keep) if keep else raw


def collect_download_issues(items: Any) -> list[dict[str, Any]]:
    """Scan snapshot items for episodes a download-repair flow could act on.

    修复提案只复用产品已验证的原语(缺集 + 已核验补源来源 = can_retry_download)。
    卡死但暂无可续来源的任务仍会列出(issue=stalled_task), 供模型如实解释并
    指引用户走人工换源; 健康任务与已完成集不进入结果。
    """
    rows: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        try:
            bangumi_id = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not bangumi_id or not title:
            continue
        for status in item.get("episode_statuses") or []:
            if not isinstance(status, dict):
                continue
            bad_tasks: list[dict[str, Any]] = []
            for qb in status.get("qb_tasks") or []:
                if not isinstance(qb, dict):
                    continue
                state = str(qb.get("state") or "")
                try:
                    progress = float(qb.get("progress") or 0)
                    dlspeed = float(qb.get("dlspeed") or 0)
                except (TypeError, ValueError):
                    continue
                if state in DOWNLOAD_ISSUE_STATES and progress < 0.999 and dlspeed <= 0:
                    bad_tasks.append(qb)
            retry_available = bool(status.get("can_retry_download"))
            note = str(status.get("retry_unavailable_reason") or "")
            if not bad_tasks and not (str(status.get("status") or "") == "missing" and (retry_available or note)):
                continue
            # priority: 0=卡死任务 1=可补源缺集(可生成修复提案) 2=暂无来源缺集(仅如实汇报)。
            # 行保持精简(qb 名/hash 不给模型)以便工具结果预算内装下全量清单。
            rows.append(
                {
                    "issue": "stalled_task" if bad_tasks else "missing_episode",
                    "priority": 0 if bad_tasks else (1 if retry_available else 2),
                    "bangumi_id": bangumi_id,
                    "title": title,
                    "episode": status.get("episode"),
                    "retry_available": retry_available,
                    "note": note,
                }
            )
    rows.sort(key=lambda row: int(row.get("priority") or 0))
    # 全局坏集修复需要看到全部问题行; 工具自带 _result_budget 放宽截断
    return rows[:48]


@dataclass(slots=True)
class SearchBangumiTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_bangumi",
        description="在 Bangumi 按标题或关键词搜索动画条目，返回条目 id、中日文名、评分、年份与简介。找候选首选。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "作品名或题材关键词"}},
            "required": ["query"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        payload = context.runtime.research.metadata.search_subject(str(arguments.get("query") or "")) or {}
        rows: list[dict[str, Any]] = []
        for item in (payload.get("data") or [])[:8]:
            if not isinstance(item, dict):
                continue
            subject_id = int(item.get("id") or 0)
            if subject_id:
                context.seen["bangumi"].add(subject_id)
            raw_rating = item.get("rating")
            rating = raw_rating if isinstance(raw_rating, dict) else {}
            rows.append(
                {
                    "bangumi_subject_id": subject_id,
                    "name": self.clean_text(item.get("name"), 160),
                    "name_cn": self.clean_text(item.get("name_cn"), 160),
                    "rating": rating.get("score"),
                    "rating_total": rating.get("total"),
                    "cover": (item.get("images") or {}).get("large") if isinstance(item.get("images"), dict) else "",
                    "year": str(item.get("date") or "")[:4] or None,
                    "summary": self.clean_text(item.get("summary"), 140),
                }
            )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class SearchMikanTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_mikan",
        description="在 Mikan 搜索字幕组发布条目，用于确认作品是否有可订阅下载源，返回 mikan/bangumi id。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "作品名"}},
            "required": ["query"],
        },
        required_permission="mikan.browse",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        payload = context.runtime.research.metadata.search_mikan(str(arguments.get("query") or "")) or {}
        rows: list[dict[str, Any]] = []
        for item in (payload.get("items") or [])[:8]:
            if not isinstance(item, dict):
                continue
            mikan_id = int(item.get("id") or 0)
            if mikan_id:
                context.seen["mikan"].add(mikan_id)
            raw_bangumi = item.get("bangumi")
            bangumi = raw_bangumi if isinstance(raw_bangumi, dict) else {}
            subject_id = int(bangumi.get("id") or 0)
            if subject_id:
                context.seen["bangumi"].add(subject_id)
            rows.append(
                {
                    "mikan_id": mikan_id,
                    "bangumi_subject_id": subject_id or None,
                    "title": self.clean_text(item.get("title"), 160),
                    "cover": item.get("cover") or item.get("image_local") or item.get("image") or "",
                    "rating": bangumi.get("score") or bangumi.get("rating_score"),
                    "rating_total": bangumi.get("total") or bangumi.get("rating_total"),
                }
            )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class SearchLocalLibraryTool:
    clean_text: CleanText
    normalized: NormalizeText
    spec = AgentToolSpec(
        name="search_local_library",
        description="搜索本地片库，确认作品是否已收藏。注意：列表命中只代表已订阅/已入库，能否直接观看要看 playable_episodes（可播集数）是否大于 0。用户要求不在片库时用于排除。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "作品名关键词"}},
            "required": ["query"],
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        needle = self.normalized(arguments.get("query"))
        rows: list[dict[str, Any]] = []
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if not isinstance(item, dict):
                continue
            title = self.clean_text(item.get("title"), 160)
            if needle and needle not in self.normalized(title) and self.normalized(title) not in needle:
                continue
            local_id = int(item.get("id") or 0)
            if local_id:
                context.seen["local"].add(local_id)
            raw_tv = item.get("bangumi_tv")
            bangumi_tv = raw_tv if isinstance(raw_tv, dict) else {}
            raw_subject = bangumi_tv.get("subject")
            subject = raw_subject if isinstance(raw_subject, dict) else {}
            rows.append(
                {
                    "local_id": local_id,
                    "title": title,
                    "bangumi_subject_id": int(subject.get("id") or 0) or None,
                    "season": item.get("season"),
                    "year": str(subject.get("date") or subject.get("air_date") or "")[:4] or None,
                    "rating": (subject.get("rating") or {}).get("score") if isinstance(subject.get("rating"), dict) else None,
                    "cover": item.get("cover") or "",
                    # 列表命中≠可直接观看: 模型必须按可播集数说话。
                    "playable_episodes": sum(
                        1
                        for status in item.get("episode_statuses") or []
                        if isinstance(status, dict) and (status.get("playable") or status.get("local_files"))
                    ),
                    "summary": self.clean_text(subject.get("summary"), 200),
                }
            )
            if len(rows) >= 8:
                break
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class FindRelatedBangumiTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="find_related_bangumi",
        description="按 Bangumi 条目 id 获取相关作品列表（续作、前传、外传、同类推荐等）及每部的关系。从用户喜欢的作品出发做相似扩展的首选工具；返回的条目需配合 get_bangumi_subject 核实评分与简介。",
        parameters={
            "type": "object",
            "properties": {"subject_id": {"type": "integer", "description": "种子作品的 Bangumi 条目 id"}},
            "required": ["subject_id"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for item in (context.runtime.research.metadata.related_subjects(int(arguments.get("subject_id") or 0)) or [])[:12]:
            if not isinstance(item, dict):
                continue
            subject_id = int(item.get("id") or 0)
            if subject_id:
                context.seen["bangumi"].add(subject_id)
            rows.append(
                {
                    "bangumi_subject_id": subject_id,
                    "name": self.clean_text(item.get("name"), 160),
                    "name_cn": self.clean_text(item.get("name_cn"), 160),
                    "relation": self.clean_text(item.get("relation"), 40),
                    # v0_subject_relation 无 date 字段, 相关作品的年份只能靠
                    # get_bangumi_subject 二次核实, 这里不输出恒空的 year。
                    "cover": (item.get("images") or {}).get("large") if isinstance(item.get("images"), dict) else "",
                }
            )
        return {"ok": True, "results": rows}


def extract_subject_aliases(subject: Mapping[str, Any]) -> list[str]:
    """从 Bangumi infobox 提取别名(日文名/罗马音/简称等), 供冷门番多变体检索。

    infobox 的「别名」值可能是字符串, 也可能是 [{"v": "..."}, ...] 列表;
    两种形态都解析, 去重去空, 保持原始顺序。
    """
    infobox = subject.get("infobox")
    if not isinstance(infobox, list):
        return []
    raw: list[Any] = []
    for field in infobox:
        if not isinstance(field, dict):
            continue
        if str(field.get("key") or "") not in {"别名", "別名", "别名1"}:
            continue
        value = field.get("value")
        if isinstance(value, list):
            raw.extend(item.get("v") if isinstance(item, dict) else item for item in value)
        elif isinstance(value, str):
            raw.append(value)
    aliases: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if not text or len(text) > 80 or text in seen:
            continue
        seen.add(text)
        aliases.append(text)
    return aliases[:8]


@dataclass(slots=True)
class GetBangumiSubjectTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="get_bangumi_subject",
        description="按 Bangumi 条目 id 获取详情（集数、日期、评分、简介、题材标签），用于核实候选；tags 可用于归纳作品氛围或派生检索关键词。截图找番时传 with_cover=true 可额外获得条目封面图，与用户截图比对画面风格。",
        parameters={
            "type": "object",
            "properties": {
                "subject_id": {"type": "integer"},
                "with_cover": {"type": "boolean", "description": "附带条目封面图（截图找番比对用，默认 false）"},
            },
            "required": ["subject_id"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        subject = context.runtime.research.metadata.subject(int(arguments.get("subject_id") or 0), False) or {}
        if subject.get("id"):
            context.seen["bangumi"].add(int(subject["id"]))
        raw_rating = subject.get("rating")
        rating = raw_rating if isinstance(raw_rating, dict) else {}
        raw_images = subject.get("images")
        images = raw_images if isinstance(raw_images, dict) else {}
        tags = [
            {"name": self.clean_text(tag.get("name"), 40), "count": int(tag.get("count") or 0)}
            for tag in (subject.get("tags") or [])[:8]
            if isinstance(tag, dict) and self.clean_text(tag.get("name"), 40)
        ]
        result: dict[str, Any] = {
            "ok": True,
            "subject": {
                "bangumi_subject_id": int(subject.get("id") or 0) or None,
                "name": self.clean_text(subject.get("name"), 160),
                "name_cn": self.clean_text(subject.get("name_cn"), 160),
                "rating": rating.get("score"),
                "rating_total": rating.get("total"),
                "cover": images.get("large") or "",
                "year": str(subject.get("date") or "")[:4] or None,
                "eps": subject.get("eps"),
                "date": str(subject.get("date") or ""),
                "tags": tags,
                "aliases": extract_subject_aliases(subject),
                "summary": self.clean_text(subject.get("summary"), 200),
            },
        }
        if arguments.get("with_cover"):
            # 截图找番: 附带缩小的封面图供模型与用户截图比对画面。
            cover_image = _subject_cover_data_url(
                context.runtime.research.covers,
                str(images.get("large") or images.get("common") or images.get("medium") or ""),
            )
            if cover_image:
                result["cover_image"] = cover_image
        return result


def _subject_cover_data_url(covers: AgentCoverCapabilities, remote_url: str) -> str:
    """拉取条目封面并缩到 240px 宽, 返回 data URL; 失败返回空串。"""
    if not remote_url:
        return ""
    try:
        if not covers.prefetch(remote_url):
            return ""
        path = covers.image_path(remote_url)
        ffmpeg = covers.ffmpeg_path() or "ffmpeg"
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
             "-vf", "scale='min(240,iw)':-2", "-q:v", "6", "-f", "image2", "pipe:1"],
            capture_output=True, timeout=20, check=False,
        )
        if result.returncode != 0 or not result.stdout:
            return ""
        import base64 as _base64

        return "data:image/jpeg;base64," + _base64.b64encode(result.stdout).decode("ascii")
    except Exception:
        return ""


@dataclass(slots=True)
class BrowseAiringCalendarTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="browse_airing_calendar",
        description="获取每周放送中的新番时刻表（按星期分组、含评分年份），用于回答「最近/这个季度有什么在放、周几有什么新番」。",
        parameters={"type": "object", "properties": {}},
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for day in context.runtime.research.metadata.calendar() or []:
            if not isinstance(day, dict):
                continue
            raw_weekday = day.get("weekday")
            weekday = raw_weekday if isinstance(raw_weekday, dict) else {}
            weekday_cn = self.clean_text(weekday.get("cn"), 12)
            items = [item for item in (day.get("items") or []) if isinstance(item, dict)]

            def rating_score(row: dict[str, Any]) -> float:
                raw_rating = row.get("rating")
                rating = raw_rating if isinstance(raw_rating, dict) else {}
                try:
                    return float(rating.get("score") or 0)
                except (TypeError, ValueError):
                    return 0.0

            items.sort(key=rating_score, reverse=True)
            for item in items[:4]:
                subject_id = int(item.get("id") or 0)
                if subject_id:
                    context.seen["bangumi"].add(subject_id)
                raw_rating = item.get("rating")
                rating = raw_rating if isinstance(raw_rating, dict) else {}
                rows.append(
                    {
                        "bangumi_subject_id": subject_id,
                        "weekday": weekday_cn,
                        "name": self.clean_text(item.get("name"), 120),
                        "name_cn": self.clean_text(item.get("name_cn"), 120),
                        "rating": rating.get("score"),
                        "rating_total": rating.get("total"),
                        "year": str(item.get("air_date") or item.get("date") or "")[:4] or None,
                        "cover": (item.get("images") or {}).get("large") if isinstance(item.get("images"), dict) else "",
                    }
                )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class SearchBangumiByTagTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_bangumi_by_tag",
        description="按题材标签筛选动画（可叠加年份区间与可选关键词），用于「日常系+搞笑」「近三年的治愈番」这类组合条件。先用 get_bangumi_subject 看种子的 tags 再组合效果最好。",
        parameters={
            "type": "object",
            "properties": {
                "tags": {"type": "array", "items": {"type": "string"}, "description": "1-3 个 Bangumi 标签，如 日常、搞笑、治愈"},
                "keyword": {"type": "string", "description": "可选关键词"},
                "year_from": {"type": "integer", "description": "放送年份下限（可选）"},
                "year_to": {"type": "integer", "description": "放送年份上限（可选）"},
            },
            "required": ["tags"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        raw_tags = arguments.get("tags")
        tags = [str(tag).strip() for tag in raw_tags if isinstance(tag, str) and str(tag).strip()] if isinstance(raw_tags, list) else []
        if not tags:
            return {"ok": False, "error": "至少提供一个题材标签"}
        try:
            year_from = int(arguments.get("year_from") or 0) or None
            year_to = int(arguments.get("year_to") or 0) or None
        except (TypeError, ValueError):
            year_from = year_to = None
        payload = context.runtime.research.metadata.search_subjects_by_tag(
            str(arguments.get("keyword") or ""),
            tags,
            year_from,
            year_to,
        ) or {}
        rows: list[dict[str, Any]] = []
        for item in (payload.get("data") or [])[:8]:
            if not isinstance(item, dict):
                continue
            subject_id = int(item.get("id") or 0)
            if subject_id:
                context.seen["bangumi"].add(subject_id)
            raw_rating = item.get("rating")
            rating = raw_rating if isinstance(raw_rating, dict) else {}
            rows.append(
                {
                    "bangumi_subject_id": subject_id,
                    "name": self.clean_text(item.get("name"), 160),
                    "name_cn": self.clean_text(item.get("name_cn"), 160),
                    "rating": rating.get("score"),
                    "rating_total": rating.get("total"),
                    "cover": (item.get("images") or {}).get("large") if isinstance(item.get("images"), dict) else "",
                    "year": str(item.get("date") or "")[:4] or None,
                    "summary": self.clean_text(item.get("summary"), 140),
                }
            )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class ListUserLibraryTool:
    clean_text: CleanText
    normalized: NormalizeText
    spec = AgentToolSpec(
        name="list_user_library",
        description="分页浏览本地片库（可按连载状态过滤、按关键词匹配标题），用于盘点用户已有作品、回答「我片库里有什么」或挑选需要排除的同类项。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "可选标题关键词"},
                "status": {"type": "string", "enum": ["all", "ongoing", "completed"], "description": "all=全部, ongoing=放送中, completed=已完结"},
                "limit": {"type": "integer", "description": "返回条数（默认 12，最大 24）"},
                "offset": {"type": "integer", "description": "分页偏移"},
            },
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        needle = self.normalized(arguments.get("query"))
        status = str(arguments.get("status") or "all")
        try:
            limit = max(1, min(int(arguments.get("limit") or 12), 24))
            offset = max(0, int(arguments.get("offset") or 0))
        except (TypeError, ValueError):
            limit, offset = 12, 0
        rows: list[dict[str, Any]] = []
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if not isinstance(item, dict):
                continue
            title = self.clean_text(item.get("title"), 120)
            if not title:
                continue
            if needle and needle not in self.normalized(title) and self.normalized(title) not in needle:
                continue
            completed = bool(item.get("official_completed"))
            if status == "ongoing" and completed:
                continue
            if status == "completed" and not completed:
                continue
            local_id = int(item.get("id") or 0)
            if local_id:
                context.seen["local"].add(local_id)
            raw_tv = item.get("bangumi_tv")
            bangumi_tv = raw_tv if isinstance(raw_tv, dict) else {}
            raw_subject = bangumi_tv.get("subject")
            subject = raw_subject if isinstance(raw_subject, dict) else {}
            raw_rating = subject.get("rating")
            rating = raw_rating if isinstance(raw_rating, dict) else {}
            rows.append(
                {
                    "local_id": local_id or None,
                    "title": title,
                    "bangumi_subject_id": int(subject.get("id") or 0) or None,
                    "status": item.get("status"),
                    "official_completed": completed,
                    "year": str(subject.get("date") or subject.get("air_date") or "")[:4] or None,
                    "rating": rating.get("score"),
                }
            )
        total = len(rows)
        return {"ok": True, "total": total, "results": rows[offset:offset + limit]}


@dataclass(slots=True)
class GetWatchHistoryTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="get_watch_history",
        description="查看当前用户最近的观看进度（第几集、看到百分之多少、是否看完），用于判断「我最近在追什么」并避免重复推荐正在看的作品。",
        parameters={"type": "object", "properties": {}},
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        if not getattr(context, "user_id", ""):
            return {"ok": True, "results": []}
        try:
            prefs = context.runtime.repository.get_preferences(context.user_id) or {}
        except Exception:
            prefs = {}
        raw_items = prefs.get("watch_progress") if isinstance(prefs, dict) else None
        entries = [value for value in (raw_items or {}).values() if isinstance(value, dict)] if isinstance(raw_items, dict) else []
        entries.sort(key=lambda row: float(row.get("updated_at") or 0), reverse=True)
        titles: dict[int, str] = {}
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if isinstance(item, dict) and item.get("id") is not None:
                try:
                    titles[int(item["id"])] = self.clean_text(item.get("title"), 120)
                except (TypeError, ValueError):
                    continue
        rows: list[dict[str, Any]] = []
        for entry in entries[:12]:
            try:
                local_id = int(entry.get("bangumi_id") or 0)
            except (TypeError, ValueError):
                local_id = 0
            try:
                duration = float(entry.get("duration") or 0)
                position = float(entry.get("position") or 0)
            except (TypeError, ValueError):
                duration = position = 0.0
            ratio = round(min(max(position / duration, 0.0), 1.0), 2) if duration > 0 else None
            rows.append(
                {
                    "local_id": local_id or None,
                    "title": titles.get(local_id, ""),
                    "episode": entry.get("episode"),
                    "progress": ratio,
                    "completed": bool(entry.get("completed")),
                    "updated_at": entry.get("updated_at"),
                }
            )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class FindPersonWorksTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="find_person_works",
        description="按姓名搜索声优/导演/原作者等人物并返回其参与的作品（含职位），用于「某声优主演的作品」「某导演的动画」类需求。同名人物会在 persons 里列出，可用 person_id 复查。",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "人物姓名（中文译名或原名）"},
                "person_id": {"type": "integer", "description": "已知 Bangumi 人物 id 时可直接提供，跳过姓名搜索"},
            },
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        person_id = int(arguments.get("person_id") or 0)
        name_argument = self.clean_text(arguments.get("name"), 80)
        persons: list[dict[str, Any]] = []
        if not person_id and name_argument:
            payload = context.runtime.research.metadata.search_persons(name_argument) or {}
            for item in (payload.get("data") or [])[:3]:
                if isinstance(item, dict) and int(item.get("id") or 0):
                    persons.append(
                        {
                            "person_id": int(item["id"]),
                            "name": self.clean_text(item.get("name"), 100),
                            "name_cn": self.clean_text(item.get("name_cn"), 100),
                        }
                    )
            if not persons:
                return {"ok": True, "persons": [], "results": []}
            person_id = persons[0]["person_id"]
        if not person_id:
            return {"ok": False, "error": "需要 name 或 person_id"}
        works: list[dict[str, Any]] = []
        for item in (context.runtime.research.metadata.person_subjects(person_id) or [])[:10]:
            if not isinstance(item, dict):
                continue
            subject_id = int(item.get("id") or 0)
            if subject_id:
                context.seen["bangumi"].add(subject_id)
            works.append(
                {
                    "bangumi_subject_id": subject_id,
                    "name": self.clean_text(item.get("name"), 160),
                    "name_cn": self.clean_text(item.get("name_cn"), 160),
                    # v0_RelatedSubject 的字段是 staff/image(字符串), 无 job/date/images:
                    # 旧实现读 job/date/images 使职位恒空、封面恒空、year 恒空。
                    "job": self.clean_text(item.get("staff"), 40) or None,
                    "cover": str(item.get("image") or ""),
                }
            )
        return {"ok": True, "persons": persons, "results": works}


@dataclass(slots=True)
class ListDownloadIssuesTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="list_download_issues",
        description="体检下载队列：列出卡死/无速度的 qB 任务和缺失且存在已核验补源来源的集数（含 bangumi_id、集数、任务状态、可否一键修复），用于「检查下载」「死种换源」类请求。",
        parameters={
            "type": "object",
            "properties": {"bangumi_id": {"type": "integer", "description": "只看某部作品（可选）"}},
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            bangumi_id = 0
        items = context.runtime.research.catalog.snapshot().get("items") or []
        rows = collect_download_issues(items)
        if bangumi_id:
            rows = [row for row in rows if row.get("bangumi_id") == bangumi_id]
        # 全局修复需要全量清单: 为该工具单独放宽结果预算(默认 3500 字符只够 9 行)。
        return {"ok": True, "results": rows, "_result_budget": 16_000}


@dataclass(slots=True)
class SearchResourcesTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_resources",
        description="在已配置的资源站（bangumi.moe、dmhy、acg.rip 及管理员配置站点）并行搜索种子/磁力，返回经过校验的可用下载源。死种替换与寻找下载源的首选工具。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索词：作品名 + 集数/清晰度/字幕组等"}},
            "required": ["query"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        query = self.clean_text(arguments.get("query"), 200)
        if not query:
            return {"ok": False, "error": "缺少搜索关键词"}
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "资源搜索服务不可用"}
        sources: list[dict[str, Any]] = proof.resource_lookup(service, query)
        rows = [
            annotate_resource_row(source, clean_text=self.clean_text)
            for source in sources
            if isinstance(source, dict) and source.get("url")
        ][:12]
        return {"ok": True, "results": rows, "total": len(sources)}


@dataclass(slots=True)
class SearchWebTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_web",
        description="通用联网搜索公开网页（优先 GLM Coding Plan 联网搜索 MCP，失败自动回退模型联网；经服务器代理），返回标题/链接/摘要。适用于任何需要全网实时信息的任务：找近年高口碑新番与安利榜单、查官方停更/休刊/续作公告、核实声优/制作/剧情设定，以及资源站未覆盖时的线索发现。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索关键词"}},
            "required": ["query"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        query = self.clean_text(arguments.get("query"), 240)
        if not query:
            return {"ok": False, "error": "缺少搜索关键词"}
        # 优先使用内置 GLM Coding Plan 联网搜索 MCP(若已启用且有可用 Key), 失败时平滑回退到模型自带联网搜索.
        service = getattr(context, "service", None)
        mcp_manager = getattr(service, "mcp", None)
        if mcp_manager is not None and callable(getattr(mcp_manager, "glm_web_search", None)):
            mcp_result = mcp_manager.glm_web_search(query, count=8)
            if isinstance(mcp_result, dict) and mcp_result.get("ok"):
                return mcp_result
        client = context.runtime.research.model()
        if not client.available():
            return {"ok": False, "error": "AI 联网搜索不可用"}
        native_check = getattr(client, "supports_native_search", None)
        if callable(native_check) and not native_check():
            return {
                "ok": False,
                "error": (
                    "联网搜索未启用：当前 AI 提供商不支持原生联网搜索，且「GLM Coding Plan 联网搜索（内置 MCP）」未启用。"
                    "请在设置 → 智能追番 → MCP 工具扩展中启用联网搜索，或改用支持原生联网搜索的 AI 提供商。"
                ),
            }
        prompt = [
            {"role": "system", "content": (
                "你是 AniPlayer 的公开网页搜索器。对请求执行联网搜索，只输出 JSON："
                "{\"results\":[{\"title\":\"\",\"url\":\"https://...\",\"snippet\":\"摘要\"}]}，最多 8 条。"
                "url 必须是本次搜索实际命中的公开网页（官方公告、百科、资讯、口碑榜单、资料页或资源发布页），"
                "禁止编造 URL、输出内网地址或磁力链接；排除广告与无关结果。"
            )},
            {"role": "user", "content": query},
        ]
        try:
            try:
                value = cast(Any, client).chat_json(prompt, max_tokens=1_200, enable_search=True, require_search=True)
            except TypeError:
                value = client.chat_json(prompt, max_tokens=1_200, enable_search=True)
        except TypeError:
            return {"ok": False, "error": "当前模型不支持联网搜索"}
        except Exception as exc:
            return {"ok": False, "error": f"联网搜索失败: {type(exc).__name__}"}
        rows: list[dict[str, Any]] = []
        for item in (value.get("results") or [])[:8]:
            if not isinstance(item, dict):
                continue
            try:
                url = validate_public_url(str(item.get("url") or ""))
            except Exception:
                continue
            rows.append(
                {
                    "title": self.clean_text(item.get("title"), 160),
                    "url": url,
                    "snippet": self.clean_text(item.get("snippet"), 200),
                }
            )
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class ReadWebPageTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="read_web_page",
        description="安全读取一个公网页面（经代理、SSRF 防护、2MB 上限），返回标题、正文摘要、页内全部磁力链接、种子下载链接与候选链接。可用于查看 search_web 或用户提供的任意公开网页、官方公告、榜单详情，以及提取资源页中的下载入口。",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string", "description": "要读取的公开页面 https:// 地址"}},
            "required": ["url"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        url = str(arguments.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "缺少网页 URL"}
        ledger = context.seen_urls
        if isinstance(ledger, proof.SourceLedger) and url in ledger.failed_pages:
            return {"ok": False, "error": "本轮该页面已失败，请改查其他来源或使用正式片名检索。", "correction_hint": True}
        proxy = context.runtime.research.public_proxy()
        try:
            final_url, _content_type, content = fetch_public_bytes(
                url,
                max_bytes=WEB_PAGE_MAX_BYTES,
                accepted_types=("text/html", "application/xhtml+xml", "text/plain", "application/rss+xml", "application/atom+xml", "application/xml"),
                max_redirects=3,
                proxy=proxy,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            if isinstance(ledger, proof.SourceLedger):
                ledger.failed_pages.add(url)
            if not isinstance(exc, ValueError):
                raise
            return {"ok": False, "error": str(exc)[:240], "correction_hint": True}
        page_text = content.decode("utf-8", "replace")
        parser = SafeLinkParser()
        parser.feed(page_text)
        magnets: list[str] = []
        for match in MAGNET_PATTERN.finditer(page_text):
            magnet = html.unescape(match.group(0))[:600]
            if magnet not in magnets:
                magnets.append(magnet)
            if len(magnets) >= 10:
                break
        torrents: list[dict[str, Any]] = []
        links: list[dict[str, Any]] = []
        for href, label in parser.links:
            absolute = urllib.parse.urljoin(final_url, href)
            lowered = absolute.lower()
            if len(torrents) < 10 and (lowered.endswith(".torrent") or "/download" in lowered):
                torrents.append({"url": absolute, "title": self.clean_text(label, 160)})
            if len(links) < 15 and label and not lowered.endswith((".jpg", ".png", ".gif", ".webp")):
                links.append({"url": absolute, "title": self.clean_text(label, 120)})
        proof.record_movie_page(context, magnets, parser.links, self.clean_text(parser.title, 200))
        excerpt = re.sub(r"<[^>]+>", " ", page_text)
        excerpt = re.sub(r"\s+", " ", excerpt).strip()[:1_200]
        return {
            "ok": True,
            "url": final_url,
            "title": self.clean_text(parser.title, 200),
            "magnets": magnets,
            "torrents": torrents,
            "links": links,
            "excerpt": excerpt,
        }


@dataclass(slots=True)
class ForceRefreshSubjectTool:
    """Admin/staff mutation: bypass cache and refetch one Bangumi subject."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="force_refresh_subject",
        description="强制绕过缓存重新拉取某部作品的 Bangumi 条目数据（评分/年份/简介/tags），用于资料明显过期或失真时。会发起对外请求并刷新本地缓存。",
        parameters={
            "type": "object",
            "properties": {"subject_id": {"type": "integer", "description": "Bangumi 条目 id"}},
            "required": ["subject_id"],
        },
        required_permission="monitor.force_refresh",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            subject_id = int(arguments.get("subject_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "subject_id 必须是整数"}
        if subject_id <= 0:
            return {"ok": False, "error": "subject_id 无效"}
        subject = context.runtime.research.metadata.subject(subject_id, True) or {}
        if not isinstance(subject, dict) or not subject:
            return {"ok": False, "error": f"条目 {subject_id} 强制刷新失败"}
        raw_rating = subject.get("rating")
        rating = raw_rating if isinstance(raw_rating, dict) else {}
        return {
            "ok": True,
            "subject": {
                "bangumi_subject_id": subject_id,
                "name": self.clean_text(subject.get("name"), 160),
                "name_cn": self.clean_text(subject.get("name_cn"), 160),
                "rating": rating.get("score"),
                "year": str(subject.get("date") or "")[:4] or None,
            },
        }


@dataclass(slots=True)
class ManageUserAccountTool:
    """High-risk account mutation; only runs after the automatic risk review.

    停用/启用账户与调整权限是产品里已有的管理原语(update_user), 工具只做
    参数编排; 管理员保护/自我停用保护由 update_user 自己兜底。返回值永远
    不含密码哈希等敏感字段。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="manage_user_account",
        description="管理用户账户：启用/停用账户或调整权限列表（管理员能力）。高危操作，执行前会经过自动安全审查。",
        parameters={
            "type": "object",
            "properties": {
                "username": {"type": "string", "description": "目标账户的用户名"},
                "action": {"type": "string", "enum": ["enable", "disable", "set_permissions"], "description": "执行的管理动作"},
                "permissions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "action=set_permissions 时的权限 id 列表，如 monitor.view/agent.use",
                },
            },
            "required": ["username", "action"],
        },
        required_permission="users.manage",
        risk="high",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        auth = context.runtime.accounts
        if auth is None:
            return {"ok": False, "error": "账户服务不可用"}
        username = self.clean_text(arguments.get("username"), 80)
        action = str(arguments.get("action") or "")
        if action not in {"enable", "disable", "set_permissions"}:
            return {"ok": False, "error": "action 必须是 enable/disable/set_permissions"}
        target = next((user for user in auth.list_users() if str(user.get("username") or "") == username), None)
        if not target:
            return {"ok": False, "error": f"用户 {username} 不存在"}
        target_id = str(target.get("id") or "")
        if action == "disable" and target_id == str(context.user_id or ""):
            return {"ok": False, "error": "不能停用当前登录账户"}
        permissions = [str(item) for item in arguments.get("permissions") or []] if action == "set_permissions" else None
        enabled = True if action == "enable" else False if action == "disable" else None
        try:
            updated = auth.update_user(
                target_id,
                permissions=permissions,
                enabled=enabled,
                actor_id=str(context.user_id or ""),
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "user": {
                "id": updated.get("id"),
                "username": updated.get("username"),
                "enabled": updated.get("enabled"),
                "role": updated.get("role"),
                "permissions": updated.get("permissions"),
            },
        }


@dataclass(slots=True)
class ListSubscriptionsTool:
    """Read-only inventory of the user's library/subscriptions from the snapshot."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="list_subscriptions",
        description="列出本地片库/订阅清单：作品 id、标题、年份、评分、连载状态与集数计数。注意：有订阅条目不代表可直接观看，能否播放看 playable_episodes（可播集数）是否大于 0。用于「我订阅了什么」「盘点片库」「检查订阅健康」。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "可选标题关键词过滤"}},
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        needle = self.clean_text(arguments.get("query"), 60).lower()
        rows: list[dict[str, Any]] = []
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if not isinstance(item, dict):
                continue
            title = self.clean_text(item.get("title"), 80)
            if not title:
                continue
            if needle and needle not in title.lower():
                continue
            statuses = [s for s in item.get("episode_statuses") or [] if isinstance(s, dict)]
            owned = sum(1 for s in statuses if str(s.get("status") or "") not in {"missing", "unowned"})
            playable = sum(1 for s in statuses if s.get("playable") or s.get("local_files"))
            rows.append({
                "bangumi_id": item.get("id"),
                "title": title,
                "year": str(item.get("premier_date") or item.get("year") or "")[:4] or None,
                "total_episodes": len(statuses),
                "local_episodes": owned,
                "playable_episodes": playable,
                "finished": bool(item.get("finished")),
            })
            if len(rows) >= 40:
                break
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class ListRecentJobsTool:
    """Read-only view of recent background jobs visible to the account."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="list_recent_jobs",
        description="查看最近的系统后台任务（订阅处理、下载修复、Agent 运行等）的标题、状态与进度。用于「现在有什么任务在跑」「刚才的操作完成了吗」。",
        parameters={
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "返回条数（默认 8，最大 15）"}},
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            limit = max(1, min(int(arguments.get("limit") or 8), 15))
        except (TypeError, ValueError):
            limit = 8
        actor = JobActor(user_id=str(context.user_id or ""), is_admin=bool(context.is_admin))
        payload = resolve_job_capabilities(context.runtime).web.queries.list_for_user(actor)
        raw_jobs = payload.get("jobs")
        jobs = raw_jobs if isinstance(raw_jobs, list) else []
        rows = []
        for job in jobs[:limit]:
            if not isinstance(job, dict):
                continue
            rows.append({
                "job_id": job.get("id"),
                "title": self.clean_text(job.get("title"), 80),
                "type": self.clean_text(job.get("type"), 40),
                "status": self.clean_text(job.get("status"), 20),
                "percent": job.get("percent"),
                "message": self.clean_text(job.get("message"), 100),
            })
        return {"ok": True, "results": rows}


@dataclass(slots=True)
class ListActiveDownloadsTool:
    """Read-only view of in-flight downloads (qB tasks + agent/subscribe jobs).

    「伪恋第二季明明已经在下了, Agent 还说暂未加入片库」这类误答的根源是:
    快照 items 只覆盖 订阅库条目, 直接入 qB 的任务和后台取回任务
    不在其中。该工具给模型提供"正在下载"的服务端事实, 判断「是否需要下载」
    前必须先核对。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="list_active_downloads",
        description="查看下载队列实况：qB 任务（含已暂停与已下载完成的做种任务）与 Agent/订阅/网盘取回后台任务的名称、进度、速度、hash 与对应磁力链接（magnet 字段）。回答「未加入片库、可以帮你下载」之前必须先用它核对；用户要「正在使用的/当前任务的磁力或 BT 链接」时直接给出对应任务的 magnet 字段，不要用 search_resources 另找新资源。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "可选：按作品名过滤"}},
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        rows = service.active_download_rows(
            owner_id=str(context.user_id or ""),
            is_admin=bool(context.is_admin),
        )
        needle = str(arguments.get("query") or "").strip().lower()
        if needle:
            rows = [row for row in rows if needle in str(row.get("title") or "").lower()]
        # 磁力链接字段显著放大结果体积: 为该工具放宽截断预算。
        return {"ok": True, "results": rows, "total": len(rows), "_result_budget": 8_000}


@dataclass(slots=True)
class RetryDownloadTool:
    """High-risk mutation: resubmit one missing episode's download.

    与 RetryDownloadAction 同一底层原语(retry_download_from_source), 来源
    解析与校验都在服务端原语里完成; 高危标记让调用先过自动审查。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="retry_download",
        description="为缺失/卡死的某一集重新提交下载任务（使用服务端已核验的订阅源或补源历史）。高危操作，执行前会经过自动安全审查。",
        parameters={
            "type": "object",
            "properties": {
                "bangumi_id": {"type": "integer", "description": "作品 id（来自 list_download_issues 或片库）"},
                "episode": {"type": "number", "description": "集数（支持 2.5 这类小数集）"},
            },
            "required": ["bangumi_id", "episode"],
        },
        required_permission="download.retry",
        risk="high",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bangumi_id 必须是整数"}
        episode = resource_episode(arguments.get("episode"))
        if not bangumi_id or episode is None:
            return {"ok": False, "error": "需要有效的作品 id 与集数"}
        try:
            result = context.runtime.downloads.retry(bangumi_id, episode, dry_run=False)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not isinstance(result, dict) or not result.get("ok"):
            message = str((result or {}).get("message") or (result or {}).get("error") or "下载修复未成功")
            return {"ok": False, "error": message}
        return {
            "ok": True,
            "message": self.clean_text(result.get("message"), 200) or "已重新提交下载任务",
            "retry": {key: result.get(key) for key in ("bangumi_id", "episode", "hash", "title", "source_type", "reused_existing")},
        }


@dataclass(slots=True)
class RefreshStatusTool:
    """Medium mutation: force a full catalog/status refresh bypassing caches."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="refresh_status_snapshot",
        description="强制刷新整库状态快照（绕过缓存重新拉取 Bangumi/剧集数据）。数据明显过期或批量异常时使用，耗时较长。",
        parameters={"type": "object", "properties": {}},
        required_permission="monitor.force_refresh",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        payload = context.runtime.research.catalog.snapshot(refresh_now=True, force_refresh=True) or {}
        raw_items = payload.get("items")
        items = raw_items if isinstance(raw_items, list) else []
        return {"ok": True, "items": len(items), "message": "已强制刷新整库状态快照"}


@dataclass(slots=True)
class GetDownloadStatusTool:
    """Per-episode download detail for one library title (read-only)."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="get_download_status",
        description="查看片库中某部作品每一集的下载详情：每集状态、是否本地可播、每个 qB 任务的状态/进度/实时速度/做种数/下载数。用于「检查XX的下载速度」「XX下载到哪了」。",
        parameters={
            "type": "object",
            "properties": {"bangumi_id": {"type": "integer", "description": "片库条目 id（来自 list_subscriptions 或 search_local_library）"}},
            "required": ["bangumi_id"],
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bangumi_id 必须是整数"}
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if not isinstance(item, dict) or int(item.get("id") or 0) != bangumi_id:
                continue
            episodes: list[dict[str, Any]] = []
            for status in item.get("episode_statuses") or []:
                if not isinstance(status, dict):
                    continue
                tasks = [
                    {
                        "name": self.clean_text(task.get("name"), 70),
                        "hash": str(task.get("hash") or "").lower() or None,
                        # 该任务自己的磁力: infohash+名称自造的短链接(无 tracker,
                        # 不携带私有站 passkey)。用户要「已有/卡死任务的磁力」时直接给此字段。
                        "magnet": _task_magnet(task),
                        "state": str(task.get("state") or ""),
                        "progress": round(float(task.get("progress") or 0) * 100, 1),
                        "dlspeed_kb": round(float(task.get("dlspeed") or 0) / 1024, 1),
                        "seeds": int(task.get("num_seeds") or 0),
                        "leechs": int(task.get("num_leechs") or 0),
                    }
                    for task in status.get("qb_tasks") or []
                    if isinstance(task, dict)
                ]
                episodes.append({
                    "episode": status.get("episode"),
                    "status": self.clean_text(status.get("status_text") or status.get("status"), 30),
                    "playable": bool(status.get("playable") or status.get("local_files")),
                    "tasks": tasks,
                })
            return {
                "ok": True,
                "bangumi_id": bangumi_id,
                "title": self.clean_text(item.get("title") or item.get("raw_title"), 60) or None,
                "overall": self.clean_text(item.get("status"), 20),
                "episodes": episodes,
            }
        return {"ok": False, "error": f"片库中找不到条目 {bangumi_id}"}


@dataclass(slots=True)
class SetDownloadPriorityTool:
    """Queue-priority mutation for one title's incomplete tasks (reversible).

    只做 qB 队列置顶(topPrio)并把已暂停的未完成任务恢复, 不强制开始、
    不改全局设置、不触碰其他作品; 可随时由同接口降回或人工调整。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="set_download_priority",
        description="把片库中某部作品的未完成下载任务提到 qB 队列最高优先级（可选只指定某一集），已暂停的未完成任务会一并恢复。用于「XX优先下载」。不会强制开始、不影响其他作品。",
        parameters={
            "type": "object",
            "properties": {
                "bangumi_id": {"type": "integer", "description": "片库条目 id"},
                "episode": {"type": "integer", "description": "只提某一集（可选）"},
            },
            "required": ["bangumi_id"],
        },
        required_permission="download.retry",
        # 变更类工具一律走高危自动审查: 提示注入驱动的置顶/恢复不应静默执行。
        risk="high",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bangumi_id 必须是整数"}
        episode_filter = arguments.get("episode")
        try:
            episode_filter = int(episode_filter) if episode_filter is not None else None
        except (TypeError, ValueError):
            return {"ok": False, "error": "episode 必须是整数"}
        target = None
        for item in context.runtime.research.catalog.snapshot().get("items") or []:
            if isinstance(item, dict) and int(item.get("id") or 0) == bangumi_id:
                target = item
                break
        if target is None:
            return {"ok": False, "error": f"片库中找不到条目 {bangumi_id}"}
        hashes: list[str] = []
        resumed = 0
        for status in target.get("episode_statuses") or []:
            if not isinstance(status, dict):
                continue
            try:
                status_episode = int(status.get("episode") or 0)
            except (TypeError, ValueError):
                continue
            if episode_filter is not None and status_episode != episode_filter:
                continue
            for task in status.get("qb_tasks") or []:
                if not isinstance(task, dict):
                    continue
                task_hash = str(task.get("hash") or "").lower()
                try:
                    progress = float(task.get("progress") or 0)
                except (TypeError, ValueError):
                    continue
                if not task_hash or progress >= 0.999999:
                    continue
                if task_hash in hashes:
                    continue
                hashes.append(task_hash)
                if str(task.get("state") or "") == "pausedDL":
                    try:
                        context.runtime.downloads.qb.resume(task_hash)
                        resumed += 1
                    except Exception:
                        LOG.warning("priority resume failed hash=%s", task_hash[:12])
        if not hashes:
            return {"ok": False, "error": "该作品没有未完成的下载任务"}
        try:
            context.runtime.downloads.qb.top_priority("|".join(hashes))
        except Exception as exc:
            return {"ok": False, "error": f"置顶失败: {type(exc).__name__}"}
        return {
            "ok": True,
            "bangumi_id": bangumi_id,
            "tasks_prioritized": len(hashes),
            "resumed_from_paused": resumed,
            "message": f"已把 {len(hashes)} 个未完成任务提到队列最高优先级",
        }

@dataclass(slots=True)
class DownloadBestReleaseTool:
    """Autonomously pick the best release for a work and submit it to qB.

    「帮我下载X」的执行端: 并行搜索已配置资源站 → 静态打分选出前 5 候选 →
    逐个验证带试种标记的 qB 任务。赢家保留继续下载。存在无法安全移除的候选时暂停选源。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="download_best_release",
        description="为指定作品下载：可先调用 search_resources，把选中的 candidate_url 传入只测试并提交这一种；search_web/read_web_page 实际返回的磁力或 .torrent 链接也可作为 candidate_url。不传 candidate_url 时并行搜索资源站并自动选最佳发布（简体中文字幕优先、分辨率与来源质量加权、体积合理、能实际连上做种者）。提交后把选中的字幕组/版本、试种情况与当前进度自然地告诉用户（存到哪说到作品目录即可，不要在回答里复述服务器路径）。用户明确要求下载某部作品时使用；同一作品已有下载任务时会拒绝以避免重复。用户问有哪些字幕组时，改用 search_resources 列出分组、不要提交。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "作品名（可含季数，如「更衣人偶坠入爱河 第二季」）"},
                "season": {"type": "integer", "description": "目标季，省略从标题推断"},
                "episode": {"type": "number", "description": "仅指定单集时填写，可为小数"},
                "subject_id": {"type": "integer", "description": "已查证的 Bangumi 条目，用于核对全季总集数"},
                "release_hint": {"type": "string", "description": "用户指定的字幕组/版本关键词（如「H-Enc」「简体」），未指定则不传"},
                "candidate_url": {
                    "type": "string",
                    "description": "可选：先用 search_resources 选中的候选 url；传入后只测试并提交这一种，不再由服务端自动选源",
                },
            },
            "required": ["query"],
        },
        required_permission="download.retry",
        risk="high",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        query = self.clean_text(arguments.get("query"), 200)
        if not query:
            return {"ok": False, "error": "缺少作品名"}
        release_hint = self.clean_text(arguments.get("release_hint"), 120)
        try:
            target = resolve_tool_target(context, arguments, query, release_hint)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc), "correction_hint": True}
        season = target.season
        candidate_url = str(arguments.get("candidate_url") or "").strip()
        query = target.title
        qb = context.runtime.downloads.qb
        work_key = _normalized(_base_work_title(query)) or _normalized(query)
        if len(work_key) >= 2:
            try:
                same_work = [
                    t for t in (qb.torrents() or [])
                    if isinstance(t, dict) and (work_key in _normalized(t.get("name"))
                                               or target.identity(str(t.get("name") or "")))
                    and target.overlaps(str(t.get("name") or ""))
                ]
            except InterruptedError:
                raise
            except Exception:
                return {"ok": False, "error": "无法核对已有下载，请稍后再试"}
            if same_work:
                names = "、".join("「" + str(t.get("name"))[:44] + "」" for t in same_work[:3])
                return {
                    "ok": False,
                    "duplicate": True,
                    "error": f"同一作品在 qB 已有 {len(same_work)} 个下载任务（{names}），未重复提交。请核对已有任务的季度和集数。",
                }

        try:
            candidates = proof.search(service,target,candidate_url)
        except InterruptedError:
            raise
        except Exception as exc:
            # 模型已从本轮 web 工具拿到明确来源时, 资源站故障不应阻断提交。
            if not (
                candidate_url
                and proof.witnessed(context,candidate_url)
                and _valid_agent_download_url(candidate_url)
            ):
                return {"ok": False, "error": f"资源站搜索失败: {type(exc).__name__}"}
            candidates = []
        all_candidates = list(candidates)
        selected_candidate = proof.candidate(context, candidate_url, all_candidates)
        if candidate_url and not selected_candidate:
            return {"ok":False,"error":"candidate_url 不是本轮或本会话近期核实的资源，请重新查询来源。"}
        candidates = scoped_candidates(target, all_candidates, release_hint)
        if selected_candidate:
            if not proof.eligible(target,selected_candidate):
                return proof.rejection(selected_candidate, target)
            candidates = [selected_candidate]
        if not candidates:
            return {"ok": False, "error": "未找到匹配目标范围的来源，请核对季集、总集数或换别名搜索",
                    "correction_hint":True, "checked_sources":proof.checked(all_candidates,target)}
        terms = [query,*target.aliases]
        want_batch = target.episode is None
        try:
            if selected_candidate is not None:
                chosen = [selected_candidate]
                relaxed_720p = False
            else:
                chosen, relaxed_720p = select_download_candidates(
                    service, [c for c in candidates if not classify_release(c.get("label", ""))["is_raw"]],
                    terms, season=season, want_batch=want_batch,
                )
        except Exception as exc:
            return {"ok": False, "error": f"选源失败: {type(exc).__name__}"}
        fallback = service.fallback_magnet_candidates(query, candidates) if not chosen else []
        relaxed_note = "（无 1080p 简中合格资源，已按回退规则接受 720p 简中发布）" if relaxed_720p else ""
        ranked: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for source in chosen:
            url = str(source.get("url") or "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                ranked.append(source)

        if not chosen and fallback:
            return {
                "ok": False,
                "error": "资源站找到了一些来源，但都不满足本地可用性要求（中文字幕/清晰度/做种）。",
                "want_batch": want_batch,
                "fallback_magnets": fallback,
                "guidance": fallback_guidance(fallback, want_batch=want_batch),
            }

        outcome = trial_ranked(context, ranked, query, season, candidates, want_batch, relaxed_720p, relaxed_note, target=target)
        outcome.pop("selected_url", None)
        return outcome


def trial_ranked(context: AgentToolContext, ranked: list[dict[str, str]], query: str, season: int,
                 candidates: list[dict[str, Any]], want_batch: bool, relaxed_720p: bool = False,
                 relaxed_note: str = "", *, target: DownloadTarget) -> dict[str, Any]:
    qb = context.runtime.downloads.qb
    service = context.service
    trial = qb.trial
    if trial is None:
        return {"ok": False, "error": "qB 试种功能不可用"}
    save_path = series_save_directory(context.runtime.downloads.download_root(), query, season=season)
    rejected: set[str] = set()
    exhausted: list[str] = []
    tested: list[dict[str, Any]] = []
    winner_source: dict[str, str] | None = None
    winner_row: dict[str, Any] = {}
    stop_reason = ""
    for source in ranked[:_DL_TEST_CANDIDATES]:
        url = str(source.get("url") or "")
        label = _clean_text(source.get("label") or query, 140)
        evidence_label = proof.evidence_title(source) or query
        verify_pack = proof.needs_manifest(target,evidence_label)
        submit: Callable[[str], object]
        try:
            if source.get("kind") == "magnet":
                expected_hash = _magnet_info_hash(url)
                if not expected_hash:
                    tested.append({"release": label, "verdict": "磁力链接缺少唯一可用的种子标识"})
                    continue
                submit = partial(trial.add_url, url, save_path)
            elif source.get("kind") == "torrent":
                final_url, _ct, content = fetch_public_bytes(
                    url,
                    max_bytes=12 * 1024 * 1024,
                    accepted_types=("application/x-bittorrent", "application/octet-stream"),
                    max_redirects=3,
                    proxy=context.runtime.research.public_proxy(),
                )
                expected_hash = _torrent_info_hash(content, url, final_url)
                if not expected_hash:
                    tested.append({"release": label, "verdict": "种子文件解析失败"})
                    continue
                if verify_pack or target.episode or target.is_movie or classify_release(evidence_label)["scope"] == "batch":
                    from ..rules.torrent_metadata import inspect_torrent_metadata
                    entries = inspect_torrent_metadata(content).entries
                    if (verify_pack and not proof.prove_coverage(target,entries)) or files_conflict(target,evidence_label,entries):
                        rejected.add(url)
                        tested.append({"release": label, "verdict": "文件列表与目标季集不符"})
                        continue
                submit = partial(trial.add_torrent, content, url.rsplit("/", 1)[-1] or "download.torrent", save_path)
            else:
                tested.append({"release": label, "verdict": "资源类型不支持"})
                continue
        except InterruptedError:
            raise
        except Exception as exc:
            tested.append({"release": label, "verdict": f"读取来源失败 {type(exc).__name__}"})
            continue
        try:
            observed = run_download_trial(
                qb, trial, expected_hash, save_path, submit,
                window=_DL_TEST_WINDOW_SECONDS, poll=_DL_TEST_POLL_STEP_SECONDS,
            )
        except InterruptedError:
            raise
        except Exception:
            LOG.debug("Could not observe qB trial", exc_info=True)
            observed = TrialResult("qB 试种状态待确认，请在下载页核对", may_try_next=False)
        tested.append({
            "release": label,
            "verdict": observed.verdict,
            "state": str((observed.winner or {}).get("state") or ""),
            "hash": expected_hash,
        })
        if observed.exhausted:
            exhausted.append(expected_hash)
        if observed.winner is not None:
            if qb_conflict(qb, expected_hash, target, evidence_label):
                stop_reason = "文件列表与目标季集不符，已保留 qB 任务，请核对"
                tested[-1]["verdict"] = stop_reason
                break
            winner_source, winner_row = source, observed.winner
            break
        if not observed.may_try_next:
            stop_reason = observed.verdict
            break

    # qB 状态已变化: 让同一轮后续的答案标注读取新快照而不是 5 秒缓存。
    invalidate = getattr(service, "invalidate_download_cache", None)
    if callable(invalidate):
        invalidate()

    if stop_reason:
        return {"ok": False, "pending": True, "error": stop_reason, "tested": tested}
    if winner_source is None:
        detail = "；".join(f"{r.get('release')}: {r.get('verdict')}" for r in tested) or "无候选"
        result: dict[str, Any] = {
            "ok": False,
            "error": f"本次尝试没有成功（{detail}）。请核对其他候选。",
            "tested": tested,
            "exhausted_hashes": exhausted,
        }
        result["checked_sources"] = proof.checked([r for r in ranked if r.get("url") in rejected],target)
        quark_fallback = service.fallback_magnet_candidates(query, [c for c in candidates if c.get("url") not in rejected and not proof.needs_manifest(target,proof.evidence_title(c))])
        if quark_fallback:
            result["fallback_magnets"] = quark_fallback
            result["guidance"] = fallback_guidance(quark_fallback, want_batch=want_batch)
        return result

    winner_label = _clean_text(winner_source.get("label") or query, 140)
    winner_info = classify_release(evidence_label, total=target.total)
    if verify_pack:
        winner_info.update(scope="batch",is_full_season=True)
    qb_state = str(winner_row.get("state") or "")
    qb_progress = round(float(winner_row.get("progress") or 0) * 100, 1)
    qb_speed_kb = float(winner_row.get("dlspeed") or 0) / 1024
    return {
        "ok": True,
        "query": query,
        "season": season,
        "release": winner_label,
        "scope": winner_info["scope"],
        "is_full_season": winner_info["is_full_season"],
        "save_path": save_path,
        "relaxed_720p": relaxed_720p,
        "qb_status": f"{qb_state}，进度 {qb_progress}%，速度 {qb_speed_kb:.0f} KB/s",
        "tested_count": len(tested),
        "selected_url": winner_source.get("url"),
        "message": (
            f"已测试 {len(tested)} 个候选并选择「{winner_label}」提交 qB，保存到 {save_path}。"
            f"{relaxed_note}当前状态：{qb_state}，进度 {qb_progress}%。任务可在下载页查看进度。"
        ),
    }


@dataclass(slots=True)
class QuarkNetdiskSearchTool:
    """Read-only search over the user's own Quark drive (WebDAV listing)."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_search",
        description="在我的夸克网盘中按名称查找作品目录（内部工具，由 quark_netdisk 的 search 动作调用）。",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "作品名或目录名关键词（支持中文/罗马音/日文）"}},
            "required": ["query"],
        },
        required_permission="monitor.view",
        model_visible=False,
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        query = self.clean_text(arguments.get("query"), 120)
        if not query:
            return {"ok": False, "error": "缺少搜索关键词"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        try:
            found = quark.find_netdisk_dirs(query)
        except Exception as exc:
            # 业务错误(QuarkCliError/ValueError)携带面向用户的中文文案, 必须
            # 原样带出; 其余异常只给类型名, 防止上游响应体等敏感内容外泄。
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"网盘搜索失败: {detail}"}
        rows = [
            {
                "folder": row.get("folder"),
                "parent": row.get("parent"),
                "path": row.get("path"),
                "videos": row.get("videos"),
                **({"main_candidates": row["main_candidates"]} if "main_candidates" in row else {}),
                "size_gb": row.get("size_gb"),
            }
            for row in found
            if isinstance(row, dict) and row.get("path")
        ]
        return {"ok": True, "results": rows, "total": len(rows)}


@dataclass(slots=True)
class QbSeedDownloadedOnlyTool:
    """Seed only the completed files of one qB task; skip the missing ones.

    网盘取回复用场景: 种子里常带 CD 音乐/扫图/SP 等网盘上没有的附件, 逐一
    补齐可能极慢甚至无源。本工具把未完成文件优先级设 0(跳过下载), 已完成
    文件继续做种; 优先级之后可手动恢复并重新校验补齐, 不会删除任何数据。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="qb_skip_missing_files",
        description="把某个 qB 任务里尚未下载完成的文件设为跳过（优先级 0），只对已下载完成的部分做种。用于「网盘取回后只做种正片」「附件不补齐」「别下 CD/扫图」等场景；不会删除任何已下载数据。",
        parameters={
            "type": "object",
            "properties": {
                "hash": {"type": "string", "description": "qB 任务 hash（与 name 二选一）"},
                "name": {"type": "string", "description": "按任务名包含匹配（不区分大小写）"},
            },
        },
        required_permission="download.retry",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        qb = context.runtime.downloads.qb
        torrent_hash = str(arguments.get("hash") or "").strip().lower()
        name_filter = str(arguments.get("name") or "").strip().lower()
        torrents = [t for t in (qb.torrents() or []) if isinstance(t, dict)]
        target = None
        for torrent in torrents:
            if torrent_hash and str(torrent.get("hash") or "").lower() == torrent_hash:
                target = torrent
                break
            name = str(torrent.get("name") or "")
            if name_filter and name_filter in name.lower():
                target = torrent
                break
        if target is None:
            return {"ok": False, "error": "qB 中没有匹配的任务, 请先用 list_active_downloads 核对"}
        torrent_hash = str(target.get("hash") or "").lower()
        files = qb.torrent_files(torrent_hash)
        incomplete: list[int] = []
        for row in files or []:
            if not isinstance(row, dict) or float(row.get("progress") or 0) >= 1.0:
                continue
            index = row.get("index")
            if index is None:
                continue
            try:
                incomplete.append(int(index))
            except (TypeError, ValueError):
                continue
        if not incomplete:
            return {"ok": True, "skipped_files": 0, "message": "该任务所有文件均已下载完成, 无需跳过。"}
        failed = 0
        for index in incomplete:
            try:
                qb.set_file_priority(torrent_hash, index, 0)
            except Exception:
                failed += 1
        try:
            qb.resume(torrent_hash)
        except Exception as exc:
            LOG.warning("qb resume failed hash=%s type=%s", torrent_hash[:8], type(exc).__name__)
        return {
            "ok": failed == 0,
            "skipped_files": len(incomplete) - (0 if failed == 0 else failed),
            "set_failed": failed,
            "message": f"已把 {len(incomplete) - failed} 个未完成文件设为跳过, 任务只做种已下载完成的部分。",
        }


@dataclass(slots=True)
class QuarkFetchDownloadTool:
    """Net-disk retrieval: submit a Quark share link for background download.

    长耗时取回在后台任务里执行, 工具只负责校验链接并入队, 让模型可以
    立即继续回复用户。BT 无速度时的替代下载通道。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_fetch_download",
        description="用夸克网盘下载：提交 pan.quark.cn 分享链接到后台，转存到网盘并取回视频文件到服务器下载目录（需已开启夸克网盘功能）。BT/磁力没有速度时的替代下载方式。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "夸克网盘分享链接（https://pan.quark.cn/s/...）"},
                "title": {"type": "string", "description": "作品名，用作保存目录名"},
            },
            "required": ["url", "title"],
        },
        required_permission="download.retry",
        # 变更类工具一律走高危自动审查: 网页/RSS 注入的分享链接不应在
        # 无审查无确认的情况下直接转入服务器网盘并下载。
        risk="high",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = context.service
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        url = self.clean_text(arguments.get("url"), 400)
        title = self.clean_text(arguments.get("title"), 120) or "quark"
        try:
            validate_quark_share_url(url)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        try:
            result = service.submit_quark_fetch(
                {"id": str(context.user_id or "")},
                url,
                title,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        job = result.get("job") or {}
        return {
            "ok": True,
            "job_id": job.get("id"),
            "message": f"网盘取回已开始：转存并下载到服务器下载目录（任务 {str(job.get('id'))[:10]}…）",
        }


@dataclass(slots=True)
class QuarkNetdiskFetchStatusTool:
    """Read-only list of active netdisk fetch jobs for per-episode cancellation."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_fetch_status",
        description="查看正在排队/下载的夸克网盘取回任务：任务 id、目录、已选文件清单、当前进度。用户要「取消某一集/某个文件」时先用它拿到准确的 filename，再调用 quark_netdisk_fetch_cancel(files=[...])。只读。",
        parameters={"type": "object", "properties": {}},
        required_permission="download.retry",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        del arguments
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        try:
            rows = quark.active_netdisk_fetches(
                owner_id=str(context.user_id or ""),
                is_admin=bool(context.is_admin),
            )
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"取回任务查询失败: {detail}"}
        return {"ok": True, "results": rows, "total": len(rows), "_result_budget": 10_000}


@dataclass(slots=True)
class QuarkNetdiskFileActionTool:
    """Approval-gated cloud file management: delete / move / mkdir."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_file_action",
        description="管理我的夸克网盘文件：删除(delete)、移动/重命名(move)、新建目录(mkdir)。删除文件夹会递归删除内容。该工具不会直接执行：默认生成确认卡片由用户手动批准；管理员开启「审批 AI 自动批准」后，审批 AI 会按上下文决定是否直接执行，拒绝时仍转人工确认。先用 quark_netdisk(action=browse) 核对路径。",
        parameters={
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["delete", "move", "mkdir"]},
                "source": {"type": "string", "description": "源文件/目录路径（delete/move 必填）"},
                "destination": {"type": "string", "description": "目标路径（move 的新路径；mkdir 的新目录路径）"},
                "overwrite": {"type": "boolean", "description": "move 时是否允许覆盖已存在目标，默认 false"},
                "reason": {"type": "string", "description": "为什么要做这个操作，供审批 AI/用户核对"},
            },
            "required": ["operation"],
        },
        required_permission="quark.manage",
        risk="medium",
        effect="approval",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        operation = str(arguments.get("operation") or "").strip().lower()
        try:
            result = service.request_quark_file_action(context, operation, arguments)
            return result if isinstance(result, dict) else {"ok": False, "error": "网盘文件操作返回无效结果"}
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"网盘文件操作失败: {detail}"}


_MEDIA_VIDEO_SUFFIXES = (".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv", ".webm")
_MEDIA_SCAN_MAX_ENTRIES = 5000


def _media_name_key(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", str(value or "").lower())


def _media_file_kind(filename: str) -> tuple[str, float | None]:
    special = extract_special_episode_number(filename)
    if special is not None:
        return "sp", float(special)
    episode = extract_episode_number(filename)
    if episode is None:
        return "extra", None
    return "tv", float(episode)


@dataclass(slots=True)
class BrowseMediaFilesTool:
    """Read-only live listing of files under enabled media roots.

    片库索引/刮削可能滞后; 这个工具直接读服务器上的媒体根, 让模型核对
    「文件是否真实存在」, 而不是只看网页 UI 的 episode_statuses。只允许
    已启用的媒体根, 拒绝根外绝对路径与 symlink 逃逸, 不读取文件内容。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="browse_media_files",
        description=(
            "直接读取已启用媒体目录的真实文件系统，核对某部作品/目录下到底有哪些视频文件"
            "（绕过片库索引和刮削延迟）。只读，不修改文件。"
            "优先用 title=作品名匹配片库条目的媒体目录；已知相对目录时用 path；"
            "刚取回/还没刮削的作品可直接传用户或任务里的目录名，或不传参数查看媒体根目录。"
            "返回文件名、相对路径、大小、集号和视频/SP/其他分类，不返回媒体根绝对路径。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "作品名；用于匹配片库条目对应的媒体目录"},
                "path": {"type": "string", "description": "媒体根下的相对目录（也可传根内绝对路径）；如 そらのおとしもの"},
                "root_id": {"type": "integer", "description": "可选：限定某个已启用媒体目录 id"},
                "depth": {"type": "integer", "description": "递归深度，默认 1，最大 3"},
                "limit": {"type": "integer", "description": "最多返回视频数，默认 200，最大 500"},
            },
        },
        required_permission="monitor.view",
        risk="low",
    )

    def _roots(self, context: AgentToolContext, root_id: int) -> tuple[list[dict[str, Any]], str]:
        library = getattr(context.runtime, "media_library", None)
        repository = getattr(library, "repository", None)
        if repository is None:
            return [], "媒体库服务不可用"
        try:
            roots = repository.list_roots(enabled_only=True)
        except Exception as exc:
            return [], f"读取媒体目录失败: {type(exc).__name__}"
        rows = [
            dict(row) for row in (roots or [])
            if isinstance(row, dict) and str(row.get("host_path") or "").strip()
        ]
        if root_id > 0:
            rows = [row for row in rows if int(row.get("id") or 0) == root_id]
        return rows, "" if rows else "没有可用的已启用媒体目录"

    @staticmethod
    def _item_relative(item: Mapping[str, Any]) -> str:
        return str(item.get("relative_path") or item.get("folder_name") or "").strip().strip("/")

    def _matching_items(
        self, repository: Any, title: str, roots_by_id: Mapping[int, Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        try:
            items = repository.list_items(available_only=False, include_path=True)
        except Exception:
            return []
        query = _media_name_key(title)
        if not query:
            return []
        exact: list[dict[str, Any]] = []
        partial: list[dict[str, Any]] = []
        for item in items or []:
            if not isinstance(item, dict) or self._item_relative(item) == "":
                continue
            root = roots_by_id.get(int(item.get("root_id") or 0))
            if root is None:
                continue
            names = [
                item.get("title"), item.get("original_title"),
                item.get("normalized_title"), item.get("folder_name"),
            ]
            keys = [_media_name_key(name) for name in names if name]
            if query in keys:
                exact.append(item)
            elif any(query in key or key in query for key in keys):
                partial.append(item)
        return exact or partial

    @staticmethod
    def _resolve_target(
        roots: list[dict[str, Any]], relative: str
    ) -> tuple[dict[str, Any] | None, Path | None, str]:
        relative = str(relative or "").strip()
        if not relative:
            return None, None, "请提供 title 或 path"
        if os.path.isabs(relative):
            target = Path(relative).resolve()
            for root in roots:
                root_path = Path(str(root.get("host_path"))).resolve()
                if target == root_path or target.is_relative_to(root_path):
                    return root, target, ""
            return None, None, "指定目录不在已启用的媒体目录内"
        normalized = relative.lstrip("/").rstrip("/")
        for root in roots:
            root_path = Path(str(root.get("host_path"))).resolve()
            target = (root_path / normalized).resolve()
            if target != root_path and not target.is_relative_to(root_path):
                continue
            if target.is_dir():
                return root, target, ""
        return None, None, f"媒体目录下没有找到「{normalized}」"

    @staticmethod
    def _root_children(roots: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
        needle = _media_name_key(query)
        candidates: list[dict[str, Any]] = []
        for root in roots:
            root_path = Path(str(root.get("host_path"))).resolve()
            try:
                with os.scandir(root_path) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name.lower())
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if needle and needle not in _media_name_key(entry.name):
                    continue
                candidates.append({
                    "root_id": int(root.get("id") or 0),
                    "root_name": str(root.get("name") or ""),
                    "relative_path": entry.name,
                    "name": entry.name,
                })
                if len(candidates) >= 20:
                    return candidates
        return candidates

    @staticmethod
    def _scan(
        root: Mapping[str, Any], target: Path, *, depth: int, limit: int
    ) -> dict[str, Any]:
        root_path = Path(str(root.get("host_path"))).resolve()
        queue: list[tuple[Path, int]] = [(target, depth)]
        videos: list[dict[str, Any]] = []
        other_files = 0
        scanned = 0
        scan_capped = False
        while queue and not scan_capped:
            current, remaining = queue.pop(0)
            try:
                with os.scandir(current) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name.lower())
            except OSError:
                continue
            for entry in entries:
                scanned += 1
                if scanned > _MEDIA_SCAN_MAX_ENTRIES:
                    scan_capped = True
                    break
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if remaining > 0:
                            queue.append((Path(entry.path), remaining - 1))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    name = entry.name
                    if not name.lower().endswith(_MEDIA_VIDEO_SUFFIXES):
                        other_files += 1
                        continue
                    stat = entry.stat()
                    kind, episode = _media_file_kind(name)
                    videos.append({
                        "name": name,
                        "relative": str(Path(entry.path).relative_to(root_path)),
                        "size": int(stat.st_size),
                        "mtime": int(stat.st_mtime),
                        "kind": kind,
                        "episode": episode,
                    })
                except OSError:
                    continue
        videos.sort(key=lambda row: (
            {"tv": 0, "sp": 1, "extra": 2}.get(str(row["kind"]), 3),
            float(row["episode"]) if row["episode"] is not None else 10**9,
            str(row["name"]).lower(),
        ))
        episodes = sorted({
            int(row["episode"]) if float(row["episode"]).is_integer() else float(row["episode"])
            for row in videos if row["kind"] == "tv" and row["episode"] is not None
        })
        specials = sorted({
            int(row["episode"]) if float(row["episode"]).is_integer() else float(row["episode"])
            for row in videos if row["kind"] == "sp" and row["episode"] is not None
        })
        shown = videos[:limit]
        relative_folder = str(target.relative_to(root_path)) if target != root_path else "."
        return {
            "ok": True,
            "root": {"id": int(root.get("id") or 0), "name": str(root.get("name") or "")},
            "folder": relative_folder,
            "exists": True,
            "video_count": len(videos),
            "returned": len(shown),
            "truncated": len(videos) > limit or scan_capped,
            "total_size": sum(int(row["size"]) for row in videos),
            "episode_numbers": episodes,
            "special_numbers": specials,
            "other_files": other_files,
            "files": shown,
            "message": (
                f"目录「{relative_folder}」实际有 {len(videos)} 个视频文件"
                f"（TV {len(episodes)} 集、SP {len(specials)} 个，其他 {other_files} 个文件）。"
            ),
        }

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            root_id = int(arguments.get("root_id") or 0)
            depth = max(0, min(int(arguments.get("depth") or 1), 3))
            limit = max(1, min(int(arguments.get("limit") or 200), 500))
        except (TypeError, ValueError):
            root_id, depth, limit = 0, 1, 200
        roots, error = self._roots(context, root_id)
        if not roots:
            return {"ok": False, "error": error}
        roots_by_id = {int(root.get("id") or 0): root for root in roots}
        title = self.clean_text(arguments.get("title"), 200)
        relative = self.clean_text(arguments.get("path"), 400)
        matches: list[dict[str, Any]] = []
        if title and not relative:
            library = getattr(context.runtime, "media_library", None)
            repository = getattr(library, "repository", None)
            if repository is not None:
                matches = self._matching_items(repository, title, roots_by_id)
            if len(matches) > 1:
                return {
                    "ok": True,
                    "matches": [
                        {
                            "title": str(item.get("title") or ""),
                            "root_id": int(item.get("root_id") or 0),
                            "root_name": str((roots_by_id.get(int(item.get("root_id") or 0)) or {}).get("name") or ""),
                            "relative_path": self._item_relative(item),
                        }
                        for item in matches[:12]
                    ],
                    "message": "找到多个作品目录；请用 path 指定要查看的目录。",
                }
            if matches:
                relative = self._item_relative(matches[0])
            else:
                candidates = self._root_children(roots, title)
                if not candidates:
                    # 刚取回/未刮削时片库标题可能是原始目录名; 退回列出媒体根目录,
                    # 让模型自己按目录名继续查。
                    candidates = self._root_children(roots, "")
                if candidates:
                    return {
                        "ok": True,
                        "candidates": candidates,
                        "message": "片库条目没有匹配目录；以下是媒体根下目录，可用 path 查看真实文件。",
                    }
                return {"ok": False, "error": f"媒体目录里没有找到与「{title}」匹配的目录"}
        if not relative:
            return {
                "ok": True,
                "roots": [
                    {"id": int(root.get("id") or 0), "name": str(root.get("name") or "")}
                    for root in roots
                ],
                "candidates": self._root_children(roots, ""),
                "message": "请提供 title 或 path；以上是已启用媒体根及其目录。",
            }
        root, target, error = self._resolve_target(roots, relative)
        if root is None or target is None:
            return {"ok": False, "error": error}
        if not target.exists():
            return {"ok": False, "error": f"目录不存在：{relative}"}
        if not target.is_dir():
            return {"ok": False, "error": f"不是目录：{relative}"}
        return self._scan(root, target, depth=depth, limit=limit)


@dataclass(slots=True)
class ScanMediaLibraryTool:
    """Trigger a media-library scan over all enabled roots (admin only).

    与 API /api/v1/media-roots/scan-all 同一底层(enqueue_scan); API 要求
    administrator 角色, 工具在这里同样硬性要求 is_admin, 外加
    monitor.force_refresh 权限门禁, 不弱化原有边界。只读 NAS 文件并更新
    媒体库索引, 不删除任何文件。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="scan_media_library",
        description="刷新片库：触发媒体库扫描，重新扫描全部已启用的媒体目录并把新文件入库（可选全量深度扫描）。用户说「刷新片库/扫描新媒体/片库没更新」时使用。扫描在后台执行，完成后片库自动更新。",
        parameters={
            "type": "object",
            "properties": {
                "full": {"type": "boolean", "description": "是否全量深度扫描（默认 false 只查增量）"},
            },
        },
        required_permission="monitor.force_refresh",
        risk="medium",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        if not context.is_admin:
            return {"ok": False, "error": "刷新片库需要管理员权限"}
        library = getattr(context.runtime, "media_library", None)
        if library is None:
            return {"ok": False, "error": "媒体库服务不可用"}
        try:
            root_ids = [int(row["id"]) for row in library.repository.list_roots(enabled_only=True)]
        except Exception as exc:
            return {"ok": False, "error": f"读取媒体目录失败: {type(exc).__name__}"}
        if not root_ids:
            return {"ok": False, "error": "没有已启用的媒体目录"}
        full = bool(arguments.get("full"))
        try:
            job = library.enqueue_scan(
                root_ids,
                full=full,
                owner={"id": str(context.user_id or ""), "username": ""},
            )
        except Exception as exc:
            return {"ok": False, "error": f"扫描任务创建失败: {type(exc).__name__}"}
        return {
            "ok": True,
            "job_id": str((job or {}).get("id") or ""),
            "roots": len(root_ids),
            "full": full,
            "message": f"已开始扫描 {len(root_ids)} 个媒体目录（{'全量' if full else '增量'}），完成后片库自动更新。",
        }


@dataclass(slots=True)
class UpdateMyPreferencesTool:
    """Update the requesting user's own display preferences (self-scoped).

    只开放用户可感知的显示/行为偏好; series_installments/episode_sources/
    last_discover_day 是观看进度与深链的技术字段, 不开放给模型, 防止破坏
    续播映射。写范围永远是 context.user_id 本人, 与 PATCH /api/v1/preferences
    的 current_user 权限对齐。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="update_my_preferences",
        description="修改当前用户自己的偏好设置：片库筛选(全部/连载中/完结)/排序/只看自己/极简卡片、列表密度、界面语言/界面字号/界面字体、一键追番默认开关、弹幕总开关/字体/显示参数(透明度/字号/速度/密度/显示区域)、音量/静音、播放画质模式。用户说「帮我把弹幕关了/透明度调低点/默认只看连载中/界面换成日文」时使用。",
        parameters={
            "type": "object",
            "properties": {
                "status_filter": {"type": "string", "enum": ["all", "ongoing", "completed"], "description": "片库筛选"},
                "mine_only": {"type": "boolean", "description": "片库只看自己的"},
                "library_sort": {"type": "string", "enum": ["default", "title", "rating", "updated", "watched"], "description": "片库排序"},
                "library_minimal_cards": {"type": "boolean", "description": "片库极简卡片模式"},
                "ui_language": {"type": "string", "enum": ["zh-Hans", "zh-Hant", "ja", "en"], "description": "界面语言"},
                "ui_font": {"type": "string", "description": "界面字体 id（≤64 字符，来自界面字体列表）"},
                "ui_font_scale": {"type": "number", "description": "界面字号缩放 0.85-1.3"},
                "density": {"type": "string", "enum": ["compact", "comfortable"], "description": "列表密度"},
                "follow_quick_auto": {"type": "boolean", "description": "一键快速自动追番默认开关"},
                "danmaku_enabled": {"type": "boolean", "description": "弹幕总开关"},
                "player_volume": {"type": "number", "description": "播放音量 0-1"},
                "player_muted": {"type": "boolean", "description": "静音"},
                "player_playback_mode": {"type": "string", "enum": ["auto", "data-saver", "original", "manual"], "description": "播放画质模式"},
                "danmaku_settings": {
                    "type": "object",
                    "description": "弹幕显示参数, 可选键: show_scrolling/show_fixed/show_colored/scale_with_screen(布尔), display_area(0.25-1), density(sparse/normal/more/dense), opacity(0.2-1), font_scale(0.6-1.6), speed(0.5-2), font_id(字体库 16-24 位十六进制 ID，空字符串恢复默认字体)",
                    "properties": {
                        "show_scrolling": {"type": "boolean"},
                        "show_fixed": {"type": "boolean"},
                        "show_colored": {"type": "boolean"},
                        "scale_with_screen": {"type": "boolean"},
                        "display_area": {"type": "number"},
                        "density": {"type": "string", "enum": ["sparse", "normal", "more", "dense"]},
                        "opacity": {"type": "number"},
                        "font_scale": {"type": "number"},
                        "speed": {"type": "number"},
                        "font_id": {"type": "string"},
                    },
                },
            },
        },
        risk="low",
        effect="mutate",
    )

    _DANMAKU_BOOL_KEYS: ClassVar[tuple[str, ...]] = ("show_scrolling", "show_fixed", "show_colored", "scale_with_screen")
    _DANMAKU_ENUM_KEYS: ClassVar[dict[str, set[str]]] = {"density": {"sparse", "normal", "more", "dense"}}
    _DANMAKU_RANGE_KEYS: ClassVar[dict[str, tuple[float, float]]] = {
        "display_area": (0.25, 1.0),
        "opacity": (0.2, 1.0),
        "font_scale": (0.6, 1.6),
        "speed": (0.5, 2.0),
    }
    _DANMAKU_FONT_ID_RE: ClassVar[re.Pattern[str]] = re.compile(r"^(?:|[a-fA-F0-9]{16,24})$")

    def _sanitized_danmaku(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        cleaned: dict[str, Any] = {}
        for key in self._DANMAKU_BOOL_KEYS:
            if key in raw:
                cleaned[key] = bool(raw[key])
        for key, allowed in self._DANMAKU_ENUM_KEYS.items():
            if key in raw and str(raw[key]) in allowed:
                cleaned[key] = str(raw[key])
        for key, (low, high) in self._DANMAKU_RANGE_KEYS.items():
            if key not in raw:
                continue
            try:
                value = float(raw[key])
            except (TypeError, ValueError):
                continue
            if low <= value <= high:
                cleaned[key] = value
        if "font_id" in raw:
            font_id = str(raw["font_id"] or "").strip()
            if self._DANMAKU_FONT_ID_RE.fullmatch(font_id):
                cleaned["font_id"] = font_id.lower()
        return cleaned or None

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        if not getattr(context, "user_id", ""):
            return {"ok": False, "error": "缺少用户身份, 无法修改偏好"}
        patch: dict[str, Any] = {}
        for key in ("mine_only", "follow_quick_auto", "danmaku_enabled", "player_muted"):
            if arguments.get(key) is not None:
                patch[key] = bool(arguments[key])
        if arguments.get("status_filter") in {"all", "ongoing", "completed"}:
            patch["status_filter"] = str(arguments["status_filter"])
        if arguments.get("library_sort") in {"default", "title", "rating", "updated", "watched"}:
            patch["library_sort"] = str(arguments["library_sort"])
        if arguments.get("library_minimal_cards") is not None:
            patch["library_minimal_cards"] = bool(arguments["library_minimal_cards"])
        if arguments.get("ui_language") in {"zh-Hans", "zh-Hant", "ja", "en"}:
            patch["ui_language"] = str(arguments["ui_language"])
        if arguments.get("ui_font") is not None:
            font_id = str(arguments["ui_font"]).strip()[:64]
            if font_id:
                patch["ui_font"] = font_id
        if arguments.get("ui_font_scale") is not None:
            try:
                font_scale = float(arguments["ui_font_scale"])
            except (TypeError, ValueError):
                return {"ok": False, "error": "ui_font_scale 必须是 0.85-1.3 的数字"}
            if not 0.85 <= font_scale <= 1.3:
                return {"ok": False, "error": "ui_font_scale 必须在 0.85-1.3 之间"}
            patch["ui_font_scale"] = font_scale
        if arguments.get("density") in {"compact", "comfortable"}:
            patch["density"] = str(arguments["density"])
        if arguments.get("player_playback_mode") in {"auto", "data-saver", "original", "manual"}:
            patch["player_playback_mode"] = str(arguments["player_playback_mode"])
        if arguments.get("player_volume") is not None:
            try:
                volume = float(arguments["player_volume"])
            except (TypeError, ValueError):
                return {"ok": False, "error": "player_volume 必须是 0-1 的数字"}
            if not 0 <= volume <= 1:
                return {"ok": False, "error": "player_volume 必须在 0-1 之间"}
            patch["player_volume"] = volume
        danmaku = self._sanitized_danmaku(arguments.get("danmaku_settings"))
        if danmaku:
            patch["danmaku_settings"] = danmaku
        if not patch:
            return {"ok": False, "error": "没有可识别的偏好字段, 请参照工具参数说明"}
        try:
            updated = context.runtime.repository.patch_preferences(str(context.user_id), patch)
        except Exception as exc:
            return {"ok": False, "error": f"偏好保存失败: {type(exc).__name__}"}
        return {
            "ok": True,
            "message": "已更新偏好: " + ", ".join(sorted(patch)),
            "preferences": {key: updated.get(key) for key in sorted(patch)},
        }


def build_builtin_tool_registry(
    *,
    clean_text: CleanText,
    normalized: NormalizeText,
) -> AgentToolRegistry:
    """Create the stable built-in tool set in model-visible order."""

    # Lazy import keeps the aggregate tools free to reuse built-in helpers
    # without an import cycle at module load time.
    from .aggregate_tools import LookupWorkTool, SystemOverviewTool
    from .control_tools import ControlDownloadTool, ControlJobTool, FollowAnimeTool
    from .download_tools import DeleteDownloadTool, GetDownloadFilesTool
    from .memory_tools import ManageUserMemoryTool, SearchUserSessionsTool
    from .pikpak_tools import PikPakStatusTool
    from .plan_tool import UpdatePlanTool
    from .quark_netdisk_tools import (
        QuarkNetdiskBrowseTool,
        QuarkNetdiskFetchCancelTool,
        QuarkNetdiskListTool,
        QuarkNetdiskTool,
    )
    from .settings_tools import (
        GetSystemSettingsTool,
        ManageInviteCodesTool,
        UpdateSystemSettingsTool,
    )
    from .skills import LoadSkillTool
    from .subtitle_tools import StartSubtitleTranslationTool
    from .visual_tools import RenderUITool, SearchImagesTool

    return AgentToolRegistry(
        [
            LoadSkillTool(clean_text),
            UpdatePlanTool(clean_text),
            LookupWorkTool(clean_text, normalized),
            SearchBangumiTool(clean_text),
            SearchBangumiByTagTool(clean_text),
            BrowseAiringCalendarTool(clean_text),
            FindRelatedBangumiTool(clean_text),
            FindPersonWorksTool(clean_text),
            GetBangumiSubjectTool(clean_text),
            SystemOverviewTool(clean_text),
            PikPakStatusTool(clean_text),
            SearchMikanTool(clean_text),
            SearchLocalLibraryTool(clean_text, normalized),
            BrowseMediaFilesTool(clean_text),
            ListUserLibraryTool(clean_text, normalized),
            GetWatchHistoryTool(clean_text),
            ListDownloadIssuesTool(clean_text),
            SearchResourcesTool(clean_text),
            SearchWebTool(clean_text),
            SearchImagesTool(clean_text),
            RenderUITool(clean_text),
            ReadWebPageTool(clean_text),
            ListSubscriptionsTool(clean_text),
            FollowAnimeTool(clean_text),
            ListRecentJobsTool(clean_text),
            StartSubtitleTranslationTool(clean_text),
            ControlJobTool(clean_text),
            ListActiveDownloadsTool(clean_text),
            GetDownloadStatusTool(clean_text),
            GetDownloadFilesTool(clean_text),
            SetDownloadPriorityTool(clean_text),
            ControlDownloadTool(clean_text),
            DeleteDownloadTool(clean_text),
            QuarkFetchDownloadTool(clean_text),
            QuarkNetdiskTool(
                QuarkNetdiskSearchTool(clean_text),
                QuarkNetdiskListTool(),
                QuarkNetdiskBrowseTool(),
            ),
            QuarkNetdiskSearchTool(clean_text),
            QuarkNetdiskListTool(),
            QuarkNetdiskBrowseTool(),
            QuarkNetdiskFetchStatusTool(clean_text),
            QuarkNetdiskFileActionTool(clean_text),
            QuarkNetdiskFetchTool(clean_text),
            QuarkNetdiskFetchCancelTool(clean_text),
            QuarkNetdiskBackfillTool(clean_text),
            QbSeedDownloadedOnlyTool(clean_text),
            DownloadBestReleaseTool(clean_text),
            ForceRefreshSubjectTool(clean_text),
            ManageUserAccountTool(clean_text),
            RetryDownloadTool(clean_text),
            RefreshStatusTool(clean_text),
            ListScrapeReviewsTool(clean_text),
            ResolveScrapeReviewTool(clean_text),
            ScanMediaLibraryTool(clean_text),
            UpdateMyPreferencesTool(clean_text),
            ManageUserMemoryTool(clean_text),
            SearchUserSessionsTool(clean_text),
            GetSystemSettingsTool(clean_text),
            UpdateSystemSettingsTool(clean_text),
            ManageInviteCodesTool(clean_text),
        ]
    )
