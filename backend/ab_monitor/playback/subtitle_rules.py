"""Subtitle conversion and authored layout rules, independent of the old core.

File decoding and archive selection keep their historical behavior. Filesystem
trust, mutation, caching and execution control belong to the subtitle service.
"""
from __future__ import annotations

import gzip
import hashlib
import html
import io
import math
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..rules.media_formats import VIDEO_EXTENSIONS
from ..rules.paths import safe_basename
from ..rules.xml import parse_untrusted_xml
from ..uploads.rules import SUB_EXTENSIONS
from .embedded_rules import HIGH_FIDELITY_TEXT_SUBTITLE_CODECS

# AI 生成字幕的文件名前缀: 用户在字幕列表中区分生成字幕与字幕组原始字幕。
# 生成文件名形如 "[aniplayer生成]{视频 stem}.chs&jpn.ass"。
GENERATED_SUBTITLE_MARKER = "[aniplayer生成]"


def generated_subtitle_names(video: Path, siblings: Iterable[Path] = ()) -> tuple[str, str]:
    source = hashlib.sha256(video.name.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    qualified = f"{GENERATED_SUBTITLE_MARKER}{video.stem}.source-{source}.chs&jpn"
    stem = f"{GENERATED_SUBTITLE_MARKER}{video.stem}.chs&jpn"
    qualified_names = {f"{qualified}.ass", f"{qualified}.srt"}
    for path in siblings:
        if ((path.name != video.name and path.stem.casefold() == video.stem.casefold()
             and path.suffix.casefold() in VIDEO_EXTENSIONS)
                or path.name in qualified_names):
            stem = qualified
            break
    return f"{stem}.ass", f"{stem}.srt"


def generated_subtitle_matches(name: str, expected: tuple[str, str]) -> bool:
    for filename in expected:
        stem, suffix = filename.rsplit(".", 1)
        if name == filename or re.fullmatch(rf"{re.escape(stem)}\.(?:[2-9]|[1-9][0-9]{{1,2}})\.{suffix}", name):
            return True
    return False


def ffmpeg_filter_path(value: Path) -> str:
    """Escape a trusted local path for use inside an FFmpeg filter argument."""
    return (
        str(value)
        .replace("\\", "/")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace(",", r"\,")
        .replace("[", r"\[")
        .replace("]", r"\]")
    )

def ffmpeg_text_subtitle_filter(
    subtitle_path: Path,
    fonts_dir: Path,
    codec: Any,
    source_width: int | None = None,
    source_height: int | None = None,
    stream_ordinal: int | None = None,
) -> str:
    """Build a libass filter without flattening authored ASS layout or animation."""
    normalized_codec = str(codec or "").lower().strip().lstrip(".")
    filter_name = "ass" if stream_ordinal is None and normalized_codec in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS else "subtitles"
    options = [f"{filter_name}='{ffmpeg_filter_path(subtitle_path)}'"]
    if stream_ordinal is not None:
        options.append(f"si={max(0, int(stream_ordinal))}")
    options.append(f"fontsdir='{ffmpeg_filter_path(fonts_dir)}'")
    width = int(source_width or 0)
    height = int(source_height or 0)
    if width > 0 and height > 0:
        options.append(f"original_size={width}x{height}")
    if filter_name == "ass":
        options.append("shaping=complex")
    else:
        options.append("wrap_unicode=1")
    return ":".join(options)

def ffmpeg_subtitle_timeline_chain(
    subtitle_filter: str,
    video_filter: str,
    source_start: float = 0.0,
) -> str:
    """Let libass see absolute media time while keeping the HLS output at zero."""
    try:
        start = max(0.0, float(source_start or 0.0))
    except (TypeError, ValueError):
        start = 0.0
    if start <= 0.0005:
        return f"{subtitle_filter},{video_filter}"
    shift = f"{start:.3f}"
    return f"setpts=PTS+{shift}/TB,{subtitle_filter},setpts=PTS-{shift}/TB,{video_filter}"

def subtitle_vtt_is_usable(value: Any) -> bool:
    text = str(value or "")
    return text.lstrip("\ufeff").upper().startswith("WEBVTT") and bool(
        re.search(r"\d{2}:\d{2}(?::\d{2})?[.,]\d{3}\s+-->\s+\d{2}:\d{2}(?::\d{2})?[.,]\d{3}", text)
    )

def safe_subtitle_upload_name(video_path: Path, filename: str) -> str:
    base = safe_basename(filename)
    suffix = Path(base).suffix.lower()
    if suffix not in SUB_EXTENSIONS:
        raise ValueError("unsupported subtitle format")
    stem = Path(base).stem.strip() or "subtitle"
    stem = re.sub(r"[^\w.\-\u4e00-\u9fff]+", ".", stem, flags=re.UNICODE).strip(".-_")[:80] or "subtitle"
    if stem.lower().startswith(video_path.stem.lower()):
        name = f"{stem}{suffix}"
    else:
        name = f"{video_path.stem}.{stem}{suffix}"
    return safe_basename(name)

def parse_subtitle_time(value: str) -> float | None:
    text = str(value or "").strip().replace(",", ".")
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:\.(\d{1,3}))?", text)
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    if minutes >= 60 or seconds >= 60:
        return None
    millis = int((match.group(4) or "0").ljust(3, "0")[:3])
    return hours * 3600 + minutes * 60 + seconds + millis / 1000

