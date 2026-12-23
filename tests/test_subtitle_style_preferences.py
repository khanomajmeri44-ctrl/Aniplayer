"""Tests for personalized subtitle_style account preferences schema."""
from __future__ import annotations

import pytest
from ab_monitor.aisubs.subtitle_output import build_bilingual_ass
from ab_monitor.domain.schemas import PreferencePatch, SongSubtitleStyleSettings, SubtitleStyleSettings
from ab_monitor.playback.subtitle_rules import adjust_vtt_for_player
from pydantic import ValidationError


def test_subtitle_style_defaults_and_custom_roundtrip() -> None:
    default = SubtitleStyleSettings()
    assert default.preset == "classic"
    assert default.text_color == "#FFFFFF"
    assert default.edge_style == "outline"
    assert default.bg_opacity == 0.0

    patch = PreferencePatch(
        subtitle_style=SubtitleStyleSettings(
            preset="custom",
            font_preset="serif",
            font_id="0123456789abcdef",
            size_percent=135.0,
            line_percent=84.0,
            font_weight="bold",
            text_color="#FFE89E",
            text_opacity=0.92,
            edge_style="raised",
            edge_color="#1876B2",
            edge_opacity=0.88,
            edge_width=2.6,
            bg_color="#0E1E36",
            bg_opacity=0.45,
            letter_spacing=0.06,
            line_height=1.45,
        ),
    )
    dumped = patch.model_dump(exclude_none=True)
    assert dumped["subtitle_style"]["preset"] == "custom"
    assert dumped["subtitle_style"]["text_color"] == "#FFE89E"
    assert dumped["subtitle_style"]["edge_style"] == "raised"
    assert dumped["subtitle_style"]["bg_opacity"] == 0.45


def test_subtitle_style_rejects_invalid_hex_and_out_of_range() -> None:
    with pytest.raises(ValidationError):
        SubtitleStyleSettings(text_color="red")
    with pytest.raises(ValidationError):
        SubtitleStyleSettings(font_id="../../bad")
    with pytest.raises(ValidationError):
        SubtitleStyleSettings(size_percent=500.0)
    with pytest.raises(ValidationError):
        SubtitleStyleSettings(bg_opacity=1.0)
    with pytest.raises(ValidationError):
        SongSubtitleStyleSettings(size_scale=2.5)


def test_build_bilingual_ass_applies_custom_op_ed_lyric_styles() -> None:
    cues = [
        {"id": "s0001", "start": 10.0, "end": 14.0, "text": "最初で最後の願い", "role": "op"},
        {"id": "s0002", "start": 700.0, "end": 704.0, "text": "星の降る夜に", "role": "lyric"},
        {"id": "s0003", "start": 1300.0, "end": 1305.0, "text": "お前の涙も俺を止められない", "role": "ed"},
    ]
    translations = {
        "s0001": "最初亦是最后的祈愿",
        "s0002": "在星辰坠落的夜晚",
        "s0003": "你的泪水也无法阻挡我",
    }
    prefs = SubtitleStyleSettings(
        op_style=SongSubtitleStyleSettings(
            position="bottom",
            text_color="#FFE89E",
            edge_color="#8A4A16",
            edge_width=3.0,
            size_scale=1.2,
            italic=False,
            fade=False,
        ),
        ed_style=SongSubtitleStyleSettings(
            position="top",
            text_color="#FFFFFF",
            edge_color="#6B3658",
            bg_color="#221426",
            bg_opacity=0.6,
            fade=True,
        ),
        lyric_style=SongSubtitleStyleSettings(
            position="top",
            text_color="#D8F3FF",
            edge_color="#1876B2",
            size_scale=0.8,
            italic=True,
        ),
    ).model_dump()

    ass = build_bilingual_ass(cues, translations, title="测试番剧", style_prefs=prefs)
    # OP_CN: #FFE89E -> &H009EE8FF, #8A4A16 -> &H00164A8A, size 54*1.2=65, bottom align=2, no \fad
    assert "Style: OP_CN," in ass
    op_cn_line = next(line for line in ass.splitlines() if line.startswith("Style: OP_CN,"))
    assert ",65,&H009EE8FF," in op_cn_line and ",&H00164A8A," in op_cn_line
    op_jp_line = next(line for line in ass.splitlines() if line.startswith("Style: OP_JP,"))
    # italic=False on OP_JP -> bold=0, italic=0
    assert ",0,0,0,0,100,100," in op_jp_line
    op_dialogue = next(line for line in ass.splitlines() if "最初亦是最后的祈愿" in line)
    assert "\\an2\\blur0.8\\pos(960,1002)" in op_dialogue and "\\fad(" not in op_dialogue

    # ED_CN: bg_opacity=0.6 -> BorderStyle=3
    ed_cn_line = next(line for line in ass.splitlines() if line.startswith("Style: ED_CN,"))
    assert ",0,3," in ed_cn_line
    ed_dialogue = next(line for line in ass.splitlines() if "你的泪水也无法阻挡我" in line)
    assert "\\an8\\fad(260,320)\\blur0.9" in ed_dialogue

    # LYRIC_CN: size 52*0.8=42, #D8F3FF -> &H00FFF3D8
    lyric_cn_line = next(line for line in ass.splitlines() if line.startswith("Style: LYRIC_CN,"))
    assert ",42,&H00FFF3D8," in lyric_cn_line


def test_subtitle_italic_and_horizontal_offset_end_to_end() -> None:
    with pytest.raises(ValidationError):
        SubtitleStyleSettings(offset_x=60.0)
    with pytest.raises(ValidationError):
        SongSubtitleStyleSettings(offset_x=-55.0)

    cues = [
        {"id": "s0001", "start": 5.0, "end": 8.0, "text": "これこそ星空だ"},
        {"id": "s0002", "start": 10.0, "end": 14.0, "text": "星の降る夜に", "role": "lyric"},
    ]
    prefs = SubtitleStyleSettings(
        italic=True,
        offset_x=15.0,
        lyric_style=SongSubtitleStyleSettings(offset_x=-10.0, italic=True),
    ).model_dump()
    ass = build_bilingual_ass(cues, {"s0001": "这正是星空", "s0002": "星辰坠落"}, style_prefs=prefs)
    cn_line = next(line for line in ass.splitlines() if line.startswith("Style: CN,"))
    # italic=1 on main dialogue; offset_x=+15% shifts MarginL > MarginR and \pos X to 1248
    parts = cn_line.split(",")
    assert parts[8] == "1"
    assert int(parts[19]) > int(parts[20])
    cn_dialogue = next(line for line in ass.splitlines() if "这正是星空" in line)
    assert "\\pos(1248," in cn_dialogue
    lyric_line = next(line for line in ass.splitlines() if line.startswith("Style: LYRIC_JP,"))
    lyric_parts = lyric_line.split(",")
    assert lyric_parts[8] == "1"
    assert int(lyric_parts[20]) > int(lyric_parts[19])
    lyric_dialogue = next(line for line in ass.splitlines() if "星辰坠落" in line)
    assert "\\pos(768," in lyric_dialogue

    # WebVTT horizontal offset shifts cue position cleanly and clamps inside [10%, 90%]
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000 line:90%\nHello\n"
    shifted = adjust_vtt_for_player(vtt, line=90, size=100, offset_x=15)
    assert "position:65%" in shifted
    clamped = adjust_vtt_for_player(vtt, line=90, size=100, offset_x=-40)
    assert "position:10%" in clamped


