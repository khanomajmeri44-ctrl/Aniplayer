from __future__ import annotations

import email.utils
import re
import urllib.parse
from pathlib import Path
from typing import Any

DEFAULT_MAGNET_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.dler.org:6969/announce",
]

_QB_MEDIA_UNREADY_STATES = frozenset({
    "allocating", "checkingdl", "checkingup", "checkingresumedata", "error",
    "forcedmetadl", "metadl", "missingfiles", "moving",
})


def qb_media_is_processing_or_failed(state: object) -> bool:
    return str(state or "").lower() in _QB_MEDIA_UNREADY_STATES


def qb_transfer_percent(ratio: float) -> float:
    return min(round(ratio * 100, 1), 99.9) if ratio < 1 else 100.0


def aggregate_qb_progress(qbs: list[dict[str, Any]]) -> dict[str, Any]:
    total_size = sum(int(qb.get("size") or 0) for qb in qbs)
    completed = sum(
        max(
            int(qb.get("completed") or 0),
            int(int(qb.get("size") or 0) * max(0.0, min(1.0, float(qb.get("progress") or 0)))),
        )
        for qb in qbs
    )
    completed = min(completed, total_size) if total_size > 0 else completed
    speed = sum(int(qb.get("dlspeed") or 0) for qb in qbs)
    if total_size > 0:
        ratio = max(0.0, min(1.0, completed / total_size))
    else:
        values = [float(qb.get("progress") or 0) for qb in qbs if qb.get("progress") is not None]
        ratio = sum(values) / len(values) if values else 0.0
    eta_seconds = int((total_size - completed) / speed) if speed > 0 and total_size > completed else None
    return {
        "ratio": ratio,
        "percent": qb_transfer_percent(ratio),
        "total_size": total_size,
        "completed_size": completed,
        "download_speed": speed,
        "eta_seconds": eta_seconds,
        "label": download_progress_line_without_recursing(ratio, completed, total_size, speed),
    }


def download_progress_line_without_recursing(ratio: float, completed: int, total_size: int, speed: int) -> str:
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


def filter_matches_title(title: str, filter_text: str) -> bool:
    text = (filter_text or "").strip()
    if not text:
        return False
    target = title or ""
    if "\\d" in text and any(token in text for token in ("-", "~", "～")):
        target = re.sub(
            r"\bS\d{1,2}(?:v\d+)?\b\s*(?:[-_.]|\s)\s*\d{1,4}\b|\bS\d{1,2}E\d{1,4}\b",
            " ",
            target,
            flags=re.I,
        )
    try:
        return re.search(text, target, re.I) is not None
    except re.error:
        return text.lower() in target.lower()


def format_size(value: Any) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while number >= 1024 and idx < len(units) - 1:
        number /= 1024
        idx += 1
    return f"{number:.0f} {units[idx]}" if idx == 0 or number >= 10 else f"{number:.1f} {units[idx]}"


def format_speed(value: Any) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    units = ["B/s", "KB/s", "MB/s", "GB/s"]
    idx = 0
    while number >= 1024 and idx < len(units) - 1:
        number /= 1024
        idx += 1
    return f"{number:.0f} {units[idx]}" if idx == 0 or number >= 10 else f"{number:.1f} {units[idx]}"