def format_vtt_time(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds or 0) * 1000)))  # noqa: RUF046 — preserve captured rule
    hours, rem = divmod(total_ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"

def subtitle_vtt_settings(
    line: float | None = None,
    position: float | None = None,
    align: str | None = None,
    size: float | None = None,
    color: str | None = None,
    font: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
    region: str | None = None,
    writing: str | None = None,
) -> str:
    parts: list[str] = []
    def finite_number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    line_value = finite_number(line)
    position_value = finite_number(position)
    size_value = finite_number(size)
    if line_value is not None:
        parts.append(f"line:{max(0, min(100, line_value)):g}%")
    if position_value is not None:
        parts.append(f"position:{max(0, min(100, position_value)):g}%")
    if align in {"start", "center", "end"}:
        parts.append(f"align:{align}")
    if size_value is not None:
        parts.append(f"size:{max(45, min(260, size_value)):g}%")
    if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        parts.append(f"x-color:{urllib.parse.quote(color, safe='')}")
    if font:
        safe_font = re.sub(r"[\x00-\x1f]+", "", str(font)).strip()[:80]
        if safe_font:
            parts.append(f"x-font:{urllib.parse.quote(safe_font, safe='')}")
    if bold:
        parts.append("x-bold:1")
    if italic:
        parts.append("x-italic:1")
    if region in {"top", "middle", "bottom"}:
        parts.append(f"x-region:{region}")
    if writing in {"vertical-rl", "vertical-lr", "horizontal-tb"}:
        parts.append(f"x-writing:{writing}")
    return (" " + " ".join(parts)) if parts else ""

_VTT_LINE_RE = re.compile(r"(?:^|\s)line:([-\d.]+)%")
_VTT_POS_RE = re.compile(r"(?:^|\s)position:([-\d.]+)%")
_VTT_REGION_RE = re.compile(r"(?:^|\s)x-region:(top|middle|bottom)\b")
_VTT_ROLE_SONG_RE = re.compile(r"(?:^|\s)x-role:song\b")


def _extract_vtt_float(pattern: re.Pattern[str], settings: str) -> float | None:
    match = pattern.search(settings)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _replace_vtt_line(settings: str, new_line: float) -> str:
    formatted = f"line:{max(0, min(100, round(new_line, 1))):g}%"
    if _VTT_LINE_RE.search(settings):
        return _VTT_LINE_RE.sub(lambda m: (" " if m.group(0).startswith(" ") else "") + formatted, settings, count=1).strip()
    return f"{settings} {formatted}".strip() if settings else formatted


def _restack_overlapping_vtt_cues(cues: list[dict[str, Any]]) -> None:
    """防止同时显示的多个 WebVTT cue 压在同一垂直行(例如双语错峰轨、多人同时说话)。

    单条或不重叠的 cue 完全不触发; 当两条同时在屏的 cue 水平接近且垂直 line% 碰撞时,
    底部字幕向上顺延、顶部字幕向下顺延, 保证浏览器原生 <track> 与移动端均不叠字。
    """
    active: list[dict[str, Any]] = []
    for cue in cues:
        start = float(cue["start"])
        active = [item for item in active if float(item["end"]) > start + 0.001]
        cur_line = cue["line"]
        if cur_line is None:
            active.append(cue)
            continue
        cur_pos = float(cue["position"]) if cue["position"] is not None else 50.0
        cur_region = str(cue["region"] or ("top" if cur_line <= 35 else "bottom"))
        cur_lines_count = max(1, str(cue["body"]).count("\n") + 1)
        # 迭代检查是否与任一仍在屏的同水平区域 cue 垂直碰撞。
        adjusted = float(cur_line)
        for _ in range(6):
            collided = False
            for other in active:
                other_line = other["line"]
                if other_line is None:
                    continue
                other_pos = float(other["position"]) if other["position"] is not None else 50.0
                if abs(cur_pos - other_pos) >= 22.0:
                    continue
                other_lines_count = max(1, str(other["body"]).count("\n") + 1)
                step = max(6.5, max(cur_lines_count, other_lines_count) * 6.0)
                if abs(adjusted - float(other_line)) < step - 0.1:
                    collided = True
                    if cur_region == "top":
                        adjusted = min(46.0, float(other_line) + step)
                    else:
                        adjusted = max(10.0, float(other_line) - step)
                    break
            if not collided:
                break
        if abs(adjusted - float(cur_line)) >= 0.1:
            cue["line"] = adjusted
            cue["settings"] = _replace_vtt_line(str(cue["settings"]), adjusted)
        active.append(cue)


def adjust_vtt_for_player(
    body: str,
    offset: float = 0,
    line: float | None = None,
    size: float | None = None,
    offset_x: float | None = None,
) -> str:
    """Apply user playback adjustments without mutating the subtitle file."""
    timing = re.compile(
        r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})(?P<settings>[^\r\n]*)"
    )
    try:
        safe_offset = float(offset or 0)
    except (TypeError, ValueError):
        safe_offset = 0.0
    if not math.isfinite(safe_offset):
        safe_offset = 0.0
    try:
        safe_offset_x = float(offset_x) if offset_x is not None else 0.0
    except (TypeError, ValueError):
        safe_offset_x = 0.0
    if not math.isfinite(safe_offset_x):
        safe_offset_x = 0.0
    safe_offset_x = max(-40.0, min(40.0, safe_offset_x))

    blocks: list[tuple[str, Any]] = []
    cue_entries: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\s*\r?\n", str(body or "").replace("\r\n", "\n")):
        match = timing.search(block)
        if not match:
            if block.strip():
                blocks.append(("raw", block))
            continue
        start = parse_subtitle_time(match.group("start"))
        end = parse_subtitle_time(match.group("end"))
        if start is None or end is None or end <= start:
            continue
        shifted_start = max(0.0, start + safe_offset)
        shifted_end = end + safe_offset
        if shifted_end <= 0:
            continue
        raw_settings = (match.group("settings") or "").strip()
        region_match = _VTT_REGION_RE.search(raw_settings)
        region = region_match.group(1) if region_match else None
        is_song_cue = bool(_VTT_ROLE_SONG_RE.search(raw_settings))
        orig_line = _extract_vtt_float(_VTT_LINE_RE, raw_settings)
        orig_pos = _extract_vtt_float(_VTT_POS_RE, raw_settings)
        adjusted_pos: float | None = None
        if not is_song_cue and abs(safe_offset_x) >= 0.05:
            base_pos = orig_pos if orig_pos is not None else 50.0
            adjusted_pos = round(max(10.0, min(90.0, base_pos + safe_offset_x)), 1)
        # 顶部/侧边字幕(如 OP/ED 歌词与顶部注释)在用户仅调整底部字幕位置时保留原有位置,
        # 避免被整体拉到底部与主对白重叠。
        preserve_song_layout = is_song_cue and (orig_line is not None or orig_pos is not None)
        preserve_non_bottom_line = (
            region in {"top", "middle"}
            and orig_line is not None
            and orig_line <= 65.0
            and line is not None
            and float(line) >= 50.0
        )
        strip_keys: list[str] = []
        if size is not None:
            strip_keys.append("size")
        if adjusted_pos is not None:
            strip_keys.append("position")
        if preserve_song_layout:
            stripped = re.sub(r"(?:^|\s)size:[^\s]+", "", raw_settings).strip() if size is not None else raw_settings
            overrides = subtitle_vtt_settings(size=size).strip()
        elif preserve_non_bottom_line:
            if strip_keys:
                stripped = re.sub(rf"(?:^|\s)(?:{'|'.join(strip_keys)}):[^\s]+", "", raw_settings).strip()
            else:
                stripped = raw_settings
            overrides = subtitle_vtt_settings(position=adjusted_pos, size=size).strip()
        else:
            if line is not None:
                strip_keys.append("line")
            if strip_keys:
                stripped = re.sub(rf"(?:^|\s)(?:{'|'.join(strip_keys)}):[^\s]+", "", raw_settings).strip()
            else:
                stripped = raw_settings
            overrides = subtitle_vtt_settings(line=line, position=adjusted_pos, size=size).strip()
        suffix = " ".join(part for part in (stripped, overrides) if part)
        entry = {
            "prefix": block[: match.start()],
            "body": block[match.end() :].lstrip("\n"),
            "after": block[match.end() :],
            "start": shifted_start,
            "end": shifted_end,
            "settings": suffix,
            "line": _extract_vtt_float(_VTT_LINE_RE, suffix),
            "position": _extract_vtt_float(_VTT_POS_RE, suffix),
            "region": region,
        }
        cue_entries.append(entry)
        blocks.append(("cue", entry))

    _restack_overlapping_vtt_cues(cue_entries)

    adjusted_blocks: list[str] = []
    for kind, item in blocks:
        if kind == "raw":
            adjusted_blocks.append(str(item))
            continue
        suffix = str(item["settings"])
        replacement = (
            f"{format_vtt_time(item['start'])} --> {format_vtt_time(item['end'])}"
            + (f" {suffix}" if suffix else "")
        )
        adjusted_blocks.append(str(item["prefix"]) + replacement + str(item["after"]))
    return "\n\n".join(adjusted_blocks).rstrip() + "\n"

