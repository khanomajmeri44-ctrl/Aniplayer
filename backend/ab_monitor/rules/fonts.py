"""字幕字体规则: 默认字体、语言短码归一化与按语言字体映射清洗。

保持纯函数, 同时供 configuration(设置校验)与 aisubs(ASS 输出)使用;
不要从这两个包导入, 否则会形成 configuration -> aisubs -> playback -> configuration
的循环依赖。
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

DEFAULT_FONT_FAMILY = "思源黑体 CN Medium"
# ffprobe 常用 ISO 639-2 与 BCP-47 变体收敛到短码。
_LANGUAGE_ALIASES = {
    "jpn": "ja", "jp": "ja",
    "chi": "zh", "zho": "zh", "cn": "zh",
    "eng": "en",
    "kor": "ko",
}
_LANGUAGE_CODE = re.compile(r"^[a-z]{2,3}$")
_FONT_INVALID_CHARS = re.compile(r"[\x00-\x1f;{},]+")
MAX_FONT_LANGUAGES = 20


def normalize_language(value: Any) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    primary = text.split("-", 1)[0]
    return _LANGUAGE_ALIASES.get(primary, primary)


def sanitize_font_family(value: Any, default: str = "") -> str:
    cleaned = _FONT_INVALID_CHARS.sub("", str(value or "")).strip()[:120]
    return cleaned or default


def sanitize_fonts(value: Any) -> dict[str, str]:
    """语言 -> 字体 family; 非法键与空值丢弃, 空值表示跟随默认字体。"""
    if not isinstance(value, Mapping):
        return {}
    fonts: dict[str, str] = {}
    for raw_language, raw_family in value.items():
        language = normalize_language(raw_language)
        if not _LANGUAGE_CODE.fullmatch(language):
            continue
        family = sanitize_font_family(raw_family)
        if family:
            fonts[language] = family
        if len(fonts) >= MAX_FONT_LANGUAGES:
            break
    return fonts


def resolve_font_family(fonts: Mapping[str, str], language: Any, fallback: str) -> str:
    return str(fonts.get(normalize_language(language)) or fallback)
