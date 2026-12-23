"""Deterministic feed analysis for subscription creation.

Local RSS analysis built on
:mod:`subscriptions.title_parser`. The output keeps the AB payload shape so
``prepare_ab_bangumi_data``, the API response and stored rows stay unchanged.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from ..rules.sources import title_language_variant
from .title_parser import ParsedRelease, parse_release_title

MIN_TRUSTED_SAMPLES = 3
TRUSTED_CONFIDENCE = 0.6
MAX_SAMPLES = 12

_DPI_PATTERNS = (
    (re.compile(r"(?<!\d)2160\s*p?", re.IGNORECASE), "2160P"),
    (re.compile(r"(?<!\d)1080\s*p?", re.IGNORECASE), "1080P"),
    (re.compile(r"(?<!\d)720\s*p?", re.IGNORECASE), "720P"),
    (re.compile(r"(?<!\d)480\s*p?", re.IGNORECASE), "480P"),
    (re.compile(r"\b(?:4k|uhd)\b", re.IGNORECASE), "4K"),
)
_SOURCE_PATTERNS = (
    (re.compile(r"web[-_. ]?dl", re.IGNORECASE), "WEB-DL"),
    (re.compile(r"web[-_. ]?rip", re.IGNORECASE), "WebRip"),
    (re.compile(r"bdrip|blu[-_. ]?ray", re.IGNORECASE), "BDRip"),
    (re.compile(r"remux", re.IGNORECASE), "REMUX"),
    (re.compile(r"tvrip|hdtv", re.IGNORECASE), "TVRip"),
    (re.compile(r"dvdrip", re.IGNORECASE), "DVDRip"),
)
_SUBTITLE_LABELS = {"chs": "CHS", "cht": "CHT", "chi": "CHI"}


def _majority(values: list[str]) -> tuple[str, int]:
    if not values:
        return ("", 0)
    counts = Counter(values)
    return counts.most_common(1)[0]


def _first_match(text: str, patterns: tuple[tuple[re.Pattern[str], str], ...]) -> str | None:
    for pattern, label in patterns:
        if pattern.search(text):
            return label
    return None


def _sample_tags(parsed: ParsedRelease, name: str) -> list[str]:
    return [*parsed.tags, name]


def _sample_dpi(parsed: ParsedRelease, name: str) -> str | None:
    for value in _sample_tags(parsed, name):
        match = _first_match(value, _DPI_PATTERNS)
        if match:
            return match
    return None


def _sample_source(parsed: ParsedRelease, name: str) -> str | None:
    for value in _sample_tags(parsed, name):
        match = _first_match(value, _SOURCE_PATTERNS)
        if match:
            return match
    return None


def _sample_subtitle(parsed: ParsedRelease, name: str) -> str | None:
    for value in (name, *parsed.tags):
        variant = title_language_variant(value)
        if variant:
            return _SUBTITLE_LABELS.get(variant)
    if re.search(r"简繁|简日|繁日", name):
        return "CHI"
    return None


def analyse_feed(
    rss: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    group_name: str = "",
    fallback_title: str = "",
) -> dict[str, Any]:
    """Return ``{"data", "confidence", "reason", "warnings"}`` for one feed."""
    samples = [item for item in items[:MAX_SAMPLES] if isinstance(item, dict)]
    names = [str(item.get("name") or "") for item in samples]
    parsed = [parse_release_title(name) for name in names]
    valid = [value for value in parsed if value.series_title]
    title, title_count = _majority([value.series_title for value in valid])
    if not title:
        title = str(fallback_title or rss.get("name") or "Unknown").strip() or "Unknown"
    season_counts = Counter(value.season for value in valid if value.season is not None)
    season, season_count = (season_counts.most_common(1)[0] if season_counts else (1, 0))
    season_raw, _ = _majority([
        value.season_raw for value in valid if value.season == season and value.season_raw
    ])
    pairs = list(zip(parsed, names, strict=True))
    dpi, _ = _majority([value for value in (_sample_dpi(p, n) for p, n in pairs) if value])
    source, _ = _majority([value for value in (_sample_source(p, n) for p, n in pairs) if value])
    subtitle, _ = _majority([value for value in (_sample_subtitle(p, n) for p, n in pairs) if value])
    warnings: list[str] = []
    if len(samples) < MIN_TRUSTED_SAMPLES:
        warnings.append("样本不足")
    if not valid:
        warnings.append("没有可解析的作品标题")
    elif title_count / len(valid) < 0.6:
        warnings.append("标题投票分歧")
    title_share = title_count / len(valid) if valid else 0.0
    season_share = season_count / len(valid) if valid and season_counts else 0.0
    sample_factor = min(1.0, len(valid) / 5)
    confidence = 0.35 + 0.40 * title_share + 0.15 * sample_factor + 0.10 * season_share
    if len(samples) < MIN_TRUSTED_SAMPLES or title_share < 0.6:
        confidence = min(confidence, 0.55)
    if not valid:
        confidence = 0.0
    confidence = round(min(0.95, max(0.0, confidence)), 2)
    data = {
        "official_title": title,
        "title_raw": title,
        "season": int(season or 1),
        "season_raw": season_raw,
        "group_name": str(group_name or ""),
        "dpi": dpi or None,
        "source": source or None,
        "subtitle": subtitle or None,
        "episode_offset": 0,
        "season_offset": 0,
        "rule_name": None,
    }
    reason = f"deterministic feed analysis: {title_count}/{len(valid)} title votes, {len(samples)} samples"
    if not valid:
        reason = f"deterministic feed analysis: no title votes, {len(samples)} samples"
    return {
        "data": data,
        "confidence": confidence,
        "reason": reason,
        "warnings": warnings,
    }
