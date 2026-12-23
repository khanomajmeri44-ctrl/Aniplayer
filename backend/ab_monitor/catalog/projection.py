"""Episode state, broadcast grace and retry/playback projection rules."""

from __future__ import annotations

import datetime as dt
import functools
import re
from collections.abc import Callable
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..rules.combined_video import combined_cards
from ..rules.episodes import (
    episode_number_from_detail,
    episode_numbering_plan,
    extract_episode_number,
    extract_special_episode_number,
    official_episode_numbers,
    safe_episode_number,
)
from ..rules.installments import annotate_series_installments, season_identity_from_title
from ..rules.sources import (
    aggregate_qb_progress,
    download_progress_line_without_recursing,
    format_size,
    format_speed,
    magnet_from_source,
    qb_media_is_processing_or_failed,
    qb_transfer_percent,
    torrent_hash_from_url,
)

_T = TypeVar("_T")
# qB 的准备/校验态同样属于「进行中」: 换源刚提交时任务常处于
# checkingResumeData 0%, 若不算 active, 剧集会继续显示「缺失」且
# 前端不会开始轮询进度。
ACTIVE_QB_STATES = {
    "downloading",
    "forcedDL",
    "stalledDL",
    "metaDL",
    "forcedMetaDL",
    "queuedDL",
    "checkingDL",
    "checkingUP",
    "checkingResumeData",
    "allocating",
    "moving",
}
_ACTIVE_STATUS_TEXT = {
    "downloading": "下载中",
    "forcedDL": "下载中",
    "checkingDL": "校验文件",
    "checkingUP": "校验文件",
    "checkingResumeData": "准备下载",
    "metaDL": "获取元数据",
    "forcedMetaDL": "获取元数据",
    "queuedDL": "排队中",
    "stalledDL": "等待种子",
    "allocating": "分配空间",
    "moving": "整理文件",
}
# B2 目录码: 与 _ACTIVE_STATUS_TEXT 同源的语言中立细粒度状态, Web 按
# catalog.status.* 键查看时渲染; 中文 status_text 保留为兼容字段。
_ACTIVE_STATUS_CODE = {
    "downloading": "downloading",
    "forcedDL": "downloading",
    "checkingDL": "checking",
    "checkingUP": "checking",
    "checkingResumeData": "preparing",
    "metaDL": "fetching_metadata",
    "forcedMetaDL": "fetching_metadata",
    "queuedDL": "queued",
    "stalledDL": "waiting_seeds",
    "allocating": "allocating",
    "moving": "moving",
}
_ACTIVE_STATUS_PRIORITY = {
    "downloading": 8,
    "forcedDL": 8,
    "checkingDL": 6,
    "checkingResumeData": 6,
    "metaDL": 5,
    "forcedMetaDL": 5,
    "allocating": 4,
    "moving": 4,
    "queuedDL": 3,
    "stalledDL": 2,
}


def active_download_status_text(qbs: list[dict[str, Any]]) -> str:
    if not qbs:
        return "下载中"
    best = max(qbs, key=lambda qb: _ACTIVE_STATUS_PRIORITY.get(str(qb.get("state") or ""), 0))
    return _ACTIVE_STATUS_TEXT.get(str(best.get("state") or ""), "下载中")


def active_download_status_code(qbs: list[dict[str, Any]]) -> str:
    if not qbs:
        return "downloading"
    best = max(qbs, key=lambda qb: _ACTIVE_STATUS_PRIORITY.get(str(qb.get("state") or ""), 0))
    return _ACTIVE_STATUS_CODE.get(str(best.get("state") or ""), "downloading")


def local_today() -> dt.date:
    return dt.datetime.now().date()


