"""Regression tests for single AI subtitle output, AI vs non-AI metadata, and VTT preservation."""
from __future__ import annotations

from pathlib import Path

from ab_monitor.aisubs.subtitle_output import build_bilingual_ass, restyle_ai_ass
from ab_monitor.playback.subtitle_rules import adjust_vtt_for_player, ass_to_vtt


def test_ass_to_vtt_emits_semantic_track_metadata_without_style_prefs_and_forwards_font() -> None:
    cues = [
        {"id": "s1", "start": 1.0, "end": 4.0, "text": "星海を越えて", "role": "op"},
        {"id": "s2", "start": 5.0, "end": 8.0, "text": "待って、話を聞いて！", "overlap_id": "ov1", "speaker": "A"},
        {"id": "s3", "start": 5.2, "end": 8.2, "text": "バカ、前を見て！", "overlap_id": "ov1", "speaker": "B"},
    ]
    translations = {
        "s1": "穿越星海",
        "s2": "等一下，听我说完！",
        "s3": "笨蛋，快看前面！",
    }
    ass = build_bilingual_ass(cues, translations, title="测试番剧")

    # Even with style_prefs=None, semantic x-track / x-speaker / x-role metadata is preserved.
    vtt_default = ass_to_vtt(ass, style_prefs=None)
    assert "x-track:op x-role:song" in vtt_default
    assert "x-track:dialogue" in vtt_default
    assert "x-speaker:alt" in vtt_default

    # Resolved custom font family is forwarded to restyle_ai_ass during ass_to_vtt.
    vtt_custom = ass_to_vtt(
        ass,
        style_prefs={"text_color": "#FFE89E", "_resolved_font_family": "LXGW WenKai"},
    )
    assert "x-font:LXGW%20WenKai" in vtt_custom


def test_restyle_ai_ass_applies_dialogue_style_to_alt_speakers_and_raised_depressed() -> None:
    cues = [
        {"id": "s1", "start": 1.0, "end": 3.0, "text": "待って！", "overlap_id": "ov1", "speaker": "A"},
        {"id": "s2", "start": 1.2, "end": 3.2, "text": "前を見て！", "overlap_id": "ov1", "speaker": "B"},
    ]
    ass = build_bilingual_ass(cues, {"s1": "等一下！", "s2": "看前面！"}, title="测试")

    raised = restyle_ai_ass(ass, {"edge_style": "raised", "edge_width": 3.0, "size_percent": 120})
    depressed = restyle_ai_ass(ass, {"edge_style": "depressed", "edge_width": 3.0, "size_percent": 120})
    assert "Style: CN_ALT," in raised
    # CN_ALT scaled from 66 by 1.2x -> 79
    assert "Style: CN_ALT,思源黑体 CN Medium,79," in raised
    # Depressed uses light highlight shadow (&HD8FFFFFF or similar) distinct from default outline
    assert raised != depressed


def test_adjust_vtt_for_player_preserves_original_line_and_size_when_omitted() -> None:
    vtt = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.000 line:18% position:50% size:80% x-region:top\n"
        "顶部注释\n\n"
        "00:00:04.000 --> 00:00:06.000 line:85% position:50%\n"
        "普通对白\n"
    )
    adjusted = adjust_vtt_for_player(vtt, offset=0.0, line=None, size=None, offset_x=None)
    assert "line:18%" in adjusted
    assert "size:80%" in adjusted
    assert "line:85%" in adjusted
    assert "line:90%" not in adjusted


def test_subtitle_entries_deduplicate_legacy_ai_srt_and_mark_ai_generated(tmp_path: Path) -> None:
    from ab_monitor.playback.subtitles import SubtitleService

    video = tmp_path / "Episode 01.mkv"
    video.write_bytes(b"video")
    ai_ass = tmp_path / "[aniplayer生成]Episode 01.chs&jpn.ass"
    ai_srt = tmp_path / "[aniplayer生成]Episode 01.chs&jpn.srt"
    fansub_ass = tmp_path / "Episode 01.chs.ass"
    ai_ass.write_text("[Script Info]\n", encoding="utf-8")
    ai_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n", encoding="utf-8")
    fansub_ass.write_text("[Script Info]\n", encoding="utf-8")

    service = SubtitleService.__new__(SubtitleService)
    service._observe = lambda fn: fn()  # type: ignore[method-assign]
    service.ensure_media_file_path = lambda p: p  # type: ignore[method-assign]
    service._streams = lambda _p: []  # type: ignore[method-assign]
    service.execution = None  # type: ignore[assignment]

    class _Files:
        def resolve(self, p: Path, strict: bool = False) -> Path:
            return p.resolve(strict=strict)

        def stat(self, p: Path):
            return p.stat()

    class _LocalFiles:
        def paths(self, parent: Path, execution=None):
            return tuple(sorted(parent.iterdir()))

    class _Writes:
        def identity(self, p: Path, execution=None):
            st = p.stat()
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)

    service.files = _Files()  # type: ignore[assignment]
    service.local_files = _LocalFiles()  # type: ignore[assignment]
    service.writes = _Writes()  # type: ignore[assignment]
    service._local_path = lambda _parent, p: p.resolve()  # type: ignore[method-assign]

    entries = service.subtitle_entries_for_video_payload({"file": {"path": str(video)}, "episode": 1})
    names = [e["name"] for e in entries]
    assert ai_ass.name in names
    assert ai_srt.name not in names
    assert fansub_ass.name in names

    ai_entry = next(e for e in entries if e["name"] == ai_ass.name)
    fansub_entry = next(e for e in entries if e["name"] == fansub_ass.name)
    assert ai_entry["ai_generated"] is True
    assert ai_entry["render_mode"] == "track"
    assert ai_entry["high_fidelity"] is False
    assert fansub_entry["ai_generated"] is False
    assert fansub_entry["render_mode"] == "burn"
    assert fansub_entry["high_fidelity"] is True
