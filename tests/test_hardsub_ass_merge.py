from pathlib import Path

from ab_monitor.hardsub.ass_merge import (
    external_ass_has_block,
    external_ass_name,
    merge_into_external_ass,
    overlay_events,
)
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.tracking import TextTrack

BOX = TextBox(points=__import__("numpy").array(
    [[100, 500], [700, 500], [700, 560], [100, 560]], dtype=float), score=0.9)
TRACK = TextTrack({0: BOX, 240: BOX}, "テスト", 0, True, BOX, "scene")
PLAY_W, PLAY_H, FPS = 1920, 1080, 24.0
EVENTS = overlay_events([TRACK], {"scene:テスト": "测试译文"},
                        fps=FPS, play_width=PLAY_W, play_height=PLAY_H,
                        video_width=PLAY_W, video_height=PLAY_H)


def test_overlay_events_scale_and_time() -> None:
    assert len(EVENTS) == 1
    event = EVENTS[0]
    assert event.start == 0.0
    assert abs(event.end - 241 / 24.0) < 1e-6
    assert (event.left, event.top, event.width, event.height) == (100, 500, 600, 60)


def test_overlay_events_escape_backslash_and_braces() -> None:
    """2026-12-03 审查 HS-1 残余: 字面反斜杠不得被 libass 解释成 \\N/\\n/\\h。"""
    track = TextTrack({0: BOX, 240: BOX}, "テスト", 0, True, BOX, "esc")
    events = overlay_events([track], {"esc:テスト": r"C:\new{注}行\n尾"},
                            fps=FPS, play_width=PLAY_W, play_height=PLAY_H,
                            video_width=PLAY_W, video_height=PLAY_H)
    assert len(events) == 1
    text = events[0].text
    # 字面反斜杠/花括号全角化; 字面 "\n" 两字符原样保留。
    assert text == r"C:＼new｛注｝行＼n尾"
    assert "\\" not in text


def test_overlay_events_real_newline_becomes_ass_break() -> None:
    track = TextTrack({0: BOX, 240: BOX}, "テスト", 0, True, BOX, "nl")
    events = overlay_events([track], {"nl:テスト": "行一\n行二"},
                            fps=FPS, play_width=PLAY_W, play_height=PLAY_H,
                            video_width=PLAY_W, video_height=PLAY_H)
    assert events[0].text == "行一\\N行二"


def test_merge_creates_minimal_ass_when_missing(tmp_path: Path) -> None:
    target = tmp_path / external_ass_name("src.mkv")
    merge_into_external_ass(target, cache_key="c46aaeba", events=EVENTS,
                            fallback_width=PLAY_W, fallback_height=PLAY_H)
    text = target.read_text(encoding="utf-8")
    assert "aniplayer-hardsub c46aaeba" in text
    assert "aniplayer-hardsub-end" in text
    assert "HSBox" in text and "HSText" in text
    assert "Dialogue: 0,0:00:00.00,0:00:10.04,HSBox" in text
    assert "测试译文" in text
    assert "PlayResX: 1920" in text
    # 幂等: 重跑后块不重复。
    merge_into_external_ass(target, cache_key="c46aaeba", events=EVENTS,
                            fallback_width=PLAY_W, fallback_height=PLAY_H)
    text2 = target.read_text(encoding="utf-8")
    assert text2.count("aniplayer-hardsub c46aaeba") == 1
    assert external_ass_has_block(target, "c46aaeba")


def test_merge_preserves_existing_dialogues_and_replaces_old_block(tmp_path: Path) -> None:
    target = tmp_path / external_ass_name("src.mkv")
    existing = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CN,思源黑体 CN Medium,60,&H00FFFFFF,&H000000FF,&H00222222,&H14222222,0,0,0,0,100,100,0,0,1,2,0,2,60,60,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,CN,,0,0,0,,既有对白
