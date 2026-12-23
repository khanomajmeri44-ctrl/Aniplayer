"""Keep film ordinals distinct from seasons, episode indices and technical tags."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .video_extras import video_extra

_MARKER = re.compile(
    r"(?i)(?:剧场版|劇場版|电影版?|電影版?|(?<![a-z0-9])(?:the[ ._-]+)?movie(?![a-z])|(?<![a-z0-9])m(?=\d{1,3}(?![a-z0-9])))"
    r"(?:[\s._#:\-\[\]【】]*(?:第\s*)?0*([1-9]\d{0,2})(?!\d|[pPkK万萬億亿])(?:部|作)?)?"
)
_PACK = re.compile(r"(?i)合集|全集|全套|collection|\bbatch\b|\d\s*[-~～至]\s*\d")
_TAG = re.compile(
    r"(?i)^(?:正片|本篇|SP\b|特典|NCOP|BDRIP|WEB[- .]?DL|BLU[- ]?RAY|\d{3,4}[pi]|[248]K|HEVC|AVC|FLAC|MKV|简繁|繁简|CHS|CHT)"
)


def movie(value: str) -> bool:
    return bool(_MARKER.search(value))


def ordinals(value: str) -> set[int]:
    return {int(m[1]) for m in _MARKER.finditer(value) if m[1]}


def title_key(value: str) -> str:
    return re.sub(r"[^0-9a-z\u3040-\u9fff]", "", unicodedata.normalize("NFKC", _MARKER.sub(" ", value)).lower())


def subject_name_matches(query: str, name: str, platform: str) -> bool:
    if query == name:
        return True
    if not movie(query) or (not movie(name) and not movie(platform)):
        return False
    if ordinals(name) and ordinals(query) != ordinals(name):
        return False
    return len(title_key(query)) >= 4 and title_key(query) == title_key(name)


def _complete_title(name: str, label: str) -> bool:
    key = title_key(name)
    if len(key) < 4:
        return False
    text = unicodedata.normalize("NFKC", label).lower()
    token = r"0-9a-z\u3040-\u9fff"
    pattern = rf"[^{token}]*".join(map(re.escape, key))
    return bool(re.search(rf"(?<![{token}]){pattern}(?![{token}])", text))


def matches(title: str, label: str, aliases: tuple[str, ...] = (), *, verified: tuple[str, ...] = ()) -> bool:
    """Require the work as well as the requested film number or distinctive title."""
    wanted, found = ordinals(title), ordinals(label)
    if wanted and not found and verified:
        # Unnumbered evidence must identify the complete work, not a prefix
        # of a sequel, a numbered episode, or an alternate cut.
        if re.search(r"(?i)(?:\s-\s*|\[)\d{1,3}(?:v\d+)?(?=\s|\]|$)|(?:前篇|后篇|後篇|续集|続編)|\bpart\s*\d+", label):
            return False
        if not any(_complete_title(n, label) for n in verified):
            return False
    elif not movie(label) or len(found) > 1 or wanted != found:
        return False
    if video_extra(label + ".mkv") or re.search(r"(?i)(?:^|[\s\[【])(?:SP\d*|特典|花絮)(?=$|[\s\]】])", label):
        return False
    if _PACK.search(label) or re.search(r"(?i)(?<![a-z0-9])(?:EP?\d+|TV|OVA|OAD)(?![a-z0-9])|第\d+[集话話]", label):
        return False
    source = title_key(label)
    for term in (title, *aliases):
        key = title_key(term)
        if not key or key.isdigit() or key not in source:
            continue
        if not wanted and (title_key(term) != title_key(title) or len(key) < 4):
            continue
        if len(key) >= 4 or (
            len(key) >= 2
            and re.search(
                r"(?<![a-z0-9\u3040-\u9fff])" + re.escape(key) + r"(?![a-z0-9\u3040-\u9fff])",
                _MARKER.sub(" ", label).lower(),
            )
        ):
            return True
    return False


def expand_shorthand(value: str) -> str:
    return re.sub(r"(?i)(?<![a-z0-9])m(\d{1,3})(?![a-z0-9])", r"剧场版 \1", value)


def movie_folder(raw: str, cleaned: str) -> str:
    """Reassemble adjacent release fields which the generic folder cleaner discards."""
    if not movie(raw) or _PACK.search(raw):
        return cleaned
    parts: list[str] = re.findall(r"[\[【]([^\]】]+)[\]】]", raw)
    # Preserve a localized subtitle split from the ordinal by release brackets.
    for index, field in enumerate(parts):
        marker = _MARKER.search(field)
        if not marker or not marker[1]:
            continue
        work = field[:marker.start()].strip()
        if not work and index and field[marker.end():].strip():
            work = parts[index - 1].strip()
            if work != cleaned.strip() or movie(work):
                continue
            return " ".join((work, field.strip()))
        if work and not field[marker.end():].strip() and index + 1 < len(parts):
            subtitle = parts[index + 1].strip()
            if (not _TAG.match(subtitle) and not movie(subtitle)
                    and re.search(r"[ぁ-ヿ一-龥]|[a-zA-Z]{2,}\s+[a-zA-Z]", subtitle)
                    and not re.search(r"字幕|外挂|外掛|内封|內封|音轨|音軌|配音|压制|壓制|特典", subtitle)):
                return expand_shorthand(field.strip()) + " " + subtitle
    for index, field in enumerate(parts):
        if index and _MARKER.fullmatch(field.strip()) and not movie(parts[index - 1]):
            work = parts[index - 1].strip()
            if re.search(r"(?i)raws?|studio|字幕组|字幕組|sub$", work):
                continue
            tail: list[str] = []
            for part in parts[index + 1 :]:
                if _TAG.match(part.strip()) or len(tail) == 2:
                    break
                tail.append(part.strip())
            return " ".join([work, field, *tail])
    cleaned = expand_shorthand(cleaned)
    if cleaned and not movie(cleaned):
        if re.match(r"^\d{1,3}\s", cleaned) and ordinals(raw):
            return f"剧场版 {cleaned}"
        return f"{cleaned} 剧场版" + "".join(f" {n}" for n in sorted(ordinals(raw)))
    return cleaned


def names(subject: dict[str, Any]) -> list[str]:
    result = [str(subject.get(key) or "") for key in ("name_cn", "name")]
    fields = subject.get("infobox")
    for field in fields if isinstance(fields, list) else []:
        if not isinstance(field, dict) or field.get("key") not in {"别名", "別名", "英文名"}:
            continue
        values = field.get("value")
        for v in values if isinstance(values, list) else [values]:
            value = v.get("v") if isinstance(v, dict) else v
            if isinstance(value, str):
                result.append(value)
    return [name for name in result if name]


def film_numbers(subject: dict[str, Any]) -> set[int]:
    return {number for name in names(subject) for number in ordinals(name)}


def search_names(subject: dict[str, Any]) -> list[str]:
    values = [n.strip() for n in names(subject) if len(n) <= 160][:24]
    for name in values.copy():
        numbers = ordinals(name)
        if len(numbers) == 1:
            base = _MARKER.sub(" ", name).strip()
            if base:
                values.append(f"{base} M{next(iter(numbers))}")
    return list(dict.fromkeys(values))
