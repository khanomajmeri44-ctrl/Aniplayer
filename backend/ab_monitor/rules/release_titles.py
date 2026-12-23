"""Recognize metadata-only release fields without discarding a work title."""

from __future__ import annotations

import re
import unicodedata

_LANGUAGE = re.compile(
    r"(?i)(?:简体?|簡體?|繁[体體]?|中[文]?|日[文语語]?|英[文语語]?|"
    r"双语|雙語|双字|雙字|双音轨|雙音軌|GB(?:2312|K)?|BIG5|CH[ST]|[ST]C|ZHO?|JPN?|ENG?|JAP|"
    r"内嵌|內嵌|内封|內封|外挂|外掛|硬字幕|软字幕|字幕|中字|[\s&+/,、._-])+"
)
_TAIL = re.compile(r"[\[【(]([^\[\]【】()]{1,64})[\]】)]\s*$")


def language_field(value: str) -> bool:
    text = unicodedata.normalize("NFKC", value).strip()
    return bool(2 <= len(text) <= 64 and _LANGUAGE.fullmatch(text) and re.search(r"[a-zA-Z\u3400-\u9fff]", text))


def strip_language_fields(value: str) -> str:
    while match := _TAIL.search(value):
        prefix = value[: match.start()].rstrip()
        if not prefix or not language_field(match[1]):
            break
        value = prefix
    return value


def localized_title(value: str) -> str:
    """Secondary query for a CJK title followed by a multiword romanization."""
    split = re.fullmatch(r"(.{2,}[ぁ-ヿ一-鿿])\s+([A-Za-z][\w'.-]*(?:\s+[\w'.-]+){2,})", value)
    if (
        not split
        or not split[2].isascii()
        or re.search(
            r"(?i)\b(?:season|part|movie|final|chapter|episode|ova|special|[ms]\d+|[ivx]+|\d+(?![\d-]))\b", split[2]
        )
    ):
        return ""
    return split[1].strip()
