from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, cast

from ..mikan.parsing import normalize_title

_BANGUMI_INSTALLMENT_IDENTITIES = {
    74628: (74628, "伪恋", 1),
    114758: (74628, "伪恋", 2),
}


def provider_installment_identity(item: dict[str, Any]) -> dict[str, Any]:
    if item.get("installment_kind") not in (None, "", "tv"):
        return {}
    bangumi = item.get("bangumi_tv") or {}
    subject = bangumi.get("subject") or {}
    known = _BANGUMI_INSTALLMENT_IDENTITIES.get(int(subject.get("id") or bangumi.get("subject_id") or 0))
    if not known:
        return {}
    root_subject, series_title, season = known
    return {
        "series_key": f"series-bgm-{root_subject}",
        "series_title": series_title,
        "season": season,
        "installment_kind": "tv",
        "installment_label": f"第 {season} 季",
    }


_SEASON_TITLE_PATTERNS = (
    re.compile(r"第\s*([0-9零〇一二三四五六七八九十百两]{1,4})\s*[季期]", re.IGNORECASE),
    re.compile(r"\b([1-9]\d?)(?:st|nd|rd|th)\s+season\b", re.IGNORECASE),
    re.compile(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+season\b", re.IGNORECASE),
    re.compile(r"\bseason\s*0*([1-9]\d?)\b", re.IGNORECASE),
    re.compile(r"(?:^|(?<=[\s._:/-]))s0*([1-9]\d?)\b", re.IGNORECASE),
    re.compile(r"(?<!\d)([1-9]\d?)\s*期(?!\d)", re.IGNORECASE),
    # 续作罗马数字序号(全角 Ⅱ/Ⅲ 与拉丁尾部 II/III)是季号的正式写法:
    # 「无职转生Ⅱ」「Nisekoi II」。单独的 V/X 不认, 避开缩写词误判。
    re.compile(r"(?<![A-Za-z0-9])([ⅡⅢⅣⅥⅦⅧⅨⅪⅫ])(?![A-Za-z0-9])"),
    re.compile(r"\s(II|III|IV|VI|VII|VIII|IX|XI|XII)\s*$"),
    # 「f」是 Forte(二期)的官方缩写记号(そらのおとしものf), 独立
    # 出现在标题尾部时按第二季处理。
    re.compile(r"(?<![A-Za-z0-9])([fF])$"),
)

# 分割放送(第2クール/第N部分)不是新一季, 是同一季的后半; 与季号标记
# 必须区分, 否则「无职转生 第2部分」会被当作第二季。
SPLIT_PART_PATTERN = re.compile(
    r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*(?:部分|クール|節)"
    r"|\bpart\s*0*\d\b|\b2nd\s+cour\b",
    re.IGNORECASE,
)


_ENGLISH_ORDINAL_SEASONS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
}


_EAST_ASIAN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

# 罗马数字季号(全角 Ⅱ→"ⅱ" 小写、拉丁 "ii")的续作数值。
_ROMAN_NUMERAL_VALUES = {
    "ⅰ": 1, "ⅱ": 2, "ⅲ": 3, "ⅳ": 4, "ⅴ": 5, "ⅵ": 6, "ⅶ": 7, "ⅷ": 8, "ⅸ": 9, "ⅹ": 10, "ⅺ": 11, "ⅻ": 12,
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "xi": 11, "xii": 12,
}


_INSTALLMENT_TITLE_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("movie", "剧场版", re.compile(r"(?:剧场版|劇場版|the\s+movie|movie)", re.IGNORECASE)),
    ("ova", "OVA", re.compile(r"(?:^|[\s._:/-])(ova|oad)(?:$|[\s._:/-])|特别篇|特別篇", re.IGNORECASE)),
    ("reedit", "新编集", re.compile(r"新\s*编集|新\s*編集|re-?edit(?:ed)?", re.IGNORECASE)),
    ("recap", "总集篇", re.compile(r"总\s*集篇|總\s*集篇|総\s*集編|recap", re.IGNORECASE)),
)


_ARC_SUFFIX_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    (
        re.compile(r"[\s._/：:·〜～~－—-]*[「『【\[]?([\u3040-\u30ff\u4e00-\u9fff]{1,6}[篇編])[」』】\]]*$"),
        lambda match: match.group(1),
    ),
    (
        re.compile(r"[\s._/：:·〜～~－—-]*(?:Part|PART)\s*([0-9]{1,2}|[ⅠⅡⅢⅣⅤⅥ])$"),
        lambda match: f"Part {match.group(1)}",
    ),
    (
        re.compile(r"[\s._/：:·〜～~－—-]*第\s*([0-9零〇一二三四五六七八九十百两]{1,3})\s*([部章])$"),
        lambda match: f"第{match.group(1)}{match.group(2)}",
    ),
)