; aniplayer-hardsub 0000000000000000
Dialogue: 0,0:00:01.00,0:00:03.00,HSBox,,0,0,0,,{\\an7\\pos(50,50)}{\\p1}m 0 0 l 10 10 10 10 0 10{\\p0}
; aniplayer-hardsub-end 0000000000000000
"""
    target.write_text(existing, encoding="utf-8")
    merge_into_external_ass(target, cache_key="c46aaeba", events=EVENTS,
                            fallback_width=PLAY_W, fallback_height=PLAY_H)
    text = target.read_text(encoding="utf-8")
    # 既有对白保留; 旧块 (不同 cache_key) 被移除; 新块就位。
    assert "既有对白" in text
    assert "aniplayer-hardsub 0000000000000000" not in text
    assert text.count("aniplayer-hardsub c46aaeba") == 1
    assert text.count("HSBox") >= 2  # 样式 + Dialogue
    # 事件中的 \p1 绘图坐标未被 json 转义破坏。
    assert "\\p1" in text


def test_repeated_merge_preserves_following_dialogue_styles_and_other_sections(tmp_path: Path) -> None:
    from ab_monitor.aisubs.subtitle_output import build_bilingual_ass, restyle_ai_ass

    path = tmp_path / "working.ass"
    before = build_bilingual_ass([{"id": "a", "text": "日本語", "start": 3, "end": 4}],
                                 {"a": "第一句"}, title="片名")
    after = "Dialogue: 0,0:00:04.00,0:00:05.00,CN,,0,0,0,,最后一句"
    path.write_text(before + "; aniplayer-hardsub previous\n; aniplayer-hardsub-end previous\n"
                    + after + "\n[Fonts]\nfontname: keep.ttf\n")
    for key in ["fresh", "fresh", "updated"]:
        merge_into_external_ass(path, cache_key=key, events=EVENTS,
                                fallback_width=PLAY_W, fallback_height=PLAY_H)
        current = path.read_text()
        assert current.count("[Events]") == 1
        assert current.count("Format: Layer,") == 1
        assert "Format: Format:" not in current
        assert current.index(after) < current.index("; aniplayer-hardsub ") < current.index("[Fonts]")
        assert current.count("; aniplayer-hardsub ") == 1
        assert current.count("测试译文") == 1
        assert "第一句" in current and "fontname: keep.ttf" in current
        styled = restyle_ai_ass(current, {"size_scale": 1.2})
        for style in ("HSBox", "HSText"):
            assert styled.count(f"Style: {style},") == 1


def test_generated_header_is_valid_and_idempotent(tmp_path: Path):
    path = tmp_path / "new.ass"
    results = []
    for _ in range(3):
        merge_into_external_ass(path, cache_key="new", events=EVENTS, fallback_width=640, fallback_height=480)
        results.append(path.read_text())
    assert len(set(results)) == 1
    assert results[0].count("Format: ") == 2
    assert "Format: Format:" not in results[0]


def test_malformed_block_never_discards_dialogue_or_replaces_file(tmp_path: Path):
    import pytest

    path = tmp_path / "missing-end.ass"
    for end in ("", "; aniplayer-hardsub-end different\n"):
        original = "[Events]\n; aniplayer-hardsub abc\nDialogue: 0,0,2,CN,,0,0,0,,不要丢失\n" + end
        path.write_text(original)
        assert not external_ass_has_block(path, "abc")
        with pytest.raises(ValueError):
            merge_into_external_ass(path, cache_key="fresh", events=EVENTS, fallback_width=320, fallback_height=240)
        assert path.read_text() == original


def test_overlay_bare_carriage_return_does_not_add_new_records():
    events = overlay_events([TRACK], {"scene:テスト": "上\r\n中\r下\u2028尾"}, fps=FPS, play_width=PLAY_W,
                            play_height=PLAY_H, video_width=PLAY_W, video_height=PLAY_H)
    assert events[0].text == r"上\N中\N下\N尾"