def subtitle_player_timeline_offset(user_offset: float, source_start: float) -> float:
    """Map absolute subtitle cues onto a media source that starts later in the episode."""
    try:
        safe_user_offset = float(user_offset or 0)
    except (TypeError, ValueError):
        safe_user_offset = 0.0
    try:
        safe_source_start = float(source_start or 0)
    except (TypeError, ValueError):
        safe_source_start = 0.0
    if not math.isfinite(safe_user_offset):
        safe_user_offset = 0.0
    if not math.isfinite(safe_source_start):
        safe_source_start = 0.0
    safe_user_offset = max(-5.0, min(5.0, safe_user_offset))
    safe_source_start = max(0.0, min(86_400.0, safe_source_start))
    return safe_user_offset - safe_source_start

def ass_alignment_settings(value: Any) -> dict[str, Any]:
    try:
        alignment = int(str(value or "2").strip())
    except ValueError:
        alignment = 2
    mapping = {
        1: {"line": 92, "position": 18, "align": "start", "region": "bottom"},
        2: {"line": 92, "position": 50, "align": "center", "region": "bottom"},
        3: {"line": 92, "position": 82, "align": "end", "region": "bottom"},
        4: {"line": 50, "position": 18, "align": "start", "region": "middle"},
        5: {"line": 50, "position": 50, "align": "center", "region": "middle"},
        6: {"line": 50, "position": 82, "align": "end", "region": "middle"},
        7: {"line": 5, "position": 18, "align": "start", "region": "top"},
        8: {"line": 5, "position": 50, "align": "center", "region": "top"},
        9: {"line": 5, "position": 82, "align": "end", "region": "top"},
    }
    return mapping.get(alignment, mapping[2])