def parse_season_number(value: Any) -> int | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in _ENGLISH_ORDINAL_SEASONS:
        return _ENGLISH_ORDINAL_SEASONS[text]
    if text.isdigit():
        number = int(text)
        return number if 1 <= number <= 99 else None
    if text in _ROMAN_NUMERAL_VALUES:
        return _ROMAN_NUMERAL_VALUES[text]
    if text in {"f", "forte"}:
        return 2
    if "百" in text:
        return None
    if "十" in text:
        tens_text, ones_text = text.split("十", 1)
        tens = _EAST_ASIAN_DIGITS.get(tens_text, 1) if tens_text else 1
        ones = _EAST_ASIAN_DIGITS.get(ones_text, 0) if ones_text else 0
        number = tens * 10 + ones
    elif len(text) == 1:
        number = _EAST_ASIAN_DIGITS.get(text, 0)
    else:
        number = 0
        for character in text:
            if character not in _EAST_ASIAN_DIGITS:
                return None
            number = number * 10 + _EAST_ASIAN_DIGITS[character]
    return number if 1 <= number <= 99 else None


def season_identity_from_title(value: Any) -> dict[str, Any] | None:
    title = str(value or "").strip()
    if not title:
        return None
    for pattern in _SEASON_TITLE_PATTERNS:
        match = pattern.search(title)
        if not match:
            continue
        season = parse_season_number(match.group(1))
        if season is None:
            continue
        series_title = f"{title[: match.start()]} {title[match.end() :]}"
        series_title = re.sub(r"\s+", " ", series_title).strip(" \t\r\n-_:：·")
        return {
            "season": season,
            "season_raw": match.group(0).strip(),
            "series_title": series_title or title,
        }
    return None


def strip_installment_arc(base_title: str) -> tuple[str, str]:
    """Split a trailing split-cour arc token off a season-stripped series title.

    Returns ``(title_without_arc, arc_label)``; ``arc_label`` is empty when no
    arc suffix was present. Refuses to strip when nothing would remain, so a
    bare arc word keeps its own identity instead of dissolving.
    """
    text = re.sub(r"\s+", " ", str(base_title or "")).strip()
    for pattern, formatter in _ARC_SUFFIX_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        remaining = text[: match.start()].rstrip(" \t\r\n-_:：·~～－—-・之与和")  # noqa: B005 - historical character-set contract
        if not remaining:
            continue
        return remaining.strip(), str(formatter(match))
    return text, ""


def installment_identity(title: Any, season: Any = 1, save_path: Any = "") -> dict[str, Any]:
    """Return a conservative series/installment identity for UI grouping.

    The key deliberately favours a shared media parent directory when the
    configured path ends in ``Season N``. This avoids title translation
    differences splitting seasons while still preventing unrelated same-name
    shows in different libraries from being merged.
    """
    raw_title = re.sub(r"\s+", " ", str(title or "").strip())
    season_info = season_identity_from_title(raw_title)
    try:
        season_number = max(1, min(99, int(cast(Any, season_info.get("season") if season_info else season or 1))))
    except (TypeError, ValueError):
        season_number = 1
    kind = "tv"
    label = f"第 {season_number} 季"
    base_title = str((season_info or {}).get("series_title") or raw_title).strip()
    for candidate_kind, candidate_label, pattern in _INSTALLMENT_TITLE_PATTERNS:
        if pattern.search(raw_title):
            kind = candidate_kind
            label = candidate_label
            base_title = pattern.sub(" ", base_title)
            break
    # Arc suffixes ride along behind the season marker (「第四季 夺还篇」); split
    # them off so every arc of a season shares one series_key, and keep the arc
    # in the label so the entries stay tellable apart on the card. Titles whose
    # season came from elsewhere (no marker in the title) keep their whole name:
    # 「某作品 第二章」 may name an entire season, not an arc of one.
    base_title, arc = strip_installment_arc(base_title) if season_info is not None else (base_title, "")
    base_title = base_title.strip(" \t\r\n-_:：·") or raw_title
    if kind == "tv" and arc:
        label = f"{label} {arc}"
    path_key = ""
    path_text = str(save_path or "").strip()
    if path_text:
        path = Path(path_text)
        if re.fullmatch(r"Season\s+\d{1,2}", path.name, re.IGNORECASE):
            path_key = normalize_title(path.parent.name)
    identity_source = path_key or normalize_title(base_title)
    digest = hashlib.sha256(identity_source.encode("utf-8", "ignore")).hexdigest()[:20]
    return {
        "series_key": f"series-{digest}",
        "series_title": base_title,
        "installment_kind": kind,
        "installment_label": label,
        "installment_arc": arc,
        "season": season_number,
    }


