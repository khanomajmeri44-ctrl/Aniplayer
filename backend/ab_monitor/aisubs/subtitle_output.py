"""ASS/SRT 输出: 影院级字幕组美化双语 ASS 为主格式, SRT 为兼容格式。

PlayRes 1920x1080 / ScaledBorderAndShadow / WrapStyle 2 / TV.709:
- 主对白 (CN / JP): 中文 66px 纯白 + 暖炭黑描边(2.8) + 柔和投影(1.4) + \\blur0.6;
  原文 48px 浅珠白 + 描边(2.2) + 柔和投影(1.1) + \\blur0.5, 形成清晰的主次阅读层级。
  中文行沿用 \\pos(960,1012) 硬定位绕过 libass 碰撞检测, 保证与 JP 行距稳定。
- 多人同时说话 (overlap_id):
  * 主对话按说话人槽位自动区分柔和配色: 说话人 1 用 CN/JP(纯白), 说话人 2 用
    CN_ALT/JP_ALT(浅冰青 #D8F3FF + 深蓝灰描边), 说话人 3 用 CN_ALT2/JP_ALT2(浅暖杏
    #FFEBD6 + 深棕灰描边), 一眼区分谁在说话而不刺眼;
  * 两人短文本(<=14字)底部两列并排(x=480/1440), 长文本或三人以上缩字号全宽堆叠。
- 次要声源 (AMBIENT_CN / AMBIENT_JP): 顶部柔和银白小号双语, 不抢主对白视线。
- OP / ED / 插入曲特殊样式:
  * OP_CN / OP_JP: 顶部高亮暖珠白 + 晴空宝蓝描边(#1E528A) + 宽字距 + 日文斜体 + 柔和淡入淡出 \\fad(200,240)\\blur0.8;
  * ED_CN / ED_JP: 顶部柔光象牙粉白 + 暮色紫梅描边(#6B3658) + 舒缓字距 + 日文斜体 + 舒缓淡入淡出 \\fad(260,320)\\blur0.9;
  * LYRIC_CN / LYRIC_JP: 顶部柔白 + 碧青描边(#286B5C) + 日文斜体 + \\fad(220,260)\\blur0.8。
  歌曲行统一置顶(\\an8), 与底部角色对白天然分层互不遮挡。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..rules.fonts import DEFAULT_FONT_FAMILY
from .oped import ROLE_ED, ROLE_LYRIC, ROLE_OP, SONG_ROLES

PLAY_RES_X = 1920
PLAY_RES_Y = 1080
DYNAMIC_AI_ASS_MARKER = "; AniPlayer-AI-Subtitle-Style-Version: 2"

VALID_SONG_POSITIONS = frozenset({
    "top",
    "top-left",
    "top-right",
    "left-vertical",
    "right",
    "right-vertical",
    "bottom",
})

_VERTICAL_PUNCT_MAP = str.maketrans({
    "（": "︵",
    "）": "︶",
    "(": "︵",
    ")": "︶",
    "「": "﹁",
    "」": "﹂",
    "『": "﹃",
    "』": "﹄",
    "《": "︽",
    "》": "︾",
    "〈": "︿",
    "〉": "﹀",
    "【": "︻",
    "】": "︼",
    "—": "︱",
    "―": "︱",
    "－": "︱",
    "…": "⋮",
    "⋯": "⋮",
    "~": "⌇",
    "～": "⌇",
})

# 多人重叠台词布局: 主要对话短文本两列并排、长文本缩字堆叠; 次要声源顶部单排。
LAYOUT_DIALOGUE = "dialogue"    # 剧情主要对话 -> 底部双排(并排/堆叠)
LAYOUT_AMBIENT = "ambient"      # 次要声源 -> 顶部单排
LAYOUT_VALUES = (LAYOUT_DIALOGUE, LAYOUT_AMBIENT)

# 主对白定位(PlayRes 1920x1080): CN 行框底 1002(留足 16px 视觉间距, 避免高字形与描边贴到 JP 行), JP MarginV 14 等价 1066。
MAIN_CN_Y = 1002
MAIN_JP_Y = 1066

# 短文本阈值: 66px CN + 2px 字距, 半幅 900px 可舒适容纳 14 字。
OVERLAP_SHORT_CHARS = 14
OVERLAP_COLUMN_X = (480, 1440)
OVERLAP_COLUMN_CN_Y = MAIN_CN_Y
OVERLAP_COLUMN_JP_Y = MAIN_JP_Y

# 堆叠模式: 全宽缩字号(CN \fs50 / JP \fs38), 先开口者在最底, 向上递推。
OVERLAP_STACK_PITCH = 104
OVERLAP_STACK_CN_Y = 1012
OVERLAP_STACK_JP_Y = 1066
OVERLAP_STACK_CN_FONT = 50
OVERLAP_STACK_JP_FONT = 38
OVERLAP_MAX_STACK_SLOTS = 3

# 顶部行(\an8 行框顶锚点, CN 上/JP 下): ambient 与 OP/ED/插入曲。
AMBIENT_TOP_CN_Y = 24
AMBIENT_TOP_JP_Y = 78
AMBIENT_TOP_PITCH = 120

SONG_TOP_CN_Y = 24
SONG_TOP_JP_Y = 82
SONG_TOP_PITCH = 128

_STYLE_SPECS: tuple[tuple[str, str, int, str, str, str, int, int, float, float, float, int, int, int], ...] = (
    # (name, font_slot, size, primary, outline_col, back_col, bold, italic, spacing, outline, shadow, align, margin_lr, margin_v)
    ("CN", "zh", 66, "&H00FFFFFF", "&H00201C18", "&H64141414", 0, 0, 2.0, 2.8, 1.4, 2, 60, 64),
    ("JP", "src", 48, "&H00F2F4F8", "&H00201C18", "&H64141414", 0, 0, 0.5, 2.2, 1.1, 2, 60, 14),
    # 多人同时说话第二/第三说话人柔和配色(ASS 颜色为 &HAABBGGRR)
    ("CN_ALT", "zh", 66, "&H00FFF3D8", "&H00382418", "&H64141414", 0, 0, 2.0, 2.8, 1.3, 2, 60, 64),
    ("JP_ALT", "src", 48, "&H00F5E8CE", "&H00382418", "&H64141414", 0, 0, 0.5, 2.2, 1.0, 2, 60, 14),
    ("CN_ALT2", "zh", 66, "&H00D6EBFF", "&H00182438", "&H64141414", 0, 0, 2.0, 2.8, 1.3, 2, 60, 64),
    ("JP_ALT2", "src", 48, "&H00CCE0F5", "&H00182438", "&H64141414", 0, 0, 0.5, 2.2, 1.0, 2, 60, 14),
    # 次要声源(广播/背景音): 顶部柔和银白
    ("AMBIENT_CN", "zh", 48, "&H00E8EEF5", "&H0026201C", "&H64141414", 0, 0, 1.5, 2.2, 1.0, 8, 60, 24),
    ("AMBIENT_JP", "src", 38, "&H00D4DCE6", "&H0026201C", "&H64141414", 0, 0, 0.5, 1.8, 0.8, 8, 60, 78),
    # OP 片头曲: 暖珠白 + 晴空宝蓝描边(#1E528A -> &H008A521E) + 宽字距 + 日文斜体
    ("OP_CN", "zh", 54, "&H00FFF6EB", "&H008A521E", "&H781A2840", 0, 0, 3.0, 2.6, 1.4, 8, 80, 24),
    ("OP_JP", "src", 40, "&H00FFE6CC", "&H00754318", "&H781A2840", 0, 1, 1.5, 2.0, 1.0, 8, 80, 82),
    # ED 片尾曲: 象牙粉白 + 暮色紫梅描边(#6B3658 -> &H0058366B) + 舒缓宽字距 + 日文斜体
    ("ED_CN", "zh", 52, "&H00F2F6FF", "&H0058366B", "&H7826162E", 0, 0, 3.5, 2.5, 1.4, 8, 80, 26),
    ("ED_JP", "src", 38, "&H00DCE2F2", "&H00482A5A", "&H7826162E", 0, 1, 1.5, 1.9, 1.0, 8, 80, 82),
    # 插入曲: 柔白 + 碧青描边(#286B5C -> &H005C6B28) + 日文斜体
    ("LYRIC_CN", "zh", 52, "&H00F5FFF9", "&H005C6B28", "&H78182E26", 0, 0, 3.0, 2.5, 1.3, 8, 80, 26),
    ("LYRIC_JP", "src", 38, "&H00E0F5EA", "&H00485620", "&H78182E26", 0, 1, 1.5, 1.9, 1.0, 8, 80, 82),
)

_DIALOGUE_STYLE_PAIRS: tuple[tuple[str, str], ...] = (
    ("CN", "JP"),
    ("CN_ALT", "JP_ALT"),
    ("CN_ALT2", "JP_ALT2"),
)

_SONG_STYLE_MAP: dict[str, tuple[str, str, str, str]] = {
    ROLE_OP: ("OP_CN", "OP_JP", "\\fad(200,240)\\blur0.8", "op_style"),
    ROLE_ED: ("ED_CN", "ED_JP", "\\fad(260,320)\\blur0.9", "ed_style"),
    ROLE_LYRIC: ("LYRIC_CN", "LYRIC_JP", "\\fad(220,260)\\blur0.8", "lyric_style"),
}

_SONG_STYLE_NAME_TO_PREF_KEY: dict[str, tuple[str, bool]] = {
    "OP_CN": ("op_style", True),
    "OP_JP": ("op_style", False),
    "ED_CN": ("ed_style", True),
    "ED_JP": ("ed_style", False),
    "LYRIC_CN": ("lyric_style", True),
    "LYRIC_JP": ("lyric_style", False),
}

_HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


def _hex_to_ass_color(value: Any, *, opacity: float = 1.0, fallback: str) -> str:
    raw = str(value or "").strip()
    if not _HEX_COLOR_RE.fullmatch(raw):
        return fallback
    clean = raw.lstrip("#")
    r = int(clean[0:2], 16)
    g = int(clean[2:4], 16)
    b = int(clean[4:6], 16)
    # ASS alpha: 00 = fully opaque, FF = fully transparent.
    alpha = round((1.0 - max(0.0, min(1.0, float(opacity)))) * 255)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _song_pref_for(style_prefs: Mapping[str, Any] | None, pref_key: str) -> Mapping[str, Any] | None:
    if not isinstance(style_prefs, Mapping):
        return None
    section = style_prefs.get(pref_key)
    return section if isinstance(section, Mapping) else None


def _shifted_center_x(offset_x: Any) -> int:
    """根据水平偏移百分比(-40..40)计算 1920 宽画布下的水平锚点 X。"""
    clamped = _clamp_float(offset_x, -40.0, 40.0, 0.0)
    return max(192, min(PLAY_RES_X - 192, round(PLAY_RES_X * (0.5 + clamped / 100.0))))


def _shifted_margins(base_lr: int, offset_x: Any) -> tuple[int, int]:
    """根据水平偏移百分比(-40..40)调整 ASS 左右边距, 使居中字幕中心点按比例平移。"""
    clamped = _clamp_float(offset_x, -40.0, 40.0, 0.0)
    if abs(clamped) < 0.05:
        return base_lr, base_lr
    delta = round((clamped / 100.0) * PLAY_RES_X)
    if delta > 0:
        margin_r = max(16, base_lr)
        margin_l = min(PLAY_RES_X - margin_r - 240, margin_r + 2 * delta)
        return max(16, margin_l), margin_r
    margin_l = max(16, base_lr)
    margin_r = min(PLAY_RES_X - margin_l - 240, margin_l + 2 * abs(delta))
    return margin_l, max(16, margin_r)


def is_dynamic_ai_ass(text: str) -> bool:
    """Return True iff *text* is a v2 AniPlayer AI ASS file supporting per-account dynamic restyling."""
    head = str(text or "")[:1600]
    return DYNAMIC_AI_ASS_MARKER in head


def subtitle_style_fingerprint(style_prefs: Mapping[str, Any] | None, *, font_family: str = "") -> str:
    """Stable short fingerprint for caching per-account restyled ASS outputs."""
    payload = {"style": style_prefs or {}, "font": font_family or ""}
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _normalize_song_position(value: Any) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in VALID_SONG_POSITIONS else "top"


def _to_vertical_ass_text(text: str) -> str:
    """Stack characters vertically with ``\\N`` so every libass font renders crisp upright vertical lyrics."""
    clean = str(text or "").strip().translate(_VERTICAL_PUNCT_MAP)
    if not clean:
        return ""
    tokens: list[str] = []
    ascii_run: list[str] = []
    for ch in clean:
        if ch.isspace():
            if ascii_run:
                tokens.append("".join(ascii_run))
                ascii_run.clear()
            continue
        if ch.isascii() and ch.isalnum():
            ascii_run.append(ch)
            if len(ascii_run) >= 3:
                tokens.append("".join(ascii_run))
                ascii_run.clear()
        else:
            if ascii_run:
                tokens.append("".join(ascii_run))
                ascii_run.clear()
            tokens.append(ch)
    if ascii_run:
        tokens.append("".join(ascii_run))
    return r"\N".join(tokens)


def _song_geometry(
    pref: Mapping[str, Any] | None,
    *,
    cn_size: int,
    jp_size: int,
) -> dict[str, Any]:
    """Compute ASS alignment, coordinates, and vertical flag for a song lyric track."""
    pos = _normalize_song_position(pref.get("position") if pref is not None else "top")
    offset_x = _clamp_float(pref.get("offset_x") if pref is not None else 0.0, -40.0, 40.0, 0.0)
    line_spacing = _clamp_float(pref.get("line_spacing") if pref is not None else 1.32, 0.9, 2.2, 1.32)
    offset_px = round((offset_x / 100.0) * PLAY_RES_X * 0.6)
    row_gap = max(30, round(cn_size * line_spacing))
    col_gap = max(36, round(cn_size * line_spacing))
    if pos == "top-left":
        x = max(36, min(PLAY_RES_X // 2, 72 + offset_px))
        return {"position": pos, "align": 7, "cn_x": x, "jp_x": x, "cn_y": SONG_TOP_CN_Y, "jp_y": SONG_TOP_CN_Y + row_gap, "vertical": False}
    if pos == "top-right":
        x = max(PLAY_RES_X // 2, min(PLAY_RES_X - 36, PLAY_RES_X - 72 + offset_px))
        return {"position": pos, "align": 9, "cn_x": x, "jp_x": x, "cn_y": SONG_TOP_CN_Y, "jp_y": SONG_TOP_CN_Y + row_gap, "vertical": False}
    if pos == "left-vertical":
        cn_x = max(36, min(PLAY_RES_X // 2, 72 + offset_px))
        jp_x = min(PLAY_RES_X - 60, cn_x + col_gap)
        return {"position": pos, "align": 4, "cn_x": cn_x, "jp_x": jp_x, "cn_y": PLAY_RES_Y // 2, "jp_y": PLAY_RES_Y // 2, "vertical": True}
    if pos == "right":
        x = max(PLAY_RES_X // 2, min(PLAY_RES_X - 36, PLAY_RES_X - 72 + offset_px))
        half_gap = max(18, round(row_gap * 0.5))
        return {"position": pos, "align": 6, "cn_x": x, "jp_x": x, "cn_y": PLAY_RES_Y // 2 - half_gap, "jp_y": PLAY_RES_Y // 2 + half_gap, "vertical": False}
    if pos == "right-vertical":
        cn_x = max(PLAY_RES_X // 2, min(PLAY_RES_X - 36, PLAY_RES_X - 72 + offset_px))
        jp_x = max(60, cn_x - col_gap)
        return {"position": pos, "align": 6, "cn_x": cn_x, "jp_x": jp_x, "cn_y": PLAY_RES_Y // 2, "jp_y": PLAY_RES_Y // 2, "vertical": True}
    if pos == "bottom":
        x = _shifted_center_x(offset_x)
        jp_y = MAIN_JP_Y
        spacing_delta = round((line_spacing - 1.32) * max(32, jp_size))
        cn_y = max(120, min(jp_y - 30, MAIN_CN_Y - spacing_delta))
        return {"position": pos, "align": 2, "cn_x": x, "jp_x": x, "cn_y": cn_y, "jp_y": jp_y, "vertical": False}
    # Default: top center
    x = _shifted_center_x(offset_x)
    return {"position": "top", "align": 8, "cn_x": x, "jp_x": x, "cn_y": SONG_TOP_CN_Y, "jp_y": SONG_TOP_CN_Y + row_gap, "vertical": False}


def _main_dialogue_positions(style_prefs: Mapping[str, Any] | None) -> tuple[int, int, int]:
    """Return (main_x, cn_y, jp_y) for main dialogue cues honoring account preferences."""
    if not isinstance(style_prefs, Mapping):
        return 960, MAIN_CN_Y, MAIN_JP_Y
    main_x = _shifted_center_x(style_prefs.get("offset_x"))
    line_percent = _clamp_float(style_prefs.get("line_percent"), 10.0, 95.0, 90.0)
    size_scale = _clamp_float(style_prefs.get("size_percent"), 55.0, 200.0, 100.0) / 100.0
    line_height = _clamp_float(style_prefs.get("line_height"), 1.1, 1.8, 1.35)
    # Default line_percent=90 maps cleanly to MAIN_JP_Y=1066; lower line_percent shifts upward.
    jp_y = max(140, min(PLAY_RES_Y - 14, round(MAIN_JP_Y - (90.0 - line_percent) * (PLAY_RES_Y / 100.0))))
    gap = max(40, round(48 * size_scale * line_height))
    cn_y = max(60, jp_y - gap)
    return main_x, cn_y, jp_y


def _style_lines(
    font_family: str,
    source_font_family: str,
    *,
    style_prefs: Mapping[str, Any] | None = None,
) -> list[str]:
    prefs_map: Mapping[str, Any] = style_prefs if isinstance(style_prefs, Mapping) else {}
    has_prefs = bool(prefs_map)
    dialogue_italic = bool(prefs_map.get("italic")) if has_prefs else False
    dialogue_bold = -1 if has_prefs and str(prefs_map.get("font_weight") or "").strip().lower() == "bold" else 0
    dialogue_size_scale = (
        _clamp_float(prefs_map.get("size_percent"), 55.0, 200.0, 100.0) / 100.0
        if has_prefs
        else 1.0
    )
    dialogue_offset_x = (
        _clamp_float(prefs_map.get("offset_x"), -40.0, 40.0, 0.0)
        if has_prefs
        else 0.0
    )
    dialogue_text_opacity = _clamp_float(prefs_map.get("text_opacity"), 0.35, 1.0, 1.0) if has_prefs else 1.0
    dialogue_edge_style = str(prefs_map.get("edge_style") or "outline").strip().lower() if has_prefs else "outline"
    dialogue_edge_opacity = _clamp_float(prefs_map.get("edge_opacity"), 0.0, 1.0, 0.92) if has_prefs else 0.92
    dialogue_edge_width = _clamp_float(prefs_map.get("edge_width"), 0.5, 4.0, 2.0) if has_prefs else 2.0
    dialogue_bg_opacity = _clamp_float(prefs_map.get("bg_opacity"), 0.0, 0.9, 0.0) if has_prefs else 0.0
    dialogue_letter_spacing = (
        _clamp_float(prefs_map.get("letter_spacing"), -0.05, 0.25, 0.02) if has_prefs else 0.02
    )
    lines: list[str] = []
    for (
        name, font_slot, size, primary, outline_col, back_col,
        bold, italic, spacing, outline, shadow, align, margin_lr, margin_v,
    ) in _STYLE_SPECS:
        font = font_family if font_slot == "zh" else source_font_family
        border_style = 1
        margin_l, margin_r = margin_lr, margin_lr
        song_entry = _SONG_STYLE_NAME_TO_PREF_KEY.get(name)
        if song_entry is not None:
            pref_key, is_cn = song_entry
            pref = _song_pref_for(style_prefs, pref_key)
            if pref is not None:
                size_scale = _clamp_float(pref.get("size_scale"), 0.6, 1.5, 1.0)
                size = max(20, round(size * size_scale))
                primary = _hex_to_ass_color(
                    pref.get("text_color"),
                    opacity=1.0 if is_cn else 0.92,
                    fallback=primary,
                )
                outline_col = _hex_to_ass_color(pref.get("edge_color"), opacity=1.0, fallback=outline_col)
                outline = round(_clamp_float(pref.get("edge_width"), 0.5, 4.0, outline) * (1.0 if is_cn else 0.8), 2)
                bg_opacity = _clamp_float(pref.get("bg_opacity"), 0.0, 0.85, 0.0)
                if bg_opacity > 0.01:
                    border_style = 3
                    back_col = _hex_to_ass_color(pref.get("bg_color"), opacity=bg_opacity, fallback=back_col)
                    outline_col = back_col
                    shadow = 0.0
                if is_cn:
                    if "italic_translation" in pref:
                        italic = 1 if bool(pref.get("italic_translation")) else 0
                elif "italic" in pref:
                    italic = 1 if bool(pref.get("italic")) else 0
                pos = _normalize_song_position(pref.get("position"))
                if pos == "bottom":
                    align = 2
                    margin_v = 64 if is_cn else 14
                elif pos == "top-left":
                    align = 7
                elif pos == "top-right":
                    align = 9
                elif pos == "left-vertical":
                    align = 4
                    margin_v = 40
                elif pos in {"right", "right-vertical"}:
                    align = 6
                    margin_v = 40
                margin_l, margin_r = _shifted_margins(margin_lr, pref.get("offset_x"))
        else:
            if has_prefs and name in {"CN", "JP", "CN_ALT", "JP_ALT", "CN_ALT2", "JP_ALT2", "AMBIENT_CN", "AMBIENT_JP"}:
                size = max(20, round(size * dialogue_size_scale))
                bold = dialogue_bold
                is_primary_speaker = name in {"CN", "JP"}
                if is_primary_speaker:
                    primary = _hex_to_ass_color(
                        prefs_map.get("text_color"),
                        opacity=dialogue_text_opacity if name == "CN" else max(0.35, dialogue_text_opacity * 0.94),
                        fallback=primary,
                    )
                if dialogue_edge_style == "none" or dialogue_edge_opacity <= 0.01:
                    outline = 0.0
                    shadow = 0.0
                elif dialogue_edge_style == "shadow":
                    outline = 0.5
                    shadow = round(dialogue_edge_width * 1.1, 2)
                    back_col = _hex_to_ass_color(
                        prefs_map.get("edge_color"),
                        opacity=dialogue_edge_opacity,
                        fallback=back_col,
                    )
                elif dialogue_edge_style in {"raised", "depressed"}:
                    outline = round(dialogue_edge_width * (0.85 if name.endswith("CN") else 0.7), 2)
                    shadow = round(dialogue_edge_width * 1.15, 2)
                    outline_col = _hex_to_ass_color(
                        prefs_map.get("edge_color"),
                        opacity=dialogue_edge_opacity,
                        fallback=outline_col,
                    )
                    back_col = _hex_to_ass_color(
                        "#FFFFFF" if dialogue_edge_style == "depressed" else prefs_map.get("edge_color"),
                        opacity=min(0.85, dialogue_edge_opacity),
                        fallback=back_col,
                    )
                else:
                    outline = round(dialogue_edge_width * (1.15 if name.endswith("CN") else 0.9), 2)
                    outline_col = _hex_to_ass_color(
                        prefs_map.get("edge_color"),
                        opacity=dialogue_edge_opacity,
                        fallback=outline_col,
                    )
                if dialogue_bg_opacity > 0.01:
                    border_style = 3
                    back_col = _hex_to_ass_color(
                        prefs_map.get("bg_color"),
                        opacity=dialogue_bg_opacity,
                        fallback=back_col,
                    )
                    outline_col = back_col
                    shadow = 0.0
                spacing = round(max(-2.0, min(14.0, dialogue_letter_spacing * size)), 2)
            if dialogue_italic:
                italic = 1
            margin_l, margin_r = _shifted_margins(margin_lr, dialogue_offset_x)
        spacing_str = f"{spacing:g}"
        outline_str = f"{outline:g}"
        shadow_str = f"{shadow:g}"
        lines.append(
            f"Style: {name},{font},{size},{primary},&H000000FF,{outline_col},{back_col},"
            f"{bold},{italic},0,0,100,100,{spacing_str},0,{border_style},{outline_str},{shadow_str},"
            f"{align},{margin_l},{margin_r},{margin_v},1"
        )
    return lines


def _ass_header(
    font_family: str,
    source_font_family: str,
    *,
    title: str = "",
    style_prefs: Mapping[str, Any] | None = None,
) -> str:
    styles = "\n".join(_style_lines(font_family, source_font_family, style_prefs=style_prefs))
    safe_title = sanitize_subtitle_text(title) or "AniPlayer AI 双语字幕"
    return f"""[Script Info]