def ass_inline_alignment(value: str) -> int | None:
    match = re.search(r"\\an([1-9])", value or "")
    return int(match.group(1)) if match else None

def ass_font_is_vertical(value: Any) -> bool:
    return str(value or "").strip().startswith("@")

def ass_inline_writing_mode(value: str) -> str | None:
    raw = value or ""
    fn_match = re.search(r"\\fn\s*([^\\}]+)", raw)
    if fn_match and ass_font_is_vertical(fn_match.group(1)):
        return "vertical-rl"
    if re.search(r"\\(?:tate|vert(?:ical)?|writingmode)\b", raw, re.IGNORECASE):
        return "vertical-rl"
    return None

def ass_color_to_css(value: Any) -> str | None:
    raw = str(value or "").strip()
    match = re.search(r"&H([0-9A-Fa-f]{6,8})&?", raw)
    if match:
        code = match.group(1).zfill(8)[-6:]
        bb, gg, rr = code[0:2], code[2:4], code[4:6]
        return f"#{rr}{gg}{bb}"
    if raw.isdigit():
        number = int(raw)
        rr = number & 0xFF
        gg = (number >> 8) & 0xFF
        bb = (number >> 16) & 0xFF
        return f"#{rr:02x}{gg:02x}{bb:02x}"
    return None

def ass_bool(value: Any) -> bool | None:
    raw = str(value or "").strip()
    if raw in {"", "0"}:
        return False
    if raw in {"1", "-1"}:
        return True
    return None

def ass_style_settings(style: dict[str, Any], play_res_y: float | None = None) -> dict[str, Any]:
    settings = ass_alignment_settings(style.get("alignment", 2))
    try:
        font_size = float(str(style.get("fontsize") or "").strip())
    except ValueError:
        font_size = 0
    if font_size > 0:
        baseline = max(18, min(42, (play_res_y or 576) / 24))
        settings["size"] = font_size / baseline * 100
    color = ass_color_to_css(style.get("primarycolour") or style.get("primarycolor"))
    if color:
        settings["color"] = color
    if style.get("fontname"):
        font_name = str(style.get("fontname")).strip()
        settings["font"] = font_name.lstrip("@")
        if ass_font_is_vertical(font_name):
            settings["writing"] = "vertical-rl"
    bold = ass_bool(style.get("bold"))
    italic = ass_bool(style.get("italic"))
    if bold is not None:
        settings["bold"] = bold
    if italic is not None:
        settings["italic"] = italic
    return settings

def ass_inline_style_settings(value: str, play_res_x: float | None = None, play_res_y: float | None = None) -> dict[str, Any]:
    raw = value or ""
    settings: dict[str, Any] = {}
    alignment = ass_inline_alignment(raw)
    if alignment:
        settings.update(ass_alignment_settings(alignment))
    pos_match = re.search(r"\\pos\s*\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)", raw)
    if not pos_match:
        pos_match = re.search(r"\\move\s*\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,", raw)
    if pos_match and play_res_x and play_res_y:
        try:
            x = float(pos_match.group(1))
            y = float(pos_match.group(2))
            position = x / play_res_x * 100
            line = y / play_res_y * 100
            settings["position"] = position
            region = "top" if line <= 35 else "bottom" if line >= 65 else "middle"
            settings["line"] = max(2, line - 5) if region == "top" else min(96, line + 2) if region == "bottom" else line
            settings["region"] = region
        except ValueError:
            pass
    fs_match = re.search(r"\\fs\s*([0-9.]+)", raw)
    if fs_match:
        try:
            font_size = float(fs_match.group(1))
            baseline = max(18, min(42, (play_res_y or 576) / 24))
            settings["size"] = font_size / baseline * 100
        except ValueError:
            pass
    fn_match = re.search(r"\\fn\s*([^\\}]+)", raw)
    if fn_match:
        font_name = fn_match.group(1).strip()
        settings["font"] = font_name.lstrip("@")
    writing = ass_inline_writing_mode(raw)
    if writing:
        settings["writing"] = writing
    color_match = re.search(r"\\(?:1?c)\s*&H([0-9A-Fa-f]{6,8})&?", raw)
    if color_match:
        settings["color"] = ass_color_to_css(f"&H{color_match.group(1)}")
    bold_match = re.search(r"\\b\s*(-?1|0)\b", raw)
    italic_match = re.search(r"\\i\s*(-?1|0)\b", raw)
    if bold_match:
        settings["bold"] = bold_match.group(1) != "0"
    if italic_match:
        settings["italic"] = italic_match.group(1) != "0"
    return settings