_AIRDATE_PARTS_PATTERN = re.compile(r"^\s*((?:19|20)\d{2})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?")


def normalize_installment_airdate(value: Any) -> str:
    """Normalize a broadcast airdate/year into a sortable YYYY-MM-DD key, or ''."""
    text = str(value or "").strip()
    if not text:
        return ""
    match = _AIRDATE_PARTS_PATTERN.match(text)
    if not match:
        return ""
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else 99
    day = int(match.group(3)) if match.group(3) else 99
    if month != 99 and not (1 <= month <= 12):
        month, day = 99, 99
    elif day != 99 and not (1 <= day <= 31):
        day = 99
    return f"{year:04d}-{month:02d}-{day:02d}"


def installment_airdate_sort_value(row: dict[str, Any]) -> tuple[int, str]:
    """Return ``(missing_flag, sortable_date)`` for chronological installment sorting."""
    candidates: list[Any] = [row.get("air_date")]
    bangumi = row.get("bangumi_tv")
    if isinstance(bangumi, dict):
        subject = bangumi.get("subject")
        if isinstance(subject, dict):
            candidates.append(subject.get("date"))
            candidates.append(subject.get("air_date"))
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        candidates.append(metadata.get("air_date"))
    for candidate in candidates:
        normalized = normalize_installment_airdate(candidate)
        if normalized:
            return 0, normalized
    earliest = ""
    for ep in row.get("episode_statuses") or []:
        if not isinstance(ep, dict):
            continue
        normalized = normalize_installment_airdate(ep.get("official_airdate") or ep.get("airdate"))
        if normalized and (not earliest or normalized < earliest):
            earliest = normalized
    if earliest:
        return 0, earliest
    year_normalized = normalize_installment_airdate(row.get("year"))
    if year_normalized:
        return 0, year_normalized
    return 1, ""


def annotate_series_installments(items: list[dict[str, Any]]) -> None:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        identity = installment_identity(
            item.get("title") or item.get("raw_title"),
            item.get("season") or 1,
            item.get("host_save_path") or item.get("save_path") or "",
        )
        identity.update(provider_installment_identity(item))
        item.update(identity)
        groups.setdefault(str(identity["series_key"]), []).append(item)
    kind_order = {"tv": 0, "movie": 1, "ova": 2, "reedit": 3, "recap": 4}
    for group in groups.values():
        group.sort(
            key=lambda row: (
                *installment_airdate_sort_value(row),
                kind_order.get(str(row.get("installment_kind")), 9),
                int(row.get("season") or 1),
                int(row.get("id") or 0),
            )
        )
        installment_rows: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in group:
            kind = str(row.get("installment_kind") or "tv")
            # Same-season split cour arcs (丧失篇/夺还篇…) share a season number
            # but must stay separate card entries, so the arc joins the key.
            installment_key: tuple[Any, ...] = (
                (kind, int(row.get("season") or 1), str(row.get("installment_arc") or ""))
                if kind == "tv"
                else (kind, normalize_title(row.get("title") or row.get("raw_title") or ""))
            )
            current = installment_rows.get(installment_key)
            row_quality = (
                int((row.get("summary") or {}).get("landed_count") or 0),
                -int((row.get("summary") or {}).get("missing_count_estimate") or 0),
                -int(row.get("id") or 0),
            )
            current_quality = (
                (
                    int((current.get("summary") or {}).get("landed_count") or 0),
                    -int((current.get("summary") or {}).get("missing_count_estimate") or 0),
                    -int(current.get("id") or 0),
                )
                if current
                else (-1, -9999, -9999)
            )
            if current is None or row_quality > current_quality:
                installment_rows[installment_key] = row
        selected_rows = sorted(
            installment_rows.values(),
            key=lambda row: (
                *installment_airdate_sort_value(row),
                kind_order.get(str(row.get("installment_kind")), 9),
                int(row.get("season") or 1),
                int(row.get("id") or 0),
            ),
        )
        entries = [
            {
                "id": int(row.get("id") or 0),
                "title": str(row.get("title") or ""),
                "season": int(row.get("season") or 1),
                "kind": str(row.get("installment_kind") or "tv"),
                "label": str(row.get("installment_label") or f"第 {int(row.get('season') or 1)} 季"),
                # B2 目录码: 弧段名(夺还篇等)是标题上游数据不翻译; 前端按
                # kind/season/arc 组合渲染各语言 label, label 保留中文兼容。
                "arc": str(row.get("installment_arc") or ""),
                "landed_count": int((row.get("summary") or {}).get("landed_count") or 0),
                "expected_count": int((row.get("summary") or {}).get("expected_count") or 0),
            }
            for row in selected_rows
        ]
        for row in group:
            row["series_entries"] = entries
            row["series_entry_count"] = len(entries)