def item_requirement_rejections(
    item: dict[str, Any],
    requirements: str,
    filters: list[str] | None = None,
    target_episode: int | None = None,
) -> list[str]:
    title = str(item.get("name") or "")
    flags = requirement_flags(requirements)
    markers = title_quality_markers(title)
    reasons: list[str] = []
    if item.get("is_collection"):
        reasons.append("合集资源")
    if item.get("episode") is None and not item.get("episode_label"):
        reasons.append("无法识别单集集数")
    if filters and any(filter_matches_title(title, item_filter) for item_filter in filters):
        reasons.append("命中排除词")
    if flags["avoid_batch"] and markers["batch"]:
        reasons.append("合集/批量发布")
    if flags["avoid_raw"] and markers["raw"] and not (markers["simplified"] or markers["traditional"] or markers["chinese"]):
        reasons.append("生肉或无字幕")
    # 720p 简中回退: 仅当显式开启且标题确为 720p 并带简中标记时放行;
    # 480p 与无清晰度标记的发布不受回退影响(避免「低清」被放宽)。
    accept_720p = bool(flags["accept_720p"] and markers["p720"] and markers["simplified"])
    if flags["require_hd"] and not markers["hd"] and not accept_720p:
        reasons.append("未标记 1080p 或更高清晰度")
    if flags["require_hd"] and markers["low"] and not markers["hd"] and not accept_720p:
        reasons.append("低于 1080p")
    if flags["require_chinese"]:
        if flags["simplified_only"] and not markers["simplified"]:
            reasons.append("不是简体中文字幕")
        elif not flags["simplified_only"] and not (markers["simplified"] or markers["traditional"] or markers["chinese"]):
            reasons.append("未标记中文字幕")
    return reasons


def magnet_from_source(name: str | None, url: str | None, info_hash: str | None = None) -> str | None:
    info_hash = (info_hash or torrent_hash_from_url(url) or "").lower().strip()
    if re.fullmatch(r"[a-f0-9]{40}", info_hash):
        exact_topic = f"urn:btih:{info_hash}"
    elif re.fullmatch(r"[a-f0-9]{64}", info_hash):
        exact_topic = f"urn:btmh:1220{info_hash}"
    else:
        return None
    params = [("xt", exact_topic)]
    if name:
        params.append(("dn", name))
    for tracker in DEFAULT_MAGNET_TRACKERS:
        params.append(("tr", tracker))
    return "magnet:?" + urllib.parse.urlencode(params, safe=":/")


def requirement_flags(requirements: str) -> dict[str, bool]:
    req = (requirements or "").lower()
    simplified_only = "simplified only" in req or "仅简体" in requirements or "只要简体" in requirements
    return {
        "require_hd": "1080" in req or "higher" in req or "以上" in requirements,
        "require_chinese": any(
            token in req for token in ("chinese", "subtitle", "subtitles", "chs", "cht")
        )
        or any(token in requirements for token in ("中文", "字幕", "简体", "繁体", "简中", "繁中")),
        "simplified_only": simplified_only,
        "avoid_raw": "raw ok" not in req and "生肉可接受" not in requirements,
        "avoid_batch": "batch ok" not in req and "合集可接受" not in requirements,
        # 「无 1080p 时 720p 可接受」回退开关(用户指定): 只放开分辨率下限,
        # 且实际接受仍要求标题带简中标记(见 item_requirement_rejections)。
        "accept_720p": "720p 可接受" in requirements or "720p可接受" in requirements,
    }


def source_quality_score(item: dict[str, Any]) -> float:
    title = str(item.get("name") or "")
    markers = title_quality_markers(title)
    language_variant = title_language_variant(title)
    score = 0.0
    if markers["hd"]:
        score += 30
    if language_variant == "chs":
        score += 30
    elif language_variant == "chi":
        score += 20
    elif language_variant == "cht":
        score += 14
    elif markers["chinese"]:
        score += 8
    if re.search(r"(?<!\d)v\d+(?=\s*(?:\[|\(|$)|[^\dA-Za-z.])", title, re.I):
        score += 2
    if markers["low"]:
        score -= 16
    if markers["raw"] and not (markers["simplified"] or markers["traditional"] or markers["chinese"]):
        score -= 45
    if markers["batch"] or item.get("is_collection"):
        score -= 60
    if item.get("hash"):
        score += 3
    if item.get("url") or item.get("magnet"):
        score += 3
    try:
        parsed = email.utils.parsedate_to_datetime(str(item.get("pubdate") or ""))
        score += min(max(parsed.timestamp() / 1_000_000_000, 0), 3)
    except Exception:
        pass
    return score