def clean_ass_text(value: str) -> str:
    raw = value or ""
    if re.search(r"\{[^}]*\\p[1-9]", raw):
        return ""
    text = raw.replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ")
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"\\[A-Za-z]+\d*", "", text)
    text = re.sub(r"</?[^>]+>", "", text)
    return html.unescape(text).strip()

def decode_subtitle_text(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "gb18030", "big5", "shift_jis", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")

def read_subtitle_text(path: Path) -> str:
    return decode_subtitle_text(path.read_bytes())


def subtitle_public_id(path: Path) -> str:
    return subtitle_resolved_path_id(path.resolve())


def subtitle_resolved_path_id(path: Path) -> str:
    return hashlib.sha256(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:24]


# 内封/外挂 SRT 常保留从 ASS 转换来的行内覆写块(Netflix WEB-DL 的 {\an8} 注释/
# 歌词轨是生产样例): WebVTT cue 文本没有这种语法, 原样输出会把标记当字幕显示,
# 同时丢掉 ASS 的排位意图(顶部注释被压回底部)。首个 \anN 是唯一的 cue 级排位
# 信号, 其余覆写块都是排版标记, 不属于字幕文本。
_ASS_INLINE_BLOCK = re.compile(r"\{[^{}]*\}")
_ASS_INLINE_ALIGNMENT = re.compile(r"\\an([1-9])")


def strip_inline_ass_markup(text: str) -> tuple[str, int | None]:
    """Return (cue text without ASS override blocks, first inline \\anN alignment)."""
    if re.search(r"\{[^}]*\\p[1-9]", text):
        # 矢量绘图(\\p1)块剥离后会留下路径坐标, 只能整条 cue 丢弃。
        return "", None
    alignment: int | None = None
    for block in _ASS_INLINE_BLOCK.findall(text):
        if alignment is None:
            match = _ASS_INLINE_ALIGNMENT.search(block)
            if match:
                alignment = int(match.group(1))
    cleaned = _ASS_INLINE_BLOCK.sub("", text)
    if "\\" in cleaned:
        cleaned = cleaned.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return cleaned.strip(), alignment


def srt_to_vtt(text: str) -> str:
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("\ufeff", "").strip())
    cues: list[str] = ["WEBVTT", ""]
    for block in blocks:
        lines = [line.rstrip("\ufeff") for line in re.split(r"\r?\n", block.strip()) if line.strip()]
        if not lines:
            continue
        if re.fullmatch(r"\d+", lines[0].strip()):
            lines = lines[1:]
        if not lines or "-->" not in lines[0]:
            continue
        times = re.split(r"\s+-->\s+", lines[0], maxsplit=1)
        if len(times) != 2:
            continue
        # 畸形手编/OCR 字幕会出现空时间轴侧(" --> 00:00:01,000" 或尾随空格):
        # 空侧 split() 为 [], 直接 [0] 曾抛 IndexError 穿透播放/上传校验链路。
        start_parts = times[0].split()
        end_parts = times[1].split()
        if not start_parts or not end_parts:
            continue
        start = parse_subtitle_time(start_parts[0])
        end = parse_subtitle_time(end_parts[0])
        if start is None or end is None or end <= start:
            continue
        body, alignment = strip_inline_ass_markup("\n".join(lines[1:]).strip())
        if not body:
            continue
        settings = subtitle_vtt_settings(**ass_alignment_settings(alignment)) if alignment else ""
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}{settings}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def sbv_to_vtt(text: str) -> str:
    blocks = re.split(r"\r?\n\s*\r?\n", text.replace("\ufeff", "").strip())
    cues: list[str] = ["WEBVTT", ""]
    for block in blocks:
        lines = [line.rstrip() for line in re.split(r"\r?\n", block.strip()) if line.strip()]
        if not lines or "," not in lines[0]:
            continue
        start_text, end_text = [item.strip() for item in lines[0].split(",", 1)]
        start = parse_subtitle_time(start_text)
        end = parse_subtitle_time(end_text)
        body = "\n".join(lines[1:]).strip()
        if start is None or end is None or end <= start or not body:
            continue
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def microdvd_to_vtt(text: str, fps: float = 23.976) -> str:
    cues: list[str] = ["WEBVTT", ""]
    detected_fps = fps
    lines = re.split(r"\r?\n", text.replace("\ufeff", ""))
    for line in lines:
        match = re.match(r"\{(\d+)\}\{(\d+)\}(.*)", line.strip())
        if not match:
            continue
        start_frame = int(match.group(1))
        end_frame = int(match.group(2))
        body = match.group(3).strip()
        if start_frame == 1 and end_frame == 1:
            try:
                maybe_fps = float(body)
                if 1 <= maybe_fps <= 120:
                    detected_fps = maybe_fps
                    continue
            except ValueError:
                pass
        if end_frame <= start_frame:
            continue
        body = html.unescape(body.replace("|", "\n")).strip()
        if not body:
            continue
        start = start_frame / detected_fps
        end = end_frame / detected_fps
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def mpl2_to_vtt(text: str) -> str:
    cues: list[str] = ["WEBVTT", ""]
    for line in re.split(r"\r?\n", text.replace("\ufeff", "")):
        match = re.match(r"\[(\d+)\]\[(\d+)\](.*)", line.strip())
        if not match:
            continue
        start = int(match.group(1)) / 10
        end = int(match.group(2)) / 10
        body = html.unescape(match.group(3).replace("|", "\n")).strip()
        if end <= start or not body:
            continue
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def lrc_to_vtt(text: str) -> str:
    entries: list[tuple[float, str]] = []
    for line in re.split(r"\r?\n", text.replace("\ufeff", "")):
        matches = list(re.finditer(r"\[(\d{1,2}):(\d{1,2})(?:\.(\d{1,3}))?\]", line))
        if not matches:
            continue
        body = re.sub(r"\[[^\]]+\]", "", line).strip()
        if not body:
            continue
        for match in matches:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            millis = int((match.group(3) or "0").ljust(3, "0")[:3])
            entries.append((minutes * 60 + seconds + millis / 1000, body))
    entries.sort(key=lambda item: item[0])
    cues: list[str] = ["WEBVTT", ""]
    for index, (start, body) in enumerate(entries):
        end = entries[index + 1][0] if index + 1 < len(entries) else start + 4
        if end <= start:
            end = start + 2
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def sami_to_vtt(text: str) -> str:
    source = text.replace("\ufeff", "")
    syncs = list(re.finditer(r"(?is)<sync\b[^>]*\bstart\s*=\s*['\"]?(\d+)['\"]?[^>]*>(.*?)(?=<sync\b|</body>|</sami>|$)", source))
    cues: list[str] = ["WEBVTT", ""]
    for index, match in enumerate(syncs):
        start = int(match.group(1)) / 1000
        end = int(syncs[index + 1].group(1)) / 1000 if index + 1 < len(syncs) else start + 4
        body_html = match.group(2)
        body_html = re.sub(r"(?i)<br\s*/?>", "\n", body_html)
        body_html = re.sub(r"(?is)<style\b.*?</style>", "", body_html)
        body = html.unescape(re.sub(r"(?is)<[^>]+>", "", body_html)).strip()
        body = re.sub(r"\n\s*\n+", "\n", body)
        if end <= start or not body or body.lower() in {"&nbsp;", "nbsp;"}:
            continue
        cues.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def ttml_to_vtt(text: str) -> str:
    try:
        root = parse_untrusted_xml(text)
    except ET.ParseError as exc:
        raise ValueError("invalid TTML subtitle") from exc

    def local_name(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    def ttml_time(value: str) -> float | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        parsed = parse_subtitle_time(raw)
        if parsed is not None:
            return parsed
        match = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m|h)", raw)
        if not match:
            return None
        number = float(match.group(1))
        unit = match.group(2)
        return number / 1000 if unit == "ms" else number * {"s": 1, "m": 60, "h": 3600}[unit]

    cues: list[str] = ["WEBVTT", ""]
    for node in root.iter():
        if local_name(node.tag) != "p":
            continue
        begin = ttml_time(node.attrib.get("begin", ""))
        end = ttml_time(node.attrib.get("end", ""))
        dur = ttml_time(node.attrib.get("dur", ""))
        if end is None and begin is not None and dur is not None:
            end = begin + dur
        body = html.unescape("".join(node.itertext())).strip()
        body = re.sub(r"\s*\n\s*", "\n", body)
        if begin is None or end is None or end <= begin or not body:
            continue
        cues.append(f"{format_vtt_time(begin)} --> {format_vtt_time(end)}")
        cues.append(body)
        cues.append("")
    return "\n".join(cues).rstrip() + "\n"

