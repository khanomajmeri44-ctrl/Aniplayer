"""Deterministic release-title parsing for the project-owned RSS engine.

The episode/season rules stay in :mod:`rules.episodes` and
:mod:`rules.installments`; this module only adds release framing (leading
subgroup bracket, metadata tags, version suffix) around those existing assets.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..rules.episodes import (
    TITLED_EPISODE_FIELD,
    extract_rss_episode_label,
    extract_rss_episode_number,
    extract_rss_episode_span,
    extract_special_episode_number,
    is_collection_title,
)
from ..rules.installments import season_identity_from_title

_GROUP = re.compile(r"^\s*[\[【]([^\]】]{1,80})[\]】]")
_BRACKET = re.compile(r"[\[【]([^\]】]*)[\]】]")
_MONTH_COUR = re.compile(r"★\s*\d{1,2}\s*月新番|^\s*\d{1,2}\s*月新番")
_SEASON_IN_EPISODE = re.compile(r"\bS(\d{1,2})E\d", re.IGNORECASE)
_VERSION = re.compile(r"(?:\d|SP\s*\d+)\s*v(\d{1,2})(?=\s|[\[\]【】()]|$)", re.IGNORECASE)
_NC_TOKEN = re.compile(
    r"(?:^|[\s\-_\[\]【】()])(NC(?:OP|ED)?|NON[- ]?CREDIT(?:\s+(?:OP|ED))?)\s*\d*(?=[\s\-_\[\]【】()]|$)",
    re.IGNORECASE,
)
_EXTRA_WORD = re.compile(r"(?<![A-Za-z])(?:OVA|OAD|特别篇|特別篇|番外篇|特典)(?![A-Za-z])", re.IGNORECASE)
_WHOLE_COUR = re.compile(r"全\s*\d{1,4}\s*[话話集]")
_RELEASE_SPAN = re.compile(
    r"(?<![\dA-Za-z.-])(\d{1,3})\s*[-~～至到]\s*(\d{1,3})"
    r"(?=\s|$|[\[\]【】()_]|(?:TV|END|FIN(?:AL)?|话|話|集)\b)",
    re.IGNORECASE,
)
# Absolute-episode annotations such as "[19 - 总第85]" keep the season-local
# number on the left; the total is display-only for the engine.
_ABSOLUTE_ANNOTATION = re.compile(r"(?<![\dA-Za-z.])(\d{1,3})\s*[-~～]\s*总第\s*\d{1,4}")
_BUNDLED_EXTRA = re.compile(
    r"(?<![\dA-Za-z.])(\d{1,3}(?:\.\d{1,2})?)\s*\+\s*NC(?:OP|ED)*\s*\d*", re.IGNORECASE
)
_DASH_EPISODE = re.compile(
    r"(?<![\dA-Za-z.])[-~～]\s*(\d{1,3}(?:\.\d{1,2})?)(?:\s*v\d{1,2})?(?=\s|[\[\]【】()]|$)"
)
_BARE_DECIMAL_EPISODE = re.compile(r"(?<![\dA-Za-z.])(\d{1,3}\.\d{1,2})(?:v\d+)?(?=\s*[\[【(])")
_AUDIO_CHANNEL = re.compile(r"(?:aac|ac3|eac3|dts|ddp|opus|flac|mp3)[\s._-]*$", re.IGNORECASE)
_PACK_MARKER = re.compile(r"\bBOX\s*\d|\bVOL\.?\s*\d|\b(?:BDRip|BDRemux|Blu-?Ray)\b", re.IGNORECASE)

_METADATA_TAG = re.compile(
    r"^(?:"
    r"\d{1,2}\s*月新番|新番|"
    r"(?:8|10|12)\s*bit|hevc|avc|x26[45]|h\.?26[45]|"
    r"(?:web[-_. ]?dl|webrip|bdrip|bluray|bd|tvrip|dvdrip|remux|hdtv)|"
    r"(?:aac|flac|opus|mp3|eac3|ac3|dts)(?:[ ._]?\d(?:\.\d)?)?|"
    r"(?:1080|720|480|2160)\s*[pi]?|4k|uhd|"
    r"(?:chs|cht|gb|big5|jpsc|jptc|jp|jpn|chi|sc|tc)(?:[ ._+&/].*)?|"
    r"(?:baha|b-global|bilibili|cr|crunchyroll|amzn|amazon|netflix|nf|hulu|disney|dsnp)|"
    r"(?:matroska|mkv|mp4)|"
    r"(?:end|fin|final|完结|完)|"
    r"v\d+|"
    r"(?:sp|special|ova|oad|nc(?:op|ed)?)\s*\d*|"
    r"\d{1,3}\s*\+\s*nc(?:op|ed)*\s*\d*|"
    r"\d{1,3}\s*[-~～至到]\s*总第\s*\d{1,4}|"
    r"\d{1,3}(?:\.\d{1,2})?(?:v\d+)?|"
    r"\d{1,3}\s*[-~～至到]\s*\d{1,3}(?:v\d+)?(?:\s*[_-]?\s*(?:END|FIN(?:AL)?|完(?:结)?))?"
    r")$",
    re.IGNORECASE,
)
_METADATA_WORDS = re.compile(
    r"简体|繁體|繁体|简中|繁中|简日|繁日|简繁|简英|繁英|内嵌|外挂|字幕|双语|多语|"
    r"web[-_. ]?rip|web[-_. ]?dl|bdrip|bluray|hevc|avc|\b(?:x26[45]|h\.?26[45])\b|10bit|8bit|12bit|"
    r"1080|720|2160|4k|uhd|chs|cht|jpsc|jptc|big5",
    re.IGNORECASE,
)
_EPISODE_TAIL = re.compile(
    r"第\s*\d{1,3}(?:\.\d{1,2})?\s*[话話集]"
    r"|第\s*\d{1,3}\s*[-~～至到]\s*\d{1,3}\s*[话話集]"
    r"|全\s*\d{1,4}\s*[话話集]"
    r"|\bS\d{1,2}E\d{1,3}(?:\.\d{1,2})?(?:v\d+)?\b"
    r"|\b(?:EPISODE|EP)\.?\s*\d{1,3}(?:\.\d{1,2})?(?:v\d+)?\b"
    r"|(?<![\dA-Za-z])(?:SP|SPECIAL|OVA|OAD|NC(?:OP|ED)?|NON[- ]?CREDIT(?:\s+(?:OP|ED))?|特别篇|特別篇|番外篇|特典)\s*\d*(?=\s|[\[\]【】()]|$)"
    r"|(?:^|[\s\-_])-\s*\d{1,3}(?:\.\d{1,2})?(?:v\d+)?(?=\s|$|[-~～至到])"
    r"|(?<![\dA-Za-z.])\d{1,3}(?:\.\d{1,2})?(?:v\d+)?(?=\s*(?:END|FIN(?:AL)?|完(?:结)?|GB|BIG5|CHS|CHT|JPSC|JPTC|$))"
    r"|(?<![\dA-Za-z.])\d{1,3}\.\d{1,2}(?:v\d+)?(?=\s*[\[【(]|\s*$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedRelease:
    group: str
    series_title: str
    season: int | None
    season_raw: str
    episode: int | float | None
    episode_kind: str
    episode_label: str | None
    episode_span: tuple[int, int] | None
    version: int
    is_collection: bool
    is_extra: bool
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fingerprint_parts(self) -> tuple[str, str, str]:
        return (self.group, self.series_title, str(self.episode))


def _release_span(text: str) -> tuple[int, int] | None:
    for match in _RELEASE_SPAN.finditer(text):
        prefix = text[: match.start()].rstrip().lower()
        if prefix.endswith("season"):
            continue
        start, end = int(match.group(1)), int(match.group(2))
        if 0 < start < end <= 999 and end - start <= 200:
            return (start, end)
    return None


def _number(raw: str) -> int | float:
    value = float(raw)
    return int(value) if value.is_integer() else value


def _fallback_episode(text: str) -> int | float | None:
    """Episode forms the shared rules miss but live feeds actually publish."""
    for pattern in (_ABSOLUTE_ANNOTATION, _BUNDLED_EXTRA, _DASH_EPISODE):
        match = pattern.search(text)
        if match:
            return _number(match.group(1))
    for match in _BARE_DECIMAL_EPISODE.finditer(text):
        if not _AUDIO_CHANNEL.search(text[max(0, match.start() - 8) : match.start()]):
            return _number(match.group(1))
    return None


def _is_episode_token(text: str) -> bool:
    value = re.sub(r"\s+", "", str(text or ""))
    return bool(re.fullmatch(
        r"(?:S\d{1,2}E\d{1,4}|EP?\d{1,4}|第?\d{1,3}(?:\.\d{1,2})?(?:v\d+)?[话話集]?|"
        r"\d{1,3}(?:\.\d{1,2})?(?:v\d+)?|\d{1,3}(?:\.\d{1,2})?\+NC(?:OP|ED)*\d*|"
        r"\d{1,3}[-~～至到]总第\d{1,4}|SP\d{0,3}|OVA\d{0,3}|OAD\d{0,3}|NC(?:OP|ED)\d{0,3})",
        value,
        re.IGNORECASE,
    ))


def _is_metadata_tag(text: str) -> bool:
    value = re.sub(r"\s+", " ", str(text or "").strip())
    if not value:
        return True
    if "字幕组" in value or "字幕社" in value:
        return False
    return bool(_METADATA_TAG.match(value) or _METADATA_WORDS.search(value))


def _unwrap_bracket(match: re.Match[str]) -> str:
    content = re.sub(r"\s+", " ", match.group(1).strip())
    if not content or _is_metadata_tag(content):
        return " "
    return f" {content} "


def _episode_marker(text: str) -> re.Match[str] | None:
    return _EPISODE_TAIL.search(text)


def _series_title(text: str) -> str:
    text = re.sub(TITLED_EPISODE_FIELD, r"[\1]", text, flags=re.I)
    value = _BRACKET.sub(_unwrap_bracket, text)
    value = _MONTH_COUR.sub(" ", value)
    marker = _episode_marker(value)
    if marker:
        value = value[: marker.start()]
    value = re.sub(r"\s+", " ", value).strip(" \t\r\n-_:：·・~～－—「」『』")
    return value.strip()


def parse_release_title(name: str) -> ParsedRelease:
    """Parse one feed item title without network/model calls."""
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    original = str(name or "").strip()
    group = ""
    rest = text
    leading = _GROUP.match(text)
    if leading:
        candidate = re.sub(r"\s+", " ", leading.group(1).strip())
        if not _is_metadata_tag(candidate):
            group = candidate[:120]
            rest = text[leading.end() :]
    tags = tuple(
        re.sub(r"\s+", " ", match.group(1).strip())
        for match in _BRACKET.finditer(text)
        if _is_metadata_tag(match.group(1)) and not _is_episode_token(match.group(1))
    )
    span = extract_rss_episode_span(text)
    if span is None:
        span = _release_span(text)
    collection = bool(span) or is_collection_title(text) or bool(_WHOLE_COUR.search(text))
    special = extract_special_episode_number(text)
    episode = extract_rss_episode_number(text)
    bundled_extra = _BUNDLED_EXTRA.search(text)
    if episode is None:
        episode = _fallback_episode(text)
    if episode is None and special is None and _PACK_MARKER.search(text):
        collection = True
    episode_kind = "tv"
    is_extra = False
    if special is not None:
        episode, episode_kind = special, "sp"
    elif collection:
        episode, episode_kind = None, "collection"
    elif (_NC_TOKEN.search(text) or _EXTRA_WORD.search(text)) and (
        bundled_extra is None or episode is None
    ):
        # "37+NCOPED2" is an episode bundled with clean OP/ED, not a bonus clip.
        episode, episode_kind, is_extra = None, "extra", True
    season_match = _SEASON_IN_EPISODE.search(text)
    season = int(season_match.group(1)) if season_match else None
    season_raw = season_match.group(0) if season_match else ""
    if season == 0:
        season, season_raw = None, ""
    series = _series_title(rest)
    season_info = season_identity_from_title(series)
    if season_info:
        series = str(season_info["series_title"])
        if season is None:
            season = int(season_info["season"])
        season_raw = str(season_info["season_raw"])
    if season is None:
        # Roman-numeral suffixes survive in the raw title but NFKC maps them to
        # Latin letters; read the season before normalization when needed.
        raw_season = season_identity_from_title(original)
        if raw_season:
            season = int(raw_season["season"])
            season_raw = str(raw_season["season_raw"])
    version_match = _VERSION.search(text)
    version = int(version_match.group(1)) if version_match else 1
    label = extract_rss_episode_label(text)
    if special is not None:
        label = f"SP{special:g}"
    elif episode is None:
        label = None
    elif label is None:
        label = f"{episode:g}"
    return ParsedRelease(
        group=group,
        series_title=series,
        season=season,
        season_raw=season_raw,
        episode=episode,
        episode_kind=episode_kind,
        episode_label=label,
        episode_span=span,
        version=version,
        is_collection=collection,
        is_extra=is_extra,
        tags=tags,
    )
