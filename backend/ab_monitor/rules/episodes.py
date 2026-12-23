from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

from .media_formats import VIDEO_EXTENSIONS

_CHINESE_NUMERAL_DIGITS = {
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


def chinese_numeral_value(text: str) -> int | None:
    """Parse 一/二/…/十/十二-style numerals; None when the text is not one."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if "十" in raw:
        tens_text, ones_text = raw.split("十", 1)
        tens = _CHINESE_NUMERAL_DIGITS.get(tens_text, 1) if tens_text else 1
        ones = _CHINESE_NUMERAL_DIGITS.get(ones_text, 0) if ones_text else 0
        if (tens_text and tens_text not in _CHINESE_NUMERAL_DIGITS) or (
            ones_text and ones_text not in _CHINESE_NUMERAL_DIGITS
        ):
            return None
        return tens * 10 + ones
    if len(raw) == 1:
        return _CHINESE_NUMERAL_DIGITS.get(raw)
    number = 0
    for character in raw:
        if character not in _CHINESE_NUMERAL_DIGITS:
            return None
        number = number * 10 + _CHINESE_NUMERAL_DIGITS[character]
    return number


_TOTAL = re.compile(r"[【\[]\s*(?:总|總)第\s*(\d{1,3})\s*[话話集]?\s*[】\]]")
_LOCAL = re.compile(r"[【\[]\s*\d{1,2}(?:st|nd|rd|th)\s*[-–]\s*(\d{1,3})\s*[】\]]", re.I)


def annotated_pair(text: str) -> tuple[int, int] | None:
    local, total = _LOCAL.search(text), _TOTAL.search(text)
    if local and total and 0 < int(local[1]) < int(total[1]):
        return int(local[1]), int(total[1])
    return None


def episode_alias_pairs(text: str) -> list[tuple[int, int]]:
    value = str(text or "")
    annotated = annotated_pair(value)
    pairs: list[tuple[int, int]] = [annotated] if annotated else []
    for match in re.finditer(r"(?<![\d.])(\d{1,3})\s*[\(\uFF08]\s*(\d{1,3})\s*[\)\uFF09]", value):
        try:
            local_ep, global_ep = sorted((int(match.group(1)), int(match.group(2))))
        except ValueError:
            continue
        # Cumulative episode aliases are substantially larger than their
        # season-local number. This excludes ordinary duplicate labels.
        if local_ep <= 0 or global_ep <= local_ep + 3 or global_ep > 500:
            continue
        pairs.append((local_ep, global_ep))
    return pairs


def episode_number_from_detail(row: dict[str, Any]) -> int | float | None:
    return safe_episode_number(row.get("sort") or row.get("ep"))


def episode_numbering_plan(
    main_episodes: list[dict[str, Any]], texts: Iterable[str],
) -> tuple[dict[float, float], list[dict[str, Any]]]:
    """Keep legacy episode keys while deriving season display and provider keys.

    A provider's cumulative range is authoritative. For a provider using local
    numbers, two distinct explicit pairs must agree before extending an offset
    to the rest of the installment. A single pair only identifies that episode.
    File size and the smallest downloaded episode are never offset evidence.
    """
    official = official_episode_numbers(main_episodes)
    explicit: dict[float, float] = {local: total for local, total in local_episode_aliases_from_texts(texts).items()}
    # Fractional extras may use local numbering even when TV rows are
    # cumulative. They carry no evidence about the season's first episode.
    regular = {number for number in official if number.is_integer()}
    start = min(regular, default=1.0)
    aliases: dict[float, float] = {}
    if start > 1:
        explicit = {local: total for local, total in explicit.items() if total in official and local not in official}
        origin = next((total - local + 1 for local, total in explicit.items()), start)
        if origin > start:
            origin = start
            explicit = {}
        # A split cour may start at total 78 while filenames continue the
        # season at 6. Do not combine the two different local origins.
        if origin != start and len(explicit) < 2:
            aliases = explicit
        elif len(regular) >= 2:
            aliases = {number - origin + 1: number for number in official
                       if number >= origin and number - origin + 1 not in official}
        aliases.update(explicit)
        start = origin if explicit or len(regular) >= 2 else 1
    elif official:
        explicit = {local: total for local, total in explicit.items() if local in official and total not in official}
        if len(explicit) >= 2:
            offset = next(iter(explicit.values())) - next(iter(explicit))
            # Overlapping ranges are ambiguous without per-file season context.
            if not official.intersection({number + offset for number in official}):
                aliases = {number: number + offset for number in official}
        aliases.update(explicit)
    else:
        aliases = explicit
    projected = []
    for row in main_episodes:
        number = episode_number_from_detail(row)
        if number is None:
            continue
        projected.append({**row, "sort": aliases.get(number, number),
                          "official_episode": number, "display_episode": number - start + 1 if number >= start else number})
    return aliases, projected


_DATE_SPAN_PATTERN = re.compile(
    r"(?<!\d)(?:19|20)\d{2}[-./](?:0?[1-9]|1[0-2])[-./](?:0?[1-9]|[12]\d|3[01])(?!\d)"
)
_COMPACT_RANGE_PATTERN = re.compile(
    r"(?<!\d)(\d{1,3})\s*(?:[-~～–—至到]|_)\s*(\d{1,3})(?!\d)"
)
_TECH_SUFFIX_PATTERN = re.compile(
    r"^\s*(?:bit|p|i|fps|hz|khz|ch|kbps|mbps|mb|gb|tb|aac|flac|opus|ac3|dts|ass|srt|sub)(?=$|[^A-Za-z0-9])"
    r"|^\s*k(?=$|[^A-Za-z])"
    r"|^\s*[x×]\s*\d{2,4}\b",
    re.IGNORECASE,
)
# GB is also a Simplified Chinese release tag. Require a distinct tag
# followed by a container and resolution, never a bare or fractional size.
_LANGUAGE_ENCODING_SUFFIX = re.compile(
    r"^\s+GB[\s._-]+(?:" + "|".join(re.escape(ext[1:]) for ext in sorted(VIDEO_EXTENSIONS))
    + r")[\s._-]+\d{3,4}[pi](?![a-z0-9])",
    re.IGNORECASE,
)
_TECH_PREFIX_PATTERN = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:x|h\.?|avc|hevc|ma|hi|yuv\d+p|ddp?|ac|aac|dts|flac|opus|vol\.?|disc\.?|bd|dvd|cd|part|season|v)\s*$"
    r"|\d{2,4}\s*[x×]\s*$",
    re.IGNORECASE,
)
_EXTRA_OR_CREDIT_RELEASE_PATTERN = re.compile(
    r"(?:^|[\[【\s._-])(?:NC(?:OP|ED)+|NON[- ]?CREDIT(?:\s+(?:OP|ED))?|CREDITLESS)\s*0*\d{0,3}(?=[\]】\s._-]|$)"
    r"|(?:^|[\[【\s._-])(?:OP|ED)\s*0*\d{1,3}(?=[\]】\s._-]|$)"
    r"|(?:^|[\[【\s._-])(?:CM|MENU|MENUS|PV|SPOT|PREVIEW|TRAILER|PROMO|LOGO|LOGOS|CREDITS?(?!\s*ver(?:sion)?\b)|KINETO)"
    r"(?:[\s._-]*(?:VOL[\s._-]?\d+|\d{1,4}(?:_\d{1,4})?(?:v\d+)?))?(?=[\]】\s._-]|$)",
    re.IGNORECASE,
)
_RESOLUTION_NUMBERS = frozenset({480, 720, 1080, 2160})
_AUDIO_CHANNEL_STRINGS = frozenset({"2.0", "2.1", "5.1", "7.1"})


def _span_overlaps(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < span_end and end > span_start for span_start, span_end in spans)


def _excluded_number_spans(text: str) -> list[tuple[int, int]]:
    spans = [match.span() for match in _DATE_SPAN_PATTERN.finditer(text)]
    for match in _COMPACT_RANGE_PATTERN.finditer(text):
        # Reject compact episode ranges like 01-10, 01_12, 01~06 while allowing
        # title-season-dash-episode forms like "Show 2 - 07" (spaces on both
        # sides of a plain hyphen).
        between = text[match.end(1):match.start(2)]
        if "-" in between and between.startswith(" ") and between.endswith(" "):
            continue
        first, second = int(match.group(1)), int(match.group(2))
        # Guard against codec/tech numbers like "264_10" or resolution ranges.
        after = text[match.end(2):match.end(2) + 64]
        if _TECH_SUFFIX_PATTERN.match(after) and not _LANGUAGE_ENCODING_SUFFIX.match(after):
            continue
        if 0 < first <= second <= 999 and second - first <= 200:
            spans.append(match.span())
    return spans


def is_technical_episode_candidate(
    text: str,
    start: int,
    end: int,
    value: float,
    *,
    explicit_marker: bool = False,
) -> bool:
    """True when a matched number is actually a technical/date/range token, not an episode."""
    if value <= 0 or value > 999:
        return True
    if start > 0 and text[start - 1].isdigit():
        return True
    if end < len(text) and text[end].isdigit():
        return True
    raw = text[start:end].strip()
    if not explicit_marker and value in _RESOLUTION_NUMBERS:
        return True
    # Only reject explicit decimal audio-channel notations ("2.0", "5.1", "7.1"),
    # never integer episode "2" or "02" (in Python, 2 == 2.0!).
    if not explicit_marker and raw in _AUDIO_CHANNEL_STRINGS:
        return True
    before = text[max(0, start - 16):start]
    after = text[end:min(len(text), end + 16)]
    if _TECH_SUFFIX_PATTERN.match(after) and not (raw.isdigit() and _LANGUAGE_ENCODING_SUFFIX.match(text[end:end + 64])):
        return True
    if not explicit_marker and _TECH_PREFIX_PATTERN.search(before):
        return True
    # Explicit S/E markers (S01E07) can coexist with a range tag elsewhere in
    # the filename ([01-10全集] ... S01E01); only check overlap at this span.
    return _span_overlaps(start, end, _excluded_number_spans(text))


def normalize_episode_text(text: str) -> str:
    """Normalize release notation only, leaving the actual on-disk name untouched."""
    value = unicodedata.normalize("NFKC", text)
    return re.sub(r"(?<=\d)[ \t]+(?=[vV]\d+(?![a-zA-Z0-9]))", "", value)


# A release may use a single "[03 - episode title]" field. Numeric ranges
# and format labels in the same position must never become episodes.
TITLED_EPISODE_FIELD = (
    r"[\[【]\s*(\d{2,3})(?:v\d+)?\s+[-–—]\s+"
    r"(?!(?:BD(?:Rip)?|WEB(?:Rip)?|Bit|HEVC|AVC|AAC|FLAC|CHS|CHT|GB|BIG5|END|FIN|PV|CM|SP|OVA)\b)"
    r"[^\W\d_][^\[\]【】]{0,119}[\]】]"
)


_SPECIAL_EPISODE_PATTERNS = (
    (r"\bS00E(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", True),
    # Reversed disc labels [13_OAV] and a standalone type before the number.
    (r"[\[【(]\s*(\d{1,3}(?:\.\d{1,2})?)[ _-]+(?:OVA|OAV|OAD|SP|TVSP)\s*[\]】)]", False),
    (
        r"[\[【(]\s*(?:TVSP|SP|SPECIAL|OVA|OAV|OAD|特别篇|特別篇|番外篇)\s*[\]】)]"
        r"[\s._-]*[\[【(]?\s*(?:第)?(\d{1,3}(?:\.\d{1,2})?)(?:[话話集])?(?:v\d+)?(?=$|[^0-9A-Za-z])",
        False,
    ),
    (
        r"(?:^|[^A-Za-z0-9])(?:TVSP|SP|SPECIAL|OVA|OAV|OAD)[\s._-]*(?:第)?\s*([0-9一二两三四五六七八九十]{1,3}(?:\.\d{1,2})?)(?:话|話|集)?(?:v\d+)?(?=$|[^0-9A-Za-z])",
        False,
    ),
    (
        r"(?:特别篇|特別篇|番外篇|特典)[\s._-]*(?:第)?\s*([0-9一二两三四五六七八九十]{1,3}(?:\.\d{1,2})?)(?:话|話|集)?(?:v\d+)?(?=$|[^0-9A-Za-z])",
        False,
    ),
)


def _main_episode_text(text: str) -> str:
    # Mask the entire special marker including its ordinal, so a TV matcher
    # cannot rediscover “第...话” inside an OVA or the bare number in “SP 02”.
    for pattern, _ in _SPECIAL_EPISODE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return text


def extract_decimal_episode_label(text: str) -> str | None:
    value = normalize_episode_text(str(text or ""))
    if _EXTRA_OR_CREDIT_RELEASE_PATTERN.search(value):
        return None
    value = _main_episode_text(value)
    patterns = (
        (r"\bS0*([1-9]\d?)E(\d{1,3}\.\d{1,2})(?:v\d+)?\b", 2, True),
        (r"\bE(\d{1,3}\.\d{1,2})(?:v\d+)?\b", 1, True),
        (r"\b(?:EPISODE|EP)\.?\s*(\d{1,3}\.\d{1,2})\b", 1, True),
        (r"\u7B2C\s*(\d{1,3}\.\d{1,2})\s*[\u8BDD\u8A71\u96C6]", 1, True),
        (r"[\[\u3010(]\s*(\d{1,3}\.\d{1,2})(?:v\d+)?\s*[\]\u3011)]", 1, False),
        (r"(?:^|[^\dA-Za-z.])-\s*(\d{1,3}\.\d{1,2})(?:v\d+)?(?=\s*(?:\[|\u3010|\(|$))", 1, False),
        (r"(?<![\dA-Za-z.])(\d{1,3}\.\d{1,2})(?:v\d+)?(?=\s*(?:[\[\u3010(]|$))", 1, False),
    )
    for pat, group_index, explicit in patterns:
        for match in re.finditer(pat, value, re.IGNORECASE):
            raw = match.group(group_index)
            try:
                number = float(raw)
            except ValueError:
                continue
            if is_technical_episode_candidate(
                value, match.start(group_index), match.end(group_index), number, explicit_marker=explicit
            ):
                continue
            return raw
    return None


def extract_episode_number(text: str) -> int | float | None:
    """Extract an episode number from a release name or file name.

    Decimal specials (「第10.5话」/「S01E10.5」/「- 10.5 [」) return floats so
    they stay distinct from the surrounding main-line episodes; ordinary
    releases keep returning ints.
    """
    value = normalize_episode_text(str(text or ""))
    if _EXTRA_OR_CREDIT_RELEASE_PATTERN.search(value):
        return None
    value = _main_episode_text(value)
    chinese = re.search(r"第\s*([一二三四五六七八九十两〇零]{1,3})\s*[话話集]", value)
    if chinese and (ordinal := chinese_numeral_value(chinese[1])):
        return ordinal
    aliases = episode_alias_pairs(value)
    if aliases:
        return aliases[0][1]
    # Season 0 (S00Exx) is universally reserved for specials; never misclassify
    # it as a mainline TV episode.
    if re.search(r"\bS00E0*\d{1,3}(?:\.\d{1,2})?(?:v\d+)?\b", value, re.IGNORECASE):
        return None
    patterns = (
        (r"\bS0*[1-9]\d?E(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", True),
        (r"\bE(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", True),
        (r"\b(?:EPISODE|EP)\.?\s*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", True),
        (r"第\s*(\d{1,3}(?:\.\d{1,2})?)\s*[话話集]", True),
        (r"(?:^|[^\dA-Za-z.])-\s*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?=\s*(?:\[|【|\(|$))", False),
        (r"[\[【(]\s*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?:\s*\([^)]*\))?\s*(?:END|FIN(?:AL)?|完(?:结)?)?\s*[\]】)]", False),
        (r"(?<![\dA-Za-z.])(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?=\s*(?:END|FIN(?:AL)?|完(?:结)?|GB|BIG5|CHS|CHT|JPSC|JPTC)(?:\b|[^\w]))", False),
        (r"(?<![\dA-Za-z.])(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?=\s*(?:[\(【\[]|$))", False),
    )
    for pat, explicit in (*patterns, (TITLED_EPISODE_FIELD, False)):
        for match in re.finditer(pat, value, re.IGNORECASE):
            try:
                number = float(match.group(1))
            except ValueError:
                continue
            if is_technical_episode_candidate(
                value, match.start(1), match.end(1), number, explicit_marker=explicit
            ):
                continue
            return int(number) if number.is_integer() else number
    return None


def extract_rss_episode_label(text: str) -> str | None:
    if is_collection_title(text):
        return None
    decimal = extract_decimal_episode_label(text)
    if decimal:
        return decimal
    number = extract_episode_number(text)
    return str(number) if number is not None else None


def extract_rss_episode_span(text: str) -> tuple[int, int] | None:
    value = text or ""
    separators = r"_|-|~|\uFF5E|\u2013|\u2014|\u81F3|\u5230"
    patterns = [
        rf"[\[\u3010(]\s*(\d{{1,3}})\s*(?:{separators})\s*(\d{{1,3}})(?:\s*(?:END|FIN(?:AL)?|\u5B8C))?\s*[\]\u3011)]",
        rf"(?:\u7B2C\s*)?(\d{{1,3}})\s*(?:{separators})\s*(\d{{1,3}})(?:\s*[\u8BDD\u8A71\u96C6])",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, value, re.IGNORECASE):
            start, end = int(match.group(1)), int(match.group(2))
            if 0 < start <= end <= 999 and end - start <= 200:
                return start, end
    return None


def extract_special_episode_number(text: Any) -> int | float | None:
    value = normalize_episode_text(str(text or ""))
    if _EXTRA_OR_CREDIT_RELEASE_PATTERN.search(value):
        return None
    for pattern, explicit in _SPECIAL_EPISODE_PATTERNS:
        for match in re.finditer(pattern, value, re.IGNORECASE):
            raw = match.group(1)
            # 「OVA第一话」style Chinese numerals.
            number: int | float | None
            if "." in raw:
                if not raw.replace(".", "", 1).isdigit():
                    continue
                number = float(raw)
            else:
                number = int(raw) if raw.isdigit() else chinese_numeral_value(raw)
            if number is None or not 0 < number <= 999:
                continue
            if raw[0].isdigit() and is_technical_episode_candidate(
                value, match.start(1), match.end(1), float(number), explicit_marker=explicit
            ):
                continue
            return number
    return None


def is_collection_title(text: str) -> bool:
    value = normalize_episode_text(text or "")
    lower = value.lower()
    # Older Mikan releases frequently use bracketed underscore ranges such as
    # [01_12] and [09_10].  They are season packs, not episode 12/10.  Keep the
    # pattern bracket-scoped so language tags such as [CHT_JPN] are unaffected.
    if extract_rss_episode_span(value):
        return True
    if any(word in lower for word in ("合集", "合辑", "全集", "全话", "batch", "complete", "collection")):
        return True
    season = re.search(r"\bS\d{1,2}(?:v\d+)?\b", value, re.I)
    if not season or re.search(r"\bS\d{1,2}E\d", value, re.I):
        return False
    # S2 alone can be a full pack. An independent episode token *after*
    # the season (including [S2][03]) identifies an individual release.
    tail = value[season.end():]
    return extract_episode_number(tail) is None


def local_episode_aliases_from_texts(texts: Iterable[str]) -> dict[int, int]:
    candidates: dict[int, set[int]] = {}
    for text in texts:
        for local_ep, global_ep in episode_alias_pairs(str(text or "")):
            candidates.setdefault(local_ep, set()).add(global_ep)
    # Conflicting offsets usually mean multiple installments leaked into a
    # feed. Do not pick a winner based on source order or number of releases.
    offsets = {global_ep - local_ep for local_ep, values in candidates.items() for global_ep in values}
    if len(offsets) > 1:
        return {}
    return {local_ep: next(iter(values)) for local_ep, values in candidates.items() if len(values) == 1}


def official_episode_numbers(main_episodes: list[dict[str, Any]]) -> set[float]:
    return {
        ep
        for ep in (safe_episode_number(row.get("sort") or row.get("ep")) for row in main_episodes)
        if ep is not None and ep > 0
    }


def safe_episode_number(value: Any) -> float | None:
    """Episode number preserving decimal specials (10.5), unlike safe_episode_int."""
    if value is None or value == "":
        return None
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 9999 else None


def same_episode_number(left: Any, right: Any) -> bool:
    """Epsilon equality for episode numbers across parse sources (10.5 == 10.50)."""
    first = safe_episode_number(left)
    second = safe_episode_number(right)
    if first is None or second is None:
        return False
    return abs(first - second) < 0.001


def extract_rss_episode_number(text: str) -> int | float | None:
    if is_collection_title(text):
        return None
    return extract_episode_number(text)