def _ass_vertical_anchor(
    style_row: dict[str, Any],
    subtitle_text: str,
    play_res_y: float | None,
    fallback_line: float,
) -> float:
    """估算 ASS 单条对白在画面中的纵向比例(0=顶, 1=底), 仅用于同时间双语行上下排序。"""
    res_y = play_res_y if play_res_y and play_res_y > 0 else 1080.0
    pos_match = re.search(r"\\(?:pos|move)\s*\(\s*[-\d.]+\s*,\s*([-\d.]+)", subtitle_text or "")
    if pos_match:
        try:
            return float(pos_match.group(1)) / res_y
        except ValueError:
            pass
    try:
        margin_v = float(str(style_row.get("marginv") or "").strip())
    except ValueError:
        margin_v = -1.0
    if margin_v >= 0:
        inline_an = ass_inline_alignment(subtitle_text or "")
        try:
            alignment = inline_an or int(str(style_row.get("alignment") or "2").strip())
        except ValueError:
            alignment = 2
        if alignment in {7, 8, 9}:
            return margin_v / res_y
        if alignment in {4, 5, 6}:
            return 0.5
        return max(0.0, 1.0 - margin_v / res_y)
    return fallback_line / 100.0


_AI_SONG_VTT_CLASSES: dict[str, tuple[str, str]] = {
    "OP_CN": ("ani-op", "ani-op-zh"),
    "OP_JP": ("ani-op", "ani-op-src"),
    "ED_CN": ("ani-ed", "ani-ed-zh"),
    "ED_JP": ("ani-ed", "ani-ed-src"),
    "LYRIC_CN": ("ani-lyric", "ani-lyric-zh"),
    "LYRIC_JP": ("ani-lyric", "ani-lyric-src"),
}