def parse_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def torrent_row_hash(row: dict[str, Any]) -> str | None:
    qb_hash = (row.get("qb_hash") or "").lower().strip()
    if re.fullmatch("[a-f0-9]{40}", qb_hash):
        return qb_hash
    url_hash = torrent_hash_from_url(row.get("url"))
    recorded_hash = str(row.get("hash") or "").strip().lower()
    return url_hash or (recorded_hash if re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", recorded_hash) else None)


def magnet_from_torrent_row(row: dict[str, Any]) -> str | None:
    return magnet_from_source(row.get("name"), row.get("url"), torrent_row_hash(row))


def torrent_source_from_row(row: dict[str, Any]) -> dict[str, Any] | None:
    url = row.get("url") or ""
    info_hash = torrent_row_hash(row)
    if not url and (not info_hash):
        return None
    return {
        "source_type": "subscription",
        "id": row.get("id"),
        "torrent_id": row.get("id"),
        "name": row.get("name") or "",
        "url": url,
        "hash": info_hash,
        "magnet": magnet_from_torrent_row(row),
        "episode": torrent_episode_number(row),
    }


def build_special_episode_statuses(
    special_episodes: list[dict[str, Any]],
    local: dict[str, Any],
    qb_related: list[dict[str, Any]],
    related_torrents: list[dict[str, Any]],
    rss_sources: list[dict[str, Any]],
    *,
    today_fn: Callable[[], dt.date] = local_today,
) -> list[dict[str, Any]]:
    if not special_episodes:
        return []

    def with_special_episode(row: dict[str, Any], *fields: str) -> dict[str, Any] | None:
        number = safe_episode_number(row.get("episode")) if row.get("episode_kind") == "sp" else None
        if number is None:
            number = next(
                (
                    extract_special_episode_number(row.get(field))
                    for field in fields
                    if extract_special_episode_number(row.get(field)) is not None
                ),
                None,
            )
        if number is None:
            return None
        cloned = dict(row)
        cloned["episode"] = number
        label = f"E{number:03.0f}" if float(number).is_integer() else f"E{number:g}"
        cloned["name"] = label + " " + str(row.get("name") or "")
        cloned["content_path"] = label + " " + str(row.get("content_path") or "")
        return cloned

    special_local = dict(local)
    special_local["files"] = []
    for row in local.get("files") or []:
        cloned = with_special_episode(row, "name", "relative")
        if cloned:
            special_local["files"].append(cloned)
    special_qb = [cloned for row in qb_related if (cloned := with_special_episode(row, "name", "content_path"))]
    special_torrents = [cloned for row in related_torrents if (cloned := with_special_episode(row, "name", "url"))]
    special_sources = [cloned for row in rss_sources if (cloned := with_special_episode(row, "name", "url"))]
    statuses, _ = build_episode_statuses(
        len(special_episodes),
        special_episodes,
        special_local,
        special_qb,
        special_torrents,
        special_sources,
        [],
        include_special_rows=True,
        today_fn=today_fn,
    )
    for row in statuses:
        row["episode_kind"] = "sp"
        row["episode_key"] = f"sp:{float(row.get('episode') or 0):g}"
    return statuses


def safe_episode_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def qb_episode_number(qb: dict[str, Any]) -> float | None:
    for field in ("name", "content_path"):
        ep = extract_episode_number(str(qb.get(field) or ""))
        if ep is not None:
            return ep
    return None


def torrent_episode_number(row: dict[str, Any]) -> float | None:
    for field in ("name", "url"):
        ep = extract_episode_number(str(row.get(field) or ""))
        if ep is not None:
            return ep
    return None


def expected_episode_numbers(
    expected_count: int, main_episodes: list[dict[str, Any]], known_numbers: set[float]
) -> list[float]:
    detail_numbers = [
        ep
        for ep in (safe_episode_number(row.get("sort") or row.get("ep")) for row in main_episodes)
        if ep is not None and ep > 0
    ]
    if detail_numbers:
        return sorted(set(detail_numbers))
    if expected_count <= 0:
        return []
    start: Any = 1
    if known_numbers:
        first_known = min(known_numbers)
        if first_known > expected_count:
            start = first_known
    return list(range(start, start + expected_count))


def detect_global_numbering(
    expected_count: int, main_episodes: list[dict[str, Any]], known_numbers: set[float]
) -> dict[str, Any]:
    official_numbers = official_episode_numbers(main_episodes)
    official_max = max(official_numbers) if official_numbers else int(expected_count or 0)
    known_min = min(known_numbers) if known_numbers else None
    known_max = max(known_numbers) if known_numbers else None
    high_numbers = [number for number in known_numbers if official_max and number > official_max + 3]
    official_hits = known_numbers & official_numbers
    global_mode = bool(known_numbers and official_max and high_numbers and (not official_hits))
    return {
        "mode": "global" if global_mode else "official",
        "global": global_mode,
        "official_episode_count": official_max,
        "known_min": known_min,
        "known_max": known_max,
        "tracked_count": len(known_numbers),
    }


def official_expected_count(
    subject: dict[str, Any] | None, main_episodes: list[dict[str, Any]], aired_episodes: list[dict[str, Any]]
) -> int:
    value = subject if isinstance(subject, dict) else {}
    try:
        declared_main = max(0, int(value.get("eps") or 0))
    except (TypeError, ValueError):
        declared_main = 0
    try:
        declared_total = max(0, int(value.get("total_episodes") or 0))
    except (TypeError, ValueError):
        declared_total = 0
    listed_main = len(main_episodes)
    if declared_main:
        return max(declared_main, listed_main)
    if declared_total:
        return max(declared_total, listed_main)
    return listed_main or len(aired_episodes)


def remap_local_season_episode_aliases(
    local_by_episode: dict[float, list[dict[str, Any]]],
    official_numbers: set[float],
    explicit_aliases: dict[float, float] | None = None,
) -> dict[float, list[dict[str, Any]]]:
    if not local_by_episode:
        return local_by_episode
    explicit_aliases = explicit_aliases or {}
    if not official_numbers and (not explicit_aliases):
        return local_by_episode
    official_sorted = sorted(number for number in official_numbers if number > 0)
    if len(official_sorted) < 2 and (not explicit_aliases):
        return local_by_episode
    official_start = official_sorted[0] if official_sorted else 1
    if official_start <= 1 and (not explicit_aliases):
        return local_by_episode
    official_set = set(official_sorted)
    remapped: dict[float, list[dict[str, Any]]] = {}
    for episode, files in local_by_episode.items():
        target_episode = episode
        if episode in explicit_aliases:
            target_episode = explicit_aliases[episode]
        elif official_start > 1 and episode not in official_set and (episode > 0):
            candidate = official_start + episode - 1
            if candidate in official_set:
                target_episode = candidate
        for file_entry in files:
            if target_episode == episode:
                mapped_file = file_entry
            else:
                mapped_file = dict(file_entry)
                mapped_file["episode"] = target_episode
                mapped_file["episode_alias"] = episode
                mapped_file["episode_alias_rule"] = "season-local-to-official"
            remapped.setdefault(target_episode, []).append(mapped_file)
    return remapped


def local_episode_aliases_from_qb_sizes(
    local_by_episode: dict[float, list[dict[str, Any]]],
    qb_by_episode: dict[float, list[dict[str, Any]]],
    official_max: float,
) -> dict[float, float]:
    candidates: dict[float, set[float]] = {}
    for local_ep, files in local_by_episode.items():
        if local_ep <= 0 or (official_max and local_ep > official_max):
            continue
        sizes = {
            int(file.get("size") or 0)
            for file in files
            if file.get("kind") == "video" and int(file.get("size") or 0) > 2000000
        }
        if not sizes:
            continue
        for global_ep, qbs in qb_by_episode.items():
            if global_ep <= local_ep + 3 or (official_max and global_ep <= official_max + 3):
                continue
            if any(int(qb.get("size") or 0) in sizes for qb in qbs):
                candidates.setdefault(local_ep, set()).add(global_ep)
    return {local_ep: next(iter(values)) for local_ep, values in candidates.items() if len(values) == 1}


def episode_air_sets(
    main_episodes: list[dict[str, Any]], *, today_fn: Callable[[], dt.date] = local_today
) -> tuple[set[float], set[float], set[float], dict[float, dict[str, Any]]]:
    aired: set[float] = set()
    upcoming: set[float] = set()
    undated: set[float] = set()
    meta: dict[float, dict[str, Any]] = {}
    today_value = today_fn()
    for row in main_episodes:
        number = episode_number_from_detail(row)
        if number is None or number <= 0:
            continue
        meta[number] = row
        airdate = parse_date(row.get("airdate"))
        if airdate and airdate < today_value:
            aired.add(number)
        elif airdate and airdate >= today_value:
            upcoming.add(number)
        else:
            undated.add(number)
    return (aired, upcoming, undated, meta)


def _tip(
    tooltip: list[str], tooltip_lines: list[dict[str, Any]], text: str, key: str, params: dict[str, Any] | None = None
) -> None:
    """中文兼容行与目录码行成对写入(B023: 经 functools.partial 绑定, 避免闭包环变量)。"""
    tooltip.append(text)
    tooltip_lines.append({"key": key, "params": params or {}})


def download_progress_line(qbs: list[dict[str, Any]]) -> str:
    if not qbs:
        return "下载进度: qB 中未匹配到任务"
    progress = aggregate_qb_progress(qbs)
    total_size = progress["total_size"]
    completed = progress["completed_size"]
    speed = progress["download_speed"]
    ratio = progress["ratio"]
    text = f"下载进度: {qb_transfer_percent(ratio):.1f}%"
    if total_size > 0:
        text += f" · {format_size(completed)} / {format_size(total_size)}"
    text += f" · {format_speed(speed)}"
    if speed > 0 and total_size > completed:
        eta_seconds = int((total_size - completed) / speed)
        minutes = eta_seconds // 60
        eta = f"{minutes} 分钟" if minutes < 60 else f"{minutes // 60} 小时 {minutes % 60} 分钟"
        text += f" · 预计剩余 {eta}"
    return text


def _neutral_eta(minutes: int) -> str:
    """预计剩余时长的语言中立格式(单位用国际通用缩写, 与 GB/MB/s 同口径)。"""
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def download_progress_tooltip_entry(qbs: list[dict[str, Any]]) -> dict[str, Any]:
    """下载进度 tooltip 行的语言中立键+参数(B2 目录码), 与中文行同数据源。

    键按 size/eta 有无拆四个变体, 保证各语言模板无空洞占位。
    """
    if not qbs:
        return {"key": "catalog.tooltip.downloadProgressNoTask", "params": {}}
    progress = aggregate_qb_progress(qbs)
    total_size = progress["total_size"]
    completed = progress["completed_size"]
    speed = progress["download_speed"]
    ratio = progress["ratio"]
    params: dict[str, Any] = {"percent": f"{qb_transfer_percent(ratio):.1f}", "speed": format_speed(speed)}
    has_size = total_size > 0
    if has_size:
        params["size"] = f"{format_size(completed)} / {format_size(total_size)}"
    has_eta = speed > 0 and total_size > completed
    if has_eta:
        params["eta"] = _neutral_eta(int((total_size - completed) / speed) // 60)
    key = "catalog.tooltip.downloadProgress"
    if has_size and has_eta:
        key = "catalog.tooltip.downloadProgressSizeEta"
    elif has_size:
        key = "catalog.tooltip.downloadProgressSize"
    elif has_eta:
        key = "catalog.tooltip.downloadProgressEta"
    return {"key": key, "params": params}


def aggregate_completed_file_progress(files: list[dict[str, Any]]) -> dict[str, Any]:
    total_size = sum(int(file.get("size") or 0) for file in files)
    return {
        "ratio": 1.0,
        "percent": 100.0,
        "total_size": total_size,
        "completed_size": total_size,
        "download_speed": 0,
        "eta_seconds": None,
        "label": download_progress_line_without_recursing(1.0, total_size, total_size, 0),
    }


def episode_matches_season(row: dict[str, Any], season: int | None, expected_count: int) -> bool:
    if not season or row.get("upload_episode_bound") is True:
        return True
    name = str(row.get("name") or "")
    match = re.search("\\bS0*(\\d{1,2})E0*(\\d{1,3})\\b", name, re.I)
    identity = season_identity_from_title(name)
    if match and int(match.group(1)) == 1 and season > 1:
        # A release may restart S01 inside an explicitly named sequel.
        prefix = name[:match.start()].strip()
        parent_season = season_identity_from_title(prefix)
        if parent_season and parent_season.get("season") == season:
            return True
        if re.search(rf"(?<=[A-Za-z!！?？])\s+{season}$", prefix):
            return True
    named_season = int(match.group(1)) if match else (identity or {}).get("season")
    absolute_s1 = bool(match and int(match.group(1)) == 1 and (int(match.group(2)) > expected_count > 0))
    return not named_season or named_season == season or absolute_s1


def build_episode_statuses(
    expected_count: int,
    main_episodes: list[dict[str, Any]],
    local: dict[str, Any],
    qb_related: list[dict[str, Any]],
    related_torrents: list[dict[str, Any]],
    rss_sources: list[dict[str, Any]],
    rss_collection_sources: list[dict[str, Any]] | None = None,
    *,
    season: int | None = None,
    include_special_rows: bool = False,
    today_fn: Callable[[], dt.date] = local_today,
    auto_refresh_download: Callable[[], bool] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:

    def is_special_row(row: dict[str, Any], *fields: str) -> bool:
        if include_special_rows:
            return False
        if row.get("episode_kind") == "sp":
            return True
        if any(extract_special_episode_number(row.get(field)) is not None for field in fields):
            return True
        return not episode_matches_season(row, season, expected_count)

    local_by_episode: dict[float, list[dict[str, Any]]] = {}
    other_season_by_episode: dict[float, list[dict[str, Any]]] = {}
    for file_entry in local.get("files") or []:
        if file_entry.get("kind") != "video":
            continue
        ep = 0.0 if file_entry.get("episode") == 0 else safe_episode_number(file_entry.get("episode"))
        if is_special_row(file_entry, "name", "relative"):
            # 季号不符的文件通常属于共享目录里的别的季; 只有本季缺同集文件时兜底
            # (生产: 赛博朋克 2 订阅 season 1, 发布文件名 S02E01, 该集被误判缺失)。
            if ep is not None and ep > 0 and file_entry.get("episode_kind") != "sp":
                other_season_by_episode.setdefault(ep, []).append(file_entry)
            continue
        if ep is not None:
            local_by_episode.setdefault(ep, []).append(file_entry)
    qb_by_episode: dict[float, list[dict[str, Any]]] = {}
    for qb in qb_related:
        candidates = qb.get("_file_entries") or [qb]
        for candidate in candidates:
            if is_special_row(candidate, "name", "content_path"):
                continue
            ep = qb_episode_number(candidate)
            if ep is not None:
                qb_by_episode.setdefault(ep, []).append(candidate)
    torrent_by_episode: dict[float, list[dict[str, Any]]] = {}
    for row in related_torrents:
        if is_special_row(row, "name", "url"):
            continue
        ep = torrent_episode_number(row)
        if ep is not None:
            torrent_by_episode.setdefault(ep, []).append(row)
    source_by_episode: dict[float, list[dict[str, Any]]] = {}
    for row in related_torrents:
        if is_special_row(row, "name", "url"):
            continue
        source = torrent_source_from_row(row)
        ep = safe_episode_number(source.get("episode")) if source else None
        if source and ep is not None:
            source_by_episode.setdefault(ep, []).append(source)
    for source in rss_sources:
        if is_special_row(source, "name", "url"):
            continue
        ep = safe_episode_number(source.get("episode"))
        if ep is not None:
            existing_hashes = {item.get("hash") for item in source_by_episode.get(ep, []) if item.get("hash")}
            existing_urls = {item.get("url") for item in source_by_episode.get(ep, []) if item.get("url")}
            if (source.get("hash") and source.get("hash") in existing_hashes) or (
                source.get("url") and source.get("url") in existing_urls
            ):
                continue
            source_by_episode.setdefault(ep, []).append(source)
    collection_by_episode: dict[float, list[dict[str, Any]]] = {}
    for source in rss_collection_sources or []:
        if is_special_row(source, "name"):
            continue
        start = safe_episode_int(source.get("episode_start"))
        end = safe_episode_int(source.get("episode_end"))
        if start is None or end is None or start <= 0 or (end < start) or (end - start > 200):
            continue
        for episode_number in range(start, end + 1):
            collection_by_episode.setdefault(episode_number, []).append(source)
    official_numbers = official_episode_numbers(main_episodes)
    alias_texts: list[str] = []
    for rows in torrent_by_episode.values():
        alias_texts.extend(str(row.get("name") or "") for row in rows)
    for sources in source_by_episode.values():
        for source in sources:
            alias_texts.append(str(source.get("name") or ""))
    for files in local_by_episode.values():
        alias_texts.extend(str(file.get("name") or "") for file in files)
    for qbs in qb_by_episode.values():
        alias_texts.extend(str(qb.get("name") or "") for qb in qbs)
    explicit_aliases, projected_episodes = episode_numbering_plan(main_episodes, alias_texts)
    local_by_episode = remap_local_season_episode_aliases(local_by_episode, set(), explicit_aliases)
    qb_by_episode = remap_local_season_episode_aliases(qb_by_episode, set(), explicit_aliases)
    torrent_by_episode = remap_local_season_episode_aliases(torrent_by_episode, set(), explicit_aliases)
    source_by_episode = remap_local_season_episode_aliases(source_by_episode, set(), explicit_aliases)
    collection_by_episode = remap_local_season_episode_aliases(collection_by_episode, set(), explicit_aliases)
    official_numbers = official_episode_numbers(projected_episodes)
    known_numbers = (
        (set(local_by_episode) - {0})
        | set(qb_by_episode)
        | set(torrent_by_episode)
        | set(source_by_episode)
        | set(collection_by_episode)
    )
    official_aired, official_upcoming, _official_undated, official_meta = episode_air_sets(
        projected_episodes, today_fn=today_fn
    )
    has_official_episode_detail = bool(official_meta)
    numbering = detect_global_numbering(expected_count, projected_episodes, known_numbers)
    numbering["episode_aliases"] = {f"{local:g}": total for local, total in explicit_aliases.items()}
    numbering["display_mode"] = "season" if official_meta else "unresolved"
    numbering["season"] = season
    numbering["season_episode_count"] = expected_count
    use_official_air_state = has_official_episode_detail and (not numbering["global"])
    expected_numbers = (
        set()
        if numbering["global"]
        else set(expected_episode_numbers(expected_count, projected_episodes, known_numbers))
    )
    if numbering["global"] or not official_numbers:
        relevant_known_numbers = known_numbers
    else:
        relevant_known_numbers = known_numbers & official_numbers
    numbers = expected_numbers | relevant_known_numbers
    statuses: list[dict[str, Any]] = []
    for number in sorted({n for n in numbers if n > 0} | ({0.0} if 0 in local_by_episode else set())):
        files = local_by_episode.get(number) or (
            other_season_by_episode.get(number, []) if number in expected_numbers else []
        )
        qbs = qb_by_episode.get(number, [])
        rows = torrent_by_episode.get(number, [])
        sources = source_by_episode.get(number, [])
        covering_collections = collection_by_episode.get(number, [])
        completed_files = [file for file in files if file.get("completed")]
        completed_qb = [qb for qb in qbs if (qb.get("progress") or 0) >= 0.999
                        and not qb_media_is_processing_or_failed(qb.get("state"))]
        active_qb = [
            qb for qb in qbs if qb.get("state") in ACTIVE_QB_STATES or 0 < float(qb.get("progress") or 0) < 0.999
        ]
        missing_qb = [qb for qb in qbs if qb.get("state") == "missingFiles"]
        torrent_links = []
        for source in sources:
            if not source.get("url") and (not source.get("magnet")):
                continue
            torrent_links.append(
                {
                    "id": source.get("id"),
                    "torrent_id": source.get("torrent_id"),
                    "source_type": source.get("source_type") or "unknown",
                    "name": source.get("name") or "",
                    "url": source.get("url") or "",
                    "hash": source.get("hash"),
                    "magnet": source.get("magnet")
                    or magnet_from_source(source.get("name"), source.get("url"), source.get("hash")),
                }
            )
        if completed_files or completed_qb:
            status = "complete"
            status_text = "已下载"
            status_code = "downloaded"
            progress = (
                aggregate_qb_progress(completed_qb)
                if completed_qb
                else aggregate_completed_file_progress(completed_files)
            )
            upload_qb = completed_qb[0] if completed_qb else qbs[0] if qbs else None
        elif active_qb:
            status = "downloading"
            status_text = active_download_status_text(active_qb)
            status_code = active_download_status_code(active_qb)
            progress = aggregate_qb_progress(active_qb)
            upload_qb = active_qb[0]
        elif use_official_air_state and number not in official_aired:
            status = "upcoming"
            status_text = "未放送" if number in official_upcoming else "未确认放送"
            status_code = "not_aired" if number in official_upcoming else "unconfirmed_air"
            progress = aggregate_qb_progress(qbs)
            upload_qb = qbs[0] if qbs else None
        elif not use_official_air_state and number not in known_numbers:
            status = "upcoming"
            status_text = "未确认放送"
            status_code = "unconfirmed_air"
            progress = aggregate_qb_progress(qbs)
            upload_qb = qbs[0] if qbs else None
        else:
            status = "missing"
            status_text = "缺失"
            status_code = "missing"
            progress = aggregate_qb_progress(qbs)
            upload_qb = qbs[0] if qbs else None
        meta = official_meta.get(number)
        display_number = (meta or {}).get("display_episode", number)
        tooltip = [f"第 {display_number} 集", f"状态: {status_text}"]
        # B2 目录码: tooltip 前两行(集号/状态)由前端按 display_episode+status_code
        # 渲染, 这里只随行累积其余行的键+参数; 中文 tooltip 保持兼容原样。
        tooltip_lines: list[dict[str, Any]] = []
        tip = functools.partial(_tip, tooltip, tooltip_lines)

        if display_number != number:
            tip(f"资源总集号: {number}", "catalog.tooltip.resourceTotalEpisode", {"number": number})
        if meta and (not numbering["global"]):
            airdate = meta.get("airdate") or "-"
            episode_name = meta.get("name_cn") or meta.get("name") or ""
            if episode_name:
                tip(
                    f"官方放送日: {airdate} · {episode_name}",
                    "catalog.tooltip.officialAirdateNamed",
                    {"date": str(airdate), "name": str(episode_name)},
                )
            else:
                tip(f"官方放送日: {airdate}", "catalog.tooltip.officialAirdate", {"date": str(airdate)})
        elif numbering["global"]:
            tip("全局集数模式: 当前 RSS/文件使用跨季度连续编号，未按 Bangumi.tv 单季集数误报", "catalog.tooltip.globalNumbering")
        elif not has_official_episode_detail and number not in known_numbers:
            tip("Bangumi 分集详情暂未取到，先按未确认放送显示，避免误报缺失", "catalog.tooltip.noEpisodeDetail")
        if active_qb and (not completed_files) and (not completed_qb):
            entry = download_progress_tooltip_entry(active_qb)
            tip(download_progress_line(active_qb), str(entry["key"]), dict(entry["params"]))
        for file in completed_files[:3]:
            landed_label = "本地上传落盘" if file.get("manual_upload") else "落盘"
            landed_mb = f"{int(file.get('size') or 0) / 1024 / 1024:.1f}"
            tip(
                f"{landed_label}: {file.get('relative')} ({landed_mb} MB)",
                "catalog.tooltip.landedManual" if file.get("manual_upload") else "catalog.tooltip.landed",
                {"path": str(file.get("relative") or ""), "size": landed_mb},
            )
        if (
            completed_files
            and any(file.get("manual_upload") for file in completed_files)
            and qbs
            and (not completed_qb)
        ):
            tip("qB 尚未校验为 100%，但文件已通过本工具上传到目标路径", "catalog.tooltip.qbNotVerified")
        for qb in qbs[:4]:
            tip(
                f"qB: {qb.get('state') or '-'} {float(qb.get('progress') or 0) * 100:.1f}% {format_speed(qb.get('dlspeed'))} Seeds {qb.get('num_seeds') or 0} Peers {qb.get('num_leechs') or 0} - {qb.get('name') or '-'}",
                "catalog.tooltip.qbTask",
                {
                    "state": str(qb.get("state") or "-"),
                    "progress": f"{float(qb.get('progress') or 0) * 100:.1f}",
                    "speed": format_speed(qb.get("dlspeed")),
                    "seeds": int(qb.get("num_seeds") or 0),
                    "peers": int(qb.get("num_leechs") or 0),
                    "name": str(qb.get("name") or "-"),
                },
            )
        if rows and (not qbs):
            tip(f"AB 记录: {len(rows)} 条，qB 中未匹配到任务", "catalog.tooltip.abRecords", {"count": len(rows)})
        if missing_qb:
            tip(f"missingFiles: {len(missing_qb)} 个任务", "catalog.tooltip.missingFiles", {"count": len(missing_qb)})
        replacement_tips = [source for source in sources if source.get("source_type") == "replacement_history"]
        for source in replacement_tips[:2]:
            group_name = source.get("group_name") or "补源字幕组"
            title = source.get("name") or ""
            has_group = bool(source.get("group_name"))
            if has_group and title:
                key, params = "catalog.tooltip.replacementSourceTitled", {
                    "group": str(group_name), "title": str(title)
                }
            elif has_group:
                key, params = "catalog.tooltip.replacementSource", {"group": str(group_name)}
            elif title:
                key, params = "catalog.tooltip.replacementSourceNoGroupTitled", {"title": str(title)}
            else:
                key, params = "catalog.tooltip.replacementSourceNoGroup", {}
            tip(f"补源来源: {group_name}" + (f" · {title}" if title else ""), key, params)
        if not files and (not qbs) and (not rows):
            tip("本地目录和 qB 均未发现这一集", "catalog.tooltip.notFoundAnywhere")
        retry_source = next((source for source in sources if source.get("url") or source.get("magnet")), None)
        can_retry = bool(status == "missing" and retry_source and (not completed_files) and (not completed_qb))
        retry_unavailable_reason = None
        retry_unavailable_reason_code = None
        if status == "missing" and (not can_retry):
            if not retry_source:
                if covering_collections:
                    retry_unavailable_reason = (
                        "当前 RSS 有覆盖这一集的合集，但为避免误下整季，合集不会绑定到单集重下按钮"
                    )
                    retry_unavailable_reason_code = "collection_covered"
                else:
                    retry_unavailable_reason = "AB 数据库和当前 RSS 中都没有这一集的种子来源"
                    retry_unavailable_reason_code = "no_source"
            elif completed_files or completed_qb:
                retry_unavailable_reason = "这一集已完成，不需要重新下载"
                retry_unavailable_reason_code = "already_complete"
            else:
                retry_unavailable_reason = "当前来源缺少可提交到 qB 的链接"
                retry_unavailable_reason_code = "no_link"
            tip(retry_unavailable_reason, f"catalog.tooltip.retryReason.{retry_unavailable_reason_code}")
        if can_retry:
            auto_refresh = bool(auto_refresh_download and auto_refresh_download())
            if auto_refresh:
                tip("字幕组已有本集资源（磁力可复制），系统将自动补齐下载。", "catalog.tooltip.autoRefreshOn")
            else:
                tip("字幕组已有本集资源（磁力可复制），点「刷新下载」即可补齐。", "catalog.tooltip.autoRefreshManual")
        video_files = [
            {
                "index": index,
                "name": file.get("name") or "",
                "relative": file.get("relative") or "",
                "size": int(file.get("size") or 0),
                "manual_upload": bool(file.get("manual_upload")),
            }
            for index, file in enumerate(completed_files)
        ]
        statuses.append(
            {
                "episode": number,
                "display_episode": display_number,
                "official_episode": (meta or {}).get("official_episode"),
                "status": status,
                "status_text": status_text,
                "status_code": status_code,
                "official_airdate": meta.get("airdate") if meta and (not numbering["global"]) else None,
                "tooltip": "\n".join(tooltip),
                "tooltip_lines": tooltip_lines,
                "progress": progress,
                "torrent_links": torrent_links,
                "primary_qb_hash": upload_qb.get("hash") if upload_qb else None,
                "upload_target_hint": upload_qb.get("content_path") if upload_qb else None,
                "upload_expected_size": int(upload_qb.get("size") or 0) if upload_qb else None,
                "can_retry_download": can_retry,
                "resource_available": bool(retry_source),
                "retry_torrent_id": retry_source.get("torrent_id") if can_retry and retry_source else None,
                "retry_source_type": retry_source.get("source_type") if can_retry and retry_source else None,
                "retry_source_url": retry_source.get("url") if can_retry and retry_source else None,
                "retry_source_hash": retry_source.get("hash") if can_retry and retry_source else None,
                "retry_unavailable_reason": retry_unavailable_reason,
                "retry_unavailable_reason_code": retry_unavailable_reason_code,
                "playable": bool(video_files),
                "video_files": video_files,
                "local_files": len(files),
                "completed_files": len(completed_files),
                "qb_tasks": [compact_qb(qb) for qb in qbs[:8]],
                "ab_rows": len(rows),
                "rss_sources": sum(1 for source in sources if source.get("source_type") == "rss"),
                "rss_collection_sources": len(covering_collections),
            }
        )
    statuses.sort(key=lambda row: (row["display_episode"], row["episode"]))
    combined_cards(statuses, local.get("files") or [])
    return (statuses, numbering)


def state_counts(qb_torrents: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in qb_torrents:
        state = item.get("state") or item.get("status") or "unknown"
        counts[state] = counts.get(state, 0) + 1
    return counts


def unresolved_active_qb(
    active_qb: list[dict[str, Any]], episode_statuses: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Ignore stale qB download states already satisfied by a complete local file."""
    satisfied_hashes = completed_local_qb_hashes(episode_statuses)
    return [task for task in active_qb if not task.get("hash") or str(task.get("hash")).lower() not in satisfied_hashes]


def completed_local_qb_hashes(episode_statuses: list[dict[str, Any]]) -> set[str]:
    """Return exact qB hashes whose episode already has a complete local file."""
    return {
        str(task.get("hash") or "").lower()
        for episode in episode_statuses
        if int(episode.get("completed_files") or 0) > 0
        for task in episode.get("qb_tasks") or []
        if task.get("hash")
    }


def compact_qb(qb: dict[str, Any]) -> dict[str, Any]:
    return {
        "hash": qb.get("hash"),
        "name": qb.get("name"),
        "state": qb.get("state"),
        "progress": qb.get("progress"),
        "size": qb.get("size"),
        "completed": qb.get("completed"),
        "dlspeed": qb.get("dlspeed"),
        "num_seeds": qb.get("num_seeds"),
        "num_leechs": qb.get("num_leechs"),
        "priority": qb.get("priority"),
        "added_on": qb.get("added_on"),
        "availability": qb.get("availability"),
        "save_path": qb.get("save_path"),
        "content_path": qb.get("content_path"),
        "parent_name": qb.get("parent_name"),
        "file_index": qb.get("file_index"),
    }


def compact_torrent(row: dict[str, Any], qb_by_hash: dict[str, dict[str, Any]]) -> dict[str, Any]:
    hash_key = torrent_row_hash(row)
    qb = qb_by_hash.get(hash_key) if hash_key else None
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "url": row.get("url"),
        "hash": torrent_row_hash(row),
        "magnet": magnet_from_torrent_row(row),
        "downloaded": bool(row.get("downloaded")),
        "qb_hash": row.get("qb_hash"),
        "episode": extract_episode_number(row.get("name") or ""),
        "qb": compact_qb(qb) if qb else None,
    }


class CatalogProjectionService:
    def __init__(
        self, *, today_fn: Callable[[], dt.date] = local_today, execution: ExecutionControl | None = None,
        auto_refresh_download: Callable[[], bool] | None = None,
    ) -> None:
        self.today = today_fn
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.auto_refresh_download = auto_refresh_download

    def _project(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            result = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    def episodes(
        self,
        expected_count: int,
        main_episodes: list[dict[str, Any]],
        local: dict[str, Any],
        qb_related: list[dict[str, Any]],
        related_torrents: list[dict[str, Any]],
        rss_sources: list[dict[str, Any]],
        rss_collection_sources: list[dict[str, Any]] | None = None,
        *,
        season: int | None = None,
        include_special_rows: bool = False,
        auto_refresh_download: Callable[[], bool] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        provider = auto_refresh_download if auto_refresh_download is not None else self.auto_refresh_download
        return self._project(
            lambda: build_episode_statuses(
                expected_count,
                main_episodes,
                local,
                qb_related,
                related_torrents,
                rss_sources,
                rss_collection_sources,
                season=season,
                include_special_rows=include_special_rows,
                today_fn=self.today,
                auto_refresh_download=provider,
            )
        )

    def specials(
        self,
        special_episodes: list[dict[str, Any]],
        local: dict[str, Any],
        qb_related: list[dict[str, Any]],
        related_torrents: list[dict[str, Any]],
        rss_sources: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return self._project(
            lambda: build_special_episode_statuses(
                special_episodes, local, qb_related, related_torrents, rss_sources, today_fn=self.today
            )
        )

    def air_sets(
        self, main_episodes: list[dict[str, Any]]
    ) -> tuple[set[float], set[float], set[float], dict[float, dict[str, Any]]]:
        return self._project(lambda: episode_air_sets(main_episodes, today_fn=self.today))

    def expected_count(
        self, subject: dict[str, Any] | None, main_episodes: list[dict[str, Any]], aired_episodes: list[dict[str, Any]]
    ) -> int:
        return self._project(lambda: official_expected_count(subject, main_episodes, aired_episodes))

    def annotate_series(self, items: list[dict[str, Any]]) -> None:
        return self._project(lambda: annotate_series_installments(items))