def title_language_variant(title: str) -> str | None:
    text = str(title or "")
    if re.search(r"(?<![A-Za-z0-9])CHI(?:[_\]\)\s.-]|$)|简繁|简繁日|简繁内", text, re.I):
        return "chi"
    if re.search(
        r"(?<![A-Za-z0-9])(?:CHS|GB)(?:[_\]\)\s.-]|$)|简体|简日|简中",
        text,
        re.I,
    ):
        return "chs"
    if re.search(r"(?<![A-Za-z0-9])CHT(?:[_\]\)\s.-]|$)|繁体|繁體|繁日|繁中|BIG5", text, re.I):
        return "cht"
    return None


def title_quality_markers(title: str) -> dict[str, bool]:
    text = title or ""
    lower = text.lower()
    return {
        "hd": bool(re.search(r"(?<!\d)(1080|2160)\s*p?(?!\d)|\b(4k|uhd)\b", lower, re.I)),
        "low": bool(re.search(r"(?<!\d)(720|480)\s*p?(?!\d)", lower, re.I)),
        "p720": bool(re.search(r"(?<!\d)720\s*p?(?!\d)", lower)),
        "simplified": bool(re.search(r"(chs|gb|简体|简中|简繁|简日|简英)", text, re.I)),
        "traditional": bool(re.search(r"(cht|big5|繁体|繁中|简繁|繁日|繁英)", text, re.I)),
        "chinese": bool(re.search(r"(chinese|中文|字幕|chs|cht|gb|big5|简|繁)", text, re.I)),
        "raw": bool(re.search(r"(raw|生肉|无字幕|nosub)", text, re.I)),
        "batch": bool(re.search(r"(batch|合集)", text, re.I)),
    }


def torrent_hash_from_url(url: str | None) -> str | None:
    if not url:
        return None
    name = Path(urllib.parse.urlparse(url).path).stem.lower()
    return name if re.fullmatch(r"[a-f0-9]{40}", name) else None


def mikan_rss_ids(url: str | None) -> tuple[int | None, int | None]:
    parsed = urllib.parse.urlparse(url or "")
    query = urllib.parse.parse_qs(parsed.query)
    bangumi_value = next(iter(query.get("bangumiId") or query.get("bangumiid") or []), None)
    subgroup_value = next(iter(query.get("subgroupid") or query.get("subgroupId") or []), None)
    try:
        mikan_id = int(bangumi_value) if bangumi_value else None
    except (TypeError, ValueError):
        mikan_id = None
    try:
        subgroup_id = int(subgroup_value) if subgroup_value else None
    except (TypeError, ValueError):
        subgroup_id = None
    return mikan_id, subgroup_id


def ab_filter_values(value: Any) -> list[str]:
    raw = value if isinstance(value, list) else str(value or "").split(",")
    result: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


MIKAN_PRIMARY_HOST = "mikanani.me"
MIKAN_MIRROR_HOSTS: tuple[str, ...] = ("mikanime.tv", "mikan.tangbai.cc")
MIKAN_HOSTS: tuple[str, ...] = (MIKAN_PRIMARY_HOST, *MIKAN_MIRROR_HOSTS)


def is_mikan_host(host: str | None) -> bool:
    return (host or "").strip().lower() in MIKAN_HOSTS


def mikan_url_candidates(url: str | None) -> list[str]:
    value = (url or "").strip()
    if not value:
        return []
    candidates = [value]
    parsed = urllib.parse.urlparse(value)
    host = (parsed.netloc or "").lower()
    if parsed.scheme.lower() == "https" and host in MIKAN_HOSTS:
        for mirror_host in MIKAN_HOSTS:
            if mirror_host == host:
                continue
            mirrored = parsed._replace(netloc=mirror_host).geturl()
            if mirrored not in candidates:
                candidates.append(mirrored)
    return candidates


def torrent_url_candidates(url: str | None) -> list[str]:
    return mikan_url_candidates(url)


def sanitize_requirements(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace("\x00", "")
    if len(text) > 1200:
        text = text[:1200]
    return text