_AI_TRACK_META: dict[str, tuple[str, str]] = {
    "OP_CN": ("op", "primary"),
    "OP_JP": ("op", "primary"),
    "ED_CN": ("ed", "primary"),
    "ED_JP": ("ed", "primary"),
    "LYRIC_CN": ("lyric", "primary"),
    "LYRIC_JP": ("lyric", "primary"),
    "CN": ("dialogue", "primary"),
    "JP": ("dialogue", "primary"),
    "CN_ALT": ("dialogue", "alt"),
    "JP_ALT": ("dialogue", "alt"),
    "CN_ALT2": ("dialogue", "alt2"),
    "JP_ALT2": ("dialogue", "alt2"),
    "AMBIENT_CN": ("ambient", "ambient"),
    "AMBIENT_JP": ("ambient", "ambient"),
}


def ass_to_vtt(text: str, *, style_prefs: Any | None = None) -> str:
    from ..aisubs.subtitle_output import is_dynamic_ai_ass, restyle_ai_ass

    dynamic_ai = is_dynamic_ai_ass(text)
    apply_dynamic_vtt = dynamic_ai and isinstance(style_prefs, dict) and bool(style_prefs)
    if apply_dynamic_vtt and isinstance(style_prefs, dict):
        resolved_font = str(style_prefs.get("_resolved_font_family") or "").strip() or None
        text = restyle_ai_ass(
            text,
            style_prefs,
            font_family=resolved_font,
            source_font_family=resolved_font,
        )
    raw_cues: list[dict[str, Any]] = []
    fields: list[str] = []
    style_fields: list[str] = []
    styles: dict[str, dict[str, Any]] = {}
    play_res_x: float | None = None
    play_res_y: float | None = None
    in_events = False
    in_styles = False
    seq = 0
    for raw_line in re.split(r"\r?\n", text.replace("\ufeff", "")):
        line = raw_line.strip()
        lower = line.lower()
        if lower.startswith("playresx:"):
            try:  # noqa: SIM105 — preserve captured rule
                play_res_x = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if lower.startswith("playresy:"):
            try:  # noqa: SIM105 — preserve captured rule
                play_res_y = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if lower in {"[v4+ styles]", "[v4 styles]"}:
            in_styles = True
            in_events = False
            continue
        if lower == "[events]":
            in_events = True
            in_styles = False
            continue
        if line.startswith("[") and lower not in {"[events]", "[v4+ styles]", "[v4 styles]"}:
            in_events = False
            in_styles = False
        if in_styles:
            if lower.startswith("format:"):
                style_fields = [item.strip().lower() for item in line.split(":", 1)[1].split(",")]
                continue
            if lower.startswith("style:"):
                value = line.split(":", 1)[1].lstrip()
                parts = value.split(",", max(len(style_fields) - 1, 1))
                if style_fields and len(parts) >= len(style_fields):
                    by_name = {name: parts[index] for index, name in enumerate(style_fields)}
                    style_name = (by_name.get("name") or "").strip()
                    if style_name:
                        styles[style_name] = by_name
                continue
        if not in_events:
            continue
        if lower.startswith("format:"):
            fields = [item.strip().lower() for item in line.split(":", 1)[1].split(",")]
            continue
        if not lower.startswith("dialogue:"):
            continue
        value = line.split(":", 1)[1].lstrip()
        parts = value.split(",", len(fields) - 1) if fields else value.split(",", 9)
        if fields and len(parts) >= len(fields):
            by_name = {name: parts[index] for index, name in enumerate(fields)}
            start_text = by_name.get("start")
            end_text = by_name.get("end")
            style_text = by_name.get("style") or ""
            subtitle_text = by_name.get("text") or parts[-1]
        else:
            parts = value.split(",", 9)
            if len(parts) < 10:
                continue
            start_text, end_text, style_text, subtitle_text = parts[1], parts[2], parts[3], parts[9]
        start = parse_subtitle_time(start_text or "")
        end = parse_subtitle_time(end_text or "")
        clean_style = (style_text or "").strip()
        style_row = styles.get(clean_style, {})
        settings_data = ass_style_settings(style_row, play_res_y)
        if not settings_data:
            settings_data = ass_alignment_settings(2)
        settings_data.update(ass_inline_style_settings(subtitle_text or "", play_res_x, play_res_y))
        settings = subtitle_vtt_settings(**settings_data)
        track_meta = _AI_TRACK_META.get(clean_style) if dynamic_ai else None
        song_classes = _AI_SONG_VTT_CLASSES.get(clean_style) if apply_dynamic_vtt else None
        if track_meta is not None:
            track_kind, speaker_kind = track_meta
            extra_tokens = [f"x-track:{track_kind}"]
            if track_kind in {"op", "ed", "lyric"}:
                extra_tokens.append("x-role:song")
            if speaker_kind != "primary":
                extra_tokens.append(f"x-speaker:{speaker_kind}")
            joined_extra = " ".join(extra_tokens)
            settings = f"{settings} {joined_extra}" if settings else f" {joined_extra}"
        body = clean_ass_text(subtitle_text or "")
        if start is None or end is None or end <= start or not body:
            continue
        if song_classes is not None:
            role_cls, line_cls = song_classes
            is_italic_style = str(style_row.get("italic") or "0").strip() not in {"", "0", "false", "False"}
            inner = f"<c.{role_cls}.{line_cls}>{body}</c>"
            body = f"<i>{inner}</i>" if is_italic_style else inner
        y_anchor = _ass_vertical_anchor(
            style_row, subtitle_text or "", play_res_y, float(settings_data.get("line") or 92.0),
        )
        seq += 1
        raw_cues.append({
            "start": start,
            "end": end,
            "settings": settings,
            "body": body,
            "y_anchor": y_anchor,
            "seq": seq,
            "merge_key": (
                round(start, 3),
                round(end, 3),
                str(settings_data.get("region") or "bottom"),
                round(float(settings_data.get("position") or 50.0), 1),
                str(settings_data.get("align") or "center"),
                str(settings_data.get("writing") or ""),
                track_meta if track_meta is not None else "",
            ),
        })

    # 将完全同时间、同水平区域的双语/多语言 ASS 行(如 CN + JP、OP_CN + OP_JP)
    # 按画面从上到下的真实纵坐标合并为单条多行 WebVTT cue, 从根本上杜绝多语言叠字。
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for item in raw_cues:
        grouped.setdefault(item["merge_key"], []).append(item)

    cues: list[tuple[float, float, int, str, str]] = []
    for members in grouped.values():
        if len(members) == 1:
            one = members[0]
            cues.append((one["start"], one["end"], one["seq"], one["settings"], one["body"]))
            continue
        ordered = sorted(members, key=lambda item: (item["y_anchor"], item["seq"]))
        lines_out: list[str] = []
        for entry in ordered:
            if not lines_out or lines_out[-1] != entry["body"]:
                lines_out.append(entry["body"])
        primary = ordered[0]
        cues.append((primary["start"], primary["end"], primary["seq"], primary["settings"], "\n".join(lines_out)))

    output = ["WEBVTT", ""]
    for start, end, _seq, settings, body in sorted(cues, key=lambda item: (item[0], item[1], item[2])):
        output.append(f"{format_vtt_time(start)} --> {format_vtt_time(end)}{settings}")
        output.append(body)
        output.append("")
    return "\n".join(output).rstrip() + "\n"

