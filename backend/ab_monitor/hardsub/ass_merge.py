"""把画面翻译结果写成定位 ASS 事件, 并入自动翻译的外挂字幕文件。

设计变更 (用户指令 2026-11-21): 画面翻译不再产出第二个完整视频文件——
检测/识别/翻译照常执行, 但"逐帧替换与编码"改为生成带背景块的定位 ASS
事件, 原子并入 `[aniplayer生成]{stem}.chs&jpn.ass`。播放时由字幕渲染器
在原画面上盖半透明底块并显示中文译文, 原片永不复制。

- 合并幂等: 块以 `; aniplayer-hardsub <cache_key>` 标记, 重跑先移除旧块
- 外挂文件缺失时按视频分辨率新建最小合法 ASS (硬翻样式齐备, 可独立播放)
- 坐标基于外挂文件的 PlayResX/Y (缺省回退视频尺寸)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..playback.subtitle_rules import generated_subtitle_names
from .tracking import TextTrack

BLOCK_OPEN = "; aniplayer-hardsub"
_BLOCK_END = "; aniplayer-hardsub-end"
_EVENT_FORMAT = ("Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
                 "MarginV, Effect, Text")
_STYLE_FORMAT = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                 "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
                 "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                 "Alignment, MarginL, MarginR, MarginV, Encoding")
_HS_STYLES = (
    "Style: HSBox,Arial,40,&H00000000,&H000000FF,&H00000000,&H2B101418,"
    "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
    "Style: HSText,思源黑体 CN Medium,44,&H00FFFFFF,&H000000FF,&H00101018,"
    "&H00000000,1,0,0,0,100,100,0,0,1,2,0,5,0,0,0,1",
)


@dataclass(frozen=True, slots=True)
class OverlayEvent:
    """一条画面译文: 覆盖底块 + 中文文本, 时间为整片秒, 坐标为 PlayRes 像素。"""

    start: float
    end: float
    left: int
    top: int
    width: int
    height: int
    text: str


def external_ass_name(source_filename: str) -> str:
    """画面译文并入 AI 字幕外挂文件; 无外挂时也用同一命名便于播放拾取。"""
    return generated_subtitle_names(Path(source_filename))[0]


def overlay_events(tracks: list[TextTrack], translations: dict[str, str],
                   *, fps: float, play_width: int, play_height: int,
                   video_width: int, video_height: int) -> list[OverlayEvent]:
    """轨道翻译 -> 定位事件; 框坐标从视频像素缩放到外挂 PlayRes 坐标。"""
    scale_x = play_width / max(1, video_width)
    scale_y = play_height / max(1, video_height)
    events: list[OverlayEvent] = []
    for track in tracks:
        text = translations.get(track.translation_key)
        if not text or not track.boxes:
            continue
        start = min(track.boxes) / max(1.0, fps)
        end = (max(track.boxes) + 1) / max(1.0, fps)
        points = track.reference_box.points
        left = max(0, int(points[:, 0].min() * scale_x))
        top = max(0, int(points[:, 1].min() * scale_y))
        width = max(1, int((points[:, 0].max() - points[:, 0].min()) * scale_x))
        height = max(1, int((points[:, 1].max() - points[:, 1].min()) * scale_y))
        # LLM 译文可能含 {/}(override 标签定界符): 直接拼接会被 libass 当
        # override 解析(最坏注入 {\p1} 矢量绘图拖垮全部观众渲染)。半角花括号
        # 一律转全角(保字形语义), 换行仍转 \N(2026-11-30 审查 HS-1)。
        # 反斜杠同样转全角: 花括号已中性化后残余面是裸 \N/\n/\h(如 Windows
        # 路径 C:\new 会被解释成换行), 必须先于换行转换处理(2026-12-03 审查 HS-1 残余)。
        safe_text = (text.replace("\\", "＼")
                     .replace("{", "｛").replace("}", "｝")
                     .replace("\r\n", "\n"))
        safe_text = re.sub(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", lambda _: "\\N", safe_text)
        events.append(OverlayEvent(start, end, left, top, width, height, safe_text))
    return events


def has_overlay(document: str, *cache_keys: str) -> bool:
    """Only complete pairs identify a previous publication."""
    try:
        _, body, _ = _split_existing(document, fallback_width=1, fallback_height=1)
        _, keys = _without_block(body)
    except ValueError:
        return False
    return any(key[:16] in keys for key in cache_keys)


def external_ass_has_block(external_path: Path, cache_key: str) -> bool:
    from .sidecar import read_sidecar

    return has_overlay(read_sidecar(external_path).text, cache_key)


def merge_into_external_ass(external_path: Path, *, cache_key: str,
                            events: list[OverlayEvent],
                            fallback_width: int, fallback_height: int) -> None:
    """Version-checked publication for standalone callers."""
    from .sidecar import read_sidecar

    current = read_sidecar(external_path)
    text = merged_ass_text(current.text, cache_key=cache_key, events=events,
                           fallback_width=fallback_width, fallback_height=fallback_height)
    current.publish(text)


def merged_ass_text(existing: str, *, cache_key: str, events: list[OverlayEvent],
                    fallback_width: int, fallback_height: int) -> str:
    header, body, following = _split_existing(existing, fallback_width=fallback_width, fallback_height=fallback_height)
    play_x, play_y = _play_res(header) or (max(1, fallback_width), max(1, fallback_height))
    scaled = _rescale(events, play_x / max(1, fallback_width), play_y / max(1, fallback_height))
    cleaned, _ = _without_block(body)
    styles = next((i for i, line in enumerate(header) if line.strip().lower() == "[v4+ styles]"), None)
    if styles is None:
        styles = len(header)
        header.extend(["[V4+ Styles]", _STYLE_FORMAT])
    end = next((i for i in range(styles + 1, len(header)) if _section(header[i])), len(header))
    defined = {line.split(",", 1)[0].strip().casefold() for line in header[styles + 1:end]}
    missing = [line for line in _HS_STYLES if line.split(",", 1)[0].casefold() not in defined]
    header[end:end] = missing
    lines = [*header, "[Events]", _EVENT_FORMAT, *cleaned, *_block_body(cache_key, scaled), *following]
    return "\n".join(lines) + "\n"


def _block_body(cache_key: str, events: list[OverlayEvent]) -> list[str]:
    lines = [f"{BLOCK_OPEN} {cache_key[:16]}"]
    for event in events:
        lines.append(_dialogue(0, event.start, event.end, "HSBox", _box_text(event)))
        lines.append(_dialogue(1, event.start, event.end, "HSText", _text_override(event)))
    lines.append(f"{_BLOCK_END} {cache_key[:16]}")
    return lines


def _rescale(events: list[OverlayEvent], scale_x: float, scale_y: float) -> list[OverlayEvent]:
    if scale_x == 1.0 and scale_y == 1.0:
        return events
    out: list[OverlayEvent] = []
    for event in events:
        out.append(OverlayEvent(event.start, event.end,
                                int(event.left * scale_x), int(event.top * scale_y),
                                max(1, int(event.width * scale_x)), max(1, int(event.height * scale_y)),
                                event.text))
    return out


def _without_block(event_lines: list[str]) -> tuple[list[str], set[str]]:
    cleaned: list[str] = []
    keys: set[str] = set()
    pending: str | None = None
    for line in event_lines:
        stripped = line.strip()
        marker = re.fullmatch(r";\s*aniplayer-hardsub(-end)?\s+(\S+)", stripped)
        if marker:
            if marker[1]:
                if pending is None or pending != marker[2]:
                    raise ValueError("画面翻译结束标记不匹配，原字幕未修改")
                keys.add(pending)
                pending = None
            elif pending is None:
                pending = marker[2]
            else:
                raise ValueError("画面翻译标记重叠，原字幕未修改")
            continue
        # Never discard ordinary dialogue or comments even if an editor
        # inserted them inside an overlay block.
        if pending is not None and stripped.lower().startswith("dialogue:"):
            columns = stripped.split(",", 4)
            if len(columns) >= 4 and columns[3].strip() in {"HSBox", "HSText"}:
                continue
        cleaned.append(line)
    if pending is not None:
        raise ValueError("画面翻译标记不完整，原字幕未修改")
    return cleaned, keys


def _section(line: str) -> bool:
    return bool(re.fullmatch(r"\[[^\]]+\]", line.strip()))


def _split_existing(existing: str, *, fallback_width: int, fallback_height: int) -> tuple[list[str], list[str], list[str]]:
    if not existing.strip():
        return [
            "[Script Info]",
            "; Generated by AniPlayer hardsub overlay",
            "ScriptType: v4.00+",
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            f"PlayResX: {fallback_width}",
            f"PlayResY: {fallback_height}",
            "YCbCr Matrix: TV.709",
            "",
            "[V4+ Styles]",
            _STYLE_FORMAT,
        ], [], []
    header: list[str] = []
    events: list[str] = []
    following: list[str] = []
    section = header
    for raw in existing.splitlines():
        # Previous exports could contain repeated Format prefixes and Events
        # sections. Collapse the declarations, never the dialogue rows.
        line = re.sub(r"^(\s*Format:\s*)(?:Format:\s*)+", r"\1", raw, flags=re.IGNORECASE)
        if line.strip().lower() == "[events]":
            section = events
            continue
        if section is events:
            if _section(line):
                section = following
            elif line.strip().lower().startswith("format:"):
                fields = [part.strip().lower() for part in line.split(":", 1)[1].split(",")]
                if len(fields) != 10 or fields[3] != "style" or fields[-1] != "text":
                    raise ValueError("暂不支持该字幕的事件格式，原字幕未修改")
                continue
        section.append(line)
    return header, events, following


def _play_res(header: list[str]) -> tuple[int, int] | None:
    x = y = None
    for line in header:
        match = re.match(r"PlayResX:\s*(\d+)", line.strip())
        if match:
            x = int(match.group(1))
        match = re.match(r"PlayResY:\s*(\d+)", line.strip())
        if match:
            y = int(match.group(1))
    return (x, y) if x and y else None


def _dialogue(layer: int, start: float, end: float, style: str, text: str) -> str:
    from ..aisubs.subtitle_output import format_ass_time

    return (f"Dialogue: {layer},{format_ass_time(start)},{format_ass_time(end)},"
            f"{style},,0,0,0,,{text}")


def _box_text(event: OverlayEvent) -> str:
    return ("{\\an7\\pos(" + str(event.left) + "," + str(event.top) + ")}"
            "{\\p1}m 0 0 l " + str(event.width) + " 0 "
            + str(event.width) + " " + str(event.height) + " 0 "
            + str(event.height) + "{\\p0}")


def _text_override(event: OverlayEvent) -> str:
    cx = event.left + event.width // 2
    cy = event.top + event.height // 2
    return "{\\an5\\pos(" + str(cx) + "," + str(cy) + ")}" + event.text