; Generated by AniPlayer AI Subtitles (小寻翻译 + ASR 时间轴)
{DYNAMIC_AI_ASS_MARKER}
; 影院级美化双语排布: 主对白分层投影 + 多人柔和配色区分 + OP/ED 专属歌词样式
Title: {safe_title}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: {PLAY_RES_X}
PlayResY: {PLAY_RES_Y}
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

_OVERRIDE_BLOCK = re.compile(r"\{[^}]*\}")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_subtitle_text(text: str) -> str:
    """去掉 ASR/LLM 文本里会破坏 ASS 语法的字符(花括号覆盖块/控制符/换行)。"""
    cleaned = _OVERRIDE_BLOCK.sub("", str(text or ""))
    cleaned = _CONTROL_CHARS.sub("", cleaned)
    cleaned = cleaned.replace("\n", " ").replace("\r", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def format_ass_time(seconds: float) -> str:
    # 先取整到厘秒再进位: 59.996 直接格式化会渲染成非法的 "60.00"。
    centis = round(max(0.0, float(seconds)) * 100)
    hours, rem = divmod(centis, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def format_srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = round((seconds - int(seconds)) * 1000)
    if millis >= 1000:
        millis = 999
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_bilingual_ass(cues: Sequence[Mapping[str, Any]], translations: Mapping[str, str],
                        *, title: str = "",
                        font_family: str = DEFAULT_FONT_FAMILY,
                        source_font_family: str | None = None,
                        style_prefs: Mapping[str, Any] | None = None) -> str:
    """每条字幕两行 Dialogue: 中文译文(上) + 原文(下); 时间共享。

    - role 为 op / ed / lyric 的歌曲行默认置顶使用专属样式(OP_CN/OP_JP、ED_CN/ED_JP、
      LYRIC_CN/LYRIC_JP)并带平滑淡入淡出, 与底部角色对白天然分层互不遮挡;
      若传入用户个性化的 style_prefs(含 op_style / ed_style / lyric_style), 则按用户
      自定义配色、描边、字号缩放、位置(顶部/底部)、斜体与淡入淡出实时生成;
    - 多人同时说话(带 overlap_id)按说话人槽位使用 CN/CN_ALT/CN_ALT2 柔和配色区分,
      短文本底部两列并排、长文本或三人以上缩字号堆叠; ambient 顶部单排。
    """
    source_font_family = source_font_family or font_family
    lines = [_ass_header(font_family, source_font_family, title=title, style_prefs=style_prefs)]
    groups = _overlap_layout_groups(cues, translations)
    for cue in cues:
        cue_id = str(cue.get("id") or "")
        start, end = float(cue.get("start") or 0.0), float(cue.get("end") or 0.0)
        if end <= start:
            continue
        source = sanitize_subtitle_text(cue.get("text") or "")
        chinese = sanitize_subtitle_text(translations.get(cue_id) or "")
        if not source and not chinese:
            continue
        timing = f"0,{format_ass_time(start)},{format_ass_time(end)}"
        role = str(cue.get("role") or "").strip().lower()
        if role in SONG_ROLES:
            lines.extend(_song_events(timing, source, chinese, role, style_prefs=style_prefs))
            continue
        group = groups.get(str(cue.get("overlap_id") or ""))
        if group is not None and cue_id in group["ambient_slots"]:
            lines.extend(_ambient_events(timing, source, chinese,
                                         group["ambient_slots"][cue_id]))
            continue
        if group is not None and cue_id in group["dialogue_slots"]:
            lines.extend(_overlap_dialogue_events(timing, source, chinese,
                                                  group["dialogue_slots"][cue_id], group["mode"]))
            continue
        if source:
            if isinstance(style_prefs, Mapping):
                main_x, _cn_y, jp_y = _main_dialogue_positions(style_prefs)
                lines.append(f"Dialogue: {timing},JP,,0,0,0,,{{\\blur0.5\\pos({main_x},{jp_y})}}{source}")
            else:
                lines.append(f"Dialogue: {timing},JP,,0,0,0,,{{\\blur0.5}}{source}")
        if chinese:
            # 中文行 \pos 硬定位: 默认 960=PlayRes 水平居中(随用户 offset_x 平移), 1002=行框底锚点,
            # 绕过 libass 碰撞检测并保持与 JP 行的柔和视觉间距。
            main_x, cn_y, _jp_y = _main_dialogue_positions(style_prefs)
            lines.append(f"Dialogue: {timing},CN,,0,0,0,,{{\\blur0.6\\pos({main_x},{cn_y})}}{chinese}")
    return "\n".join(lines) + "\n"


def _overlap_layout_groups(cues: Sequence[Mapping[str, Any]],
                           translations: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """按 overlap 组预计算布局: 模式(columns/stack)与组内 slot 序号。

    歌曲行(op/ed/lyric)已置顶独立渲染, 不参与底部对白分排计数。
    slot 按组内 start 排序(先开口者在下/在左); ambient 独立排序。
    """
    members: dict[str, list[Mapping[str, Any]]] = {}
    for cue in cues:
        role = str(cue.get("role") or "").strip().lower()
        if role in SONG_ROLES:
            continue
        overlap_id = str(cue.get("overlap_id") or "")
        if overlap_id:
            members.setdefault(overlap_id, []).append(cue)
    groups: dict[str, dict[str, Any]] = {}
    for overlap_id, group_cues in members.items():
        dialogue = sorted(
            (cue for cue in group_cues if str(cue.get("layout") or "") != LAYOUT_AMBIENT),
            key=lambda cue: float(cue.get("start") or 0.0))
        ambient = sorted(
            (cue for cue in group_cues if str(cue.get("layout") or "") == LAYOUT_AMBIENT),
            key=lambda cue: float(cue.get("start") or 0.0))
        longest = 0
        for cue in dialogue:
            cue_id = str(cue.get("id") or "")
            longest = max(longest, len(translations.get(cue_id) or ""),
                          len(str(cue.get("text") or "")))
        mode = "stack"
        if len(dialogue) >= 2:
            # 按说话人分配稳定槽位: 同一说话人在传递性重叠簇里前后两句(时间不重叠)复用同一槽位,
            # 既保持同一角色配色/位置连贯, 又防止 2 人轮番插话误升级为 3 槽堆叠。
            speaker_slots: dict[str, int] = {}
            dialogue_slots: dict[str, int] = {}
            next_slot = 0
            for cue in dialogue:
                cid = str(cue.get("id") or "")
                spk = str(cue.get("speaker") or "").strip()
                if spk and spk in speaker_slots:
                    dialogue_slots[cid] = speaker_slots[spk]
                else:
                    slot = next_slot
                    next_slot += 1
                    if spk:
                        speaker_slots[spk] = slot
                    dialogue_slots[cid] = slot
            distinct_slots = max(dialogue_slots.values(), default=0) + 1
            mode = "columns" if distinct_slots == 2 and longest <= OVERLAP_SHORT_CHARS else "stack"
        else:
            dialogue_slots = {}
        groups[overlap_id] = {
            "mode": mode,
            "dialogue_slots": dialogue_slots,
            "ambient_slots": {str(cue.get("id") or ""): index for index, cue in enumerate(ambient)},
        }
    return groups


def _overlap_dialogue_events(timing: str, source: str, chinese: str, slot: int,
                             mode: str) -> list[str]:
    """重叠主要对话: 按说话人槽位切换柔和配色(CN/CN_ALT/CN_ALT2), 短文本并排、长文本堆叠。"""
    cn_style, jp_style = _DIALOGUE_STYLE_PAIRS[slot % len(_DIALOGUE_STYLE_PAIRS)]
    if mode == "columns":
        x = OVERLAP_COLUMN_X[slot % len(OVERLAP_COLUMN_X)]
        jp_override = f"{{\\blur0.5\\pos({x},{OVERLAP_COLUMN_JP_Y})}}"
        cn_override = f"{{\\blur0.6\\pos({x},{OVERLAP_COLUMN_CN_Y})}}"
    else:
        clamped_slot = min(slot, OVERLAP_MAX_STACK_SLOTS - 1)
        offset = OVERLAP_STACK_PITCH * clamped_slot
        jp_override = f"{{\\fs{OVERLAP_STACK_JP_FONT}\\blur0.5\\pos(960,{OVERLAP_STACK_JP_Y - offset})}}"
        cn_override = f"{{\\fs{OVERLAP_STACK_CN_FONT}\\blur0.6\\pos(960,{OVERLAP_STACK_CN_Y - offset})}}"
    events: list[str] = []
    if source:
        events.append(f"Dialogue: {timing},{jp_style},,0,0,0,,{jp_override}{source}")
    if chinese:
        events.append(f"Dialogue: {timing},{cn_style},,0,0,0,,{cn_override}{chinese}")
    return events


def _ambient_events(timing: str, source: str, chinese: str, slot: int) -> list[str]:
    """次要声源(新闻播报/背景广播等): 顶部柔和双语对, 中文上/原文下。"""
    offset = AMBIENT_TOP_PITCH * min(slot, 2)
    events: list[str] = []
    if source:
        events.append(f"Dialogue: {timing},AMBIENT_JP,,0,0,0,,"
                      f"{{\\an8\\blur0.5\\pos(960,{AMBIENT_TOP_JP_Y + offset})}}{source}")
    if chinese:
        events.append(f"Dialogue: {timing},AMBIENT_CN,,0,0,0,,"
                      f"{{\\an8\\blur0.5\\pos(960,{AMBIENT_TOP_CN_Y + offset})}}{chinese}")
    return events


_SONG_BASE_SIZES: dict[str, tuple[int, int]] = {
    ROLE_OP: (54, 40),
    ROLE_ED: (52, 38),
    ROLE_LYRIC: (52, 38),
}


def _song_events(
    timing: str,
    source: str,
    chinese: str,
    role: str,
    *,
    style_prefs: Mapping[str, Any] | None = None,
) -> list[str]:
    """OP / ED / 插入曲专属歌词样式: 支持 7 种位置(含竖排)、行间距、原文/译文独立斜体、配色、字号与淡入淡出。"""
    cn_style, jp_style, default_fx, pref_key = _SONG_STYLE_MAP.get(role, _SONG_STYLE_MAP[ROLE_LYRIC])
    pref = _song_pref_for(style_prefs, pref_key)
    base_cn, base_jp = _SONG_BASE_SIZES.get(role, (52, 38))
    size_scale = _clamp_float(pref.get("size_scale") if pref is not None else 1.0, 0.6, 1.5, 1.0)
    cn_size = max(20, round(base_cn * size_scale))
    jp_size = max(18, round(base_jp * size_scale))
    geom = _song_geometry(pref, cn_size=cn_size, jp_size=jp_size)
    use_fade = True if pref is None or "fade" not in pref else bool(pref.get("fade"))
    fx = default_fx if use_fade else "\\blur0.8"
    an_tag = f"\\an{geom['align']}"
    events: list[str] = []
    if source:
        jp_text = _to_vertical_ass_text(source) if geom["vertical"] else source
        events.append(
            f"Dialogue: {timing},{jp_style},,0,0,0,,"
            f"{{{an_tag}{fx}\\pos({geom['jp_x']},{geom['jp_y']})}}{jp_text}"
        )
    if chinese:
        cn_text = _to_vertical_ass_text(chinese) if geom["vertical"] else chinese
        events.append(
            f"Dialogue: {timing},{cn_style},,0,0,0,,"
            f"{{{an_tag}{fx}\\pos({geom['cn_x']},{geom['cn_y']})}}{cn_text}"
        )
    return events


_SONG_STYLE_TO_ROLE: dict[str, tuple[str, bool]] = {
    "OP_CN": (ROLE_OP, True),
    "OP_JP": (ROLE_OP, False),
    "ED_CN": (ROLE_ED, True),
    "ED_JP": (ROLE_ED, False),
    "LYRIC_CN": (ROLE_LYRIC, True),
    "LYRIC_JP": (ROLE_LYRIC, False),
}


def restyle_ai_ass(
    ass_text: str,
    style_prefs: Mapping[str, Any] | None,
    *,
    font_family: str | None = None,
    source_font_family: str | None = None,
) -> str:
    """Dynamically restyle a v2 AniPlayer AI ASS file according to the viewing account's preferences.

    Legacy / external ASS files without ``DYNAMIC_AI_ASS_MARKER`` are returned verbatim.
    """
    if not is_dynamic_ai_ass(ass_text) or not isinstance(style_prefs, Mapping) or not style_prefs:
        return ass_text
    raw_lines = ass_text.splitlines()
    detected_zh_font = DEFAULT_FONT_FAMILY
    detected_src_font = DEFAULT_FONT_FAMILY
    for line in raw_lines:
        stripped = line.strip()
        if stripped.startswith("Style: CN,"):
            parts = stripped[len("Style:"):].strip().split(",")
            if len(parts) >= 2 and parts[1].strip():
                detected_zh_font = parts[1].strip()
        elif stripped.startswith("Style: JP,"):
            parts = stripped[len("Style:"):].strip().split(",")
            if len(parts) >= 2 and parts[1].strip():
                detected_src_font = parts[1].strip()

    zh_font = (font_family or "").strip() or detected_zh_font
    src_font = (source_font_family or "").strip() or detected_src_font
    new_styles = _style_lines(zh_font, src_font, style_prefs=style_prefs)
    main_x, main_cn_y, main_jp_y = _main_dialogue_positions(style_prefs)
    managed_styles = {line.split(":", 1)[1].split(",", 1)[0].strip() for line in new_styles}

    out_lines: list[str] = []
    in_styles = False
    styles_emitted = False
    in_events = False
    for line in raw_lines:
        stripped = line.strip()
        lower = stripped.lower()
        if lower == "[v4+ styles]":
            in_styles = True
            in_events = False
            out_lines.append(line)
            continue
        if lower == "[events]":
            in_styles = False
            in_events = True
            out_lines.append(line)
            continue
        if stripped.startswith("["):
            in_styles = False
            in_events = False
            out_lines.append(line)
            continue
        if in_styles:
            if lower.startswith("format:"):
                out_lines.append(line)
                out_lines.extend(new_styles)
                styles_emitted = True
                continue
            if lower.startswith("style:"):
                # Only replace styles owned by the dynamic dialogue renderer.
                # Positioned overlays and authored styles keep their definitions.
                if stripped.split(":", 1)[1].split(",", 1)[0].strip() not in managed_styles:
                    out_lines.append(line)
                    continue
                if not styles_emitted:
                    out_lines.extend(new_styles)
                    styles_emitted = True
                continue
            out_lines.append(line)
            continue
        if in_events and lower.startswith("dialogue:"):
            prefix_body = line.split(":", 1)[1].lstrip()
            parts = prefix_body.split(",", 9)
            if len(parts) < 10:
                out_lines.append(line)
                continue
            style_name = parts[3].strip()
            raw_text = parts[9]
            plain_text = _OVERRIDE_BLOCK.sub("", raw_text).replace("\\N", "").replace("\\n", "").strip()
            if style_name in _SONG_STYLE_TO_ROLE:
                role, is_cn = _SONG_STYLE_TO_ROLE[style_name]
                _cn_s, _jp_s, default_fx, pref_key = _SONG_STYLE_MAP[role]
                pref = _song_pref_for(style_prefs, pref_key)
                base_cn, base_jp = _SONG_BASE_SIZES[role]
                scale = _clamp_float(pref.get("size_scale") if pref is not None else 1.0, 0.6, 1.5, 1.0)
                geom = _song_geometry(pref, cn_size=max(20, round(base_cn * scale)), jp_size=max(18, round(base_jp * scale)))
                use_fade = True if pref is None or "fade" not in pref else bool(pref.get("fade"))
                fx = default_fx if use_fade else "\\blur0.8"
                x = geom["cn_x"] if is_cn else geom["jp_x"]
                y = geom["cn_y"] if is_cn else geom["jp_y"]
                body_text = _to_vertical_ass_text(plain_text) if geom["vertical"] else plain_text
                parts[9] = f"{{\\an{geom['align']}{fx}\\pos({x},{y})}}{body_text}"
                out_lines.append("Dialogue: " + ",".join(parts))
                continue
            if style_name in {"CN", "JP"} and "\\fs" not in raw_text:
                # Re-anchor standard main dialogue lines (preserve overlap 2-col/stack custom coords).
                if style_name == "CN" and ("\\pos(960," in raw_text or "\\pos(" not in raw_text):
                    parts[9] = f"{{\\blur0.6\\pos({main_x},{main_cn_y})}}{plain_text}"
                    out_lines.append("Dialogue: " + ",".join(parts))
                    continue
                if style_name == "JP" and "\\pos(" not in raw_text:
                    parts[9] = f"{{\\blur0.5\\pos({main_x},{main_jp_y})}}{plain_text}"
                    out_lines.append("Dialogue: " + ",".join(parts))
                    continue
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def build_bilingual_srt(cues: Sequence[Mapping[str, Any]], translations: Mapping[str, str]) -> str:
    blocks: list[str] = []
    for index, cue in enumerate(cues, start=1):
        cue_id = str(cue.get("id") or "")
        start, end = float(cue.get("start") or 0.0), float(cue.get("end") or 0.0)
        if end <= start:
            continue
        source = sanitize_subtitle_text(cue.get("text") or "")
        chinese = sanitize_subtitle_text(translations.get(cue_id) or "")
        if not source and not chinese:
            continue
        role = str(cue.get("role") or "").strip().lower()
        if role in SONG_ROLES:
            if chinese and not chinese.startswith("♪"):
                chinese = f"♪ {chinese}"
            if source and not source.startswith("♪"):
                source = f"♪ {source}"
        text = "\n".join(part for part in (chinese, source) if part)
        blocks.append(f"{index}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{text}")
    return "\n\n".join(blocks) + "\n" if blocks else ""


def subtitle_artifact_names(video_stem: str) -> tuple[str, str]:
    """最终字幕文件名(会被 safe_subtitle_upload_name 加上视频 stem 前缀)。"""
    return ("AI.chs&jpn.ass", "AI.chs&jpn.srt")


def parse_ass_duration_seconds(content: str) -> float | None:
    """轻量解析 ASS 以校验产出(最大 End 时间), 测试与保存前自检用。"""
    latest = 0.0
    found = False
    for line in content.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        fields = line.split(",", 9)
        if len(fields) < 3:
            continue
        end = _parse_ass_clock(fields[2])
        if end is None:
            continue
        found = True
        latest = max(latest, end)
    return latest if found else None


def _parse_ass_clock(value: str) -> float | None:
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except (TypeError, ValueError):
        return None