def subtitle_data_to_vtt(data: bytes, suffix: str, *, style_prefs: Any | None = None) -> str:
    suffix = suffix.lower()
    text = decode_subtitle_text(data)
    if suffix == ".vtt":
        cleaned = text.replace("\ufeff", "").strip()
        return (cleaned if cleaned.upper().startswith("WEBVTT") else "WEBVTT\n\n" + cleaned) + "\n"
    if suffix == ".srt":
        return srt_to_vtt(text)
    if suffix == ".sbv":
        return sbv_to_vtt(text)
    if suffix in {".ass", ".ssa"}:
        return ass_to_vtt(text, style_prefs=style_prefs)
    if suffix in {".smi", ".sami"}:
        return sami_to_vtt(text)
    if suffix == ".sub":
        return microdvd_to_vtt(text)
    if suffix == ".mpl2":
        return mpl2_to_vtt(text)
    if suffix == ".lrc":
        return lrc_to_vtt(text)
    if suffix in {".ttml", ".dfxp"}:
        return ttml_to_vtt(text)
    raise ValueError("unsupported subtitle format")

def subtitle_file_to_vtt(path: Path) -> str:
    return subtitle_data_to_vtt(path.read_bytes(), path.suffix)


# 字幕归档解压上限: 32MB 输入可声明极高压缩比(gzip/zip 炸弹), 无上限解压
# 会把任意量数据读入内存(安全审查 2026-11-05 P2; 与下载 32MB 上限对齐)。
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024


def _read_bounded_archive_member(archive: zipfile.ZipFile, name: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with archive.open(name) as member:
        while True:
            chunk = member.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("subtitle archive member exceeds safe size limit")
            chunks.append(chunk)
    return b"".join(chunks)


def extract_subtitle_archive(data: bytes, fallback_name: str) -> tuple[str, bytes]:
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gunzipper:
            inflated = gunzipper.read(MAX_ARCHIVE_BYTES + 1)
        if len(inflated) > MAX_ARCHIVE_BYTES:
            raise ValueError("subtitle archive exceeds safe size limit")
        data = inflated
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [
                item
                for item in archive.namelist()
                if not item.endswith("/") and Path(item).suffix.lower() in SUB_EXTENSIONS
            ]
            if not names:
                raise ValueError("downloaded archive contains no supported subtitle file")
            names.sort(key=lambda item: (0 if "zh" in item.lower() or "ch" in item.lower() else 1, len(item)))
            name = safe_basename(names[0])
            return name, _read_bounded_archive_member(archive, names[0])
    suffix = Path(fallback_name).suffix.lower()
    if suffix not in SUB_EXTENSIONS:
        fallback_name = f"{Path(fallback_name).stem or 'opensubtitles'}.srt"
    return safe_basename(fallback_name), data
