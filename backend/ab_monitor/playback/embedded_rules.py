from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .files import GuardedMediaFiles
from .ports import MediaFiles

HIGH_FIDELITY_TEXT_SUBTITLE_CODECS = {"ass", "ssa"}
IMAGE_SUBTITLE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
INVALID_SUBTITLE_CODECS = {"", "bin_data", "none", "unknown"}
FONT_ATTACHMENT_CODECS = {"otf", "ttf"}
MAX_EMBEDDED_FONT_COUNT = 64
MAX_EMBEDDED_FONT_BYTES = 64 * 1024 * 1024
MAX_EMBEDDED_FONT_TOTAL_BYTES = 256 * 1024 * 1024


def subtitle_render_mode_for_codec(codec: Any) -> str:
    value = str(codec or "").lower().strip().lstrip(".")
    return "burn" if value in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS | IMAGE_SUBTITLE_CODECS else "track"


def subtitle_stream_public_id(video_path: Path, stream_index: int, *, files: MediaFiles | None = None) -> str:
    access = files if files is not None else GuardedMediaFiles()
    raw = f"{access.resolve(video_path)}::subtitle-stream::{int(stream_index)}"
    return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def subtitle_language_label(name: str) -> str:
    text = str(name or "").lower()
    if any(token in text for token in ("zh-cn", "zh-hans", "chs", "jpsc", "gb2312", "simplified", "简", "简体")):
        return "中文 - 简体"
    if any(token in text for token in ("zh-tw", "zh-hant", "cht", "jptc", "big5", "traditional", "繁", "繁体")):
        return "中文 - 繁体"
    if any(token in text for token in ("zh", "chi", "zho", "中文", "chinese")):
        return "中文"
    return "本地字幕"


def subtitle_track_role(value: Any) -> str:
    text = str(value or "").strip().lower()
    supplemental_pattern = (
        r"(?:annotation|commentary|comments?|signs?\s*(?:&|and|\+)?\s*songs?|"
        r"歌词|注释|註釋|评论|評論|解说|解說)"
    )
    if re.search(supplemental_pattern, text, re.I):
        return "supplemental"
    return "primary"


def is_image_subtitle_codec(codec: Any) -> bool:
    return str(codec or "").lower().strip().lstrip(".") in IMAGE_SUBTITLE_CODECS
