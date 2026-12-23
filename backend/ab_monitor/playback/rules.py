from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from .files import GuardedMediaFiles
from .ports import MediaFiles


def video_cache_key(path: Path, variant: str | None = None, *, files: MediaFiles | None = None) -> str:
    access = files if files is not None else GuardedMediaFiles()
    return media_cache_key(access.resolve(path), access.stat(path), variant)


def media_cache_key(path: Path, stat: os.stat_result, variant: str | None = None) -> str:
    """Key derived media by file generation, including replacements that retain mtime."""
    fields = (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, variant or "")
    return hashlib.sha256("\0".join(map(str, fields)).encode("utf-8", "surrogateescape")).hexdigest()


def quality_label(height: int | None) -> str:
    value = int(height or 0)
    if value >= 2000:
        return "4K" if value >= 2000 and value < 3000 else f"{value}P"
    if 1300 <= value < 2000:
        return "2K" if value >= 1300 and value < 1700 else f"{value}P"
    return f"{value}P" if value > 0 else "AUTO"


def infer_video_height_from_name(name: str) -> int | None:
    text = str(name or "").lower()
    if re.search(r"(^|[^a-z0-9])4k([^a-z0-9]|$)", text):
        return 2160
    if re.search(r"(^|[^a-z0-9])2k([^a-z0-9]|$)", text):
        return 1440
    match = re.search(r"(?<!\d)(2160|1440|1080|960|900|720|576|540|480|360)\s*p(?!\d)", text)
    if match:
        return int(match.group(1))
    return None


def video_quality_options(source_height: int | None) -> list[dict[str, Any]]:
    height = int(source_height or 0)
    if height <= 0:
        return [
            {"height": 1080, "label": "1080P", "original": False},
            {"height": 720, "label": "720P", "original": False},
            {"height": 480, "label": "480P", "original": False},
        ]
    standard = [2160, 1080, 720, 480]
    values: list[int] = []
    if height in standard:
        values.extend([item for item in standard if item <= height])
    else:
        values.append(height)
        values.extend([item for item in standard if item < height])
    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    for value in values:
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        result.append({"height": value, "label": quality_label(value), "original": value == height})
    return result or [{"height": height, "label": quality_label(height), "original": True}]


def is_video(path: Path) -> bool:
    return video_extension(path) in VIDEO_EXTENSIONS
