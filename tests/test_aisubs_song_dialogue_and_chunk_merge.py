"""Regression tests for:
1. ASR sequential chunk overlap splicing (speaker ID reset across 10-min chunks,
   pause/punctuation cut, continuous speech sequence alignment, zero false overlap_id);
2. NCM-AFP time-locked song origin & boundary refinement (extending dialogue-covered
   song tails & intros while leaving clean song edges intact, plus legacy enrichment);
3. Concurrent top-track song lyrics + bottom-track character dialogue:
   - LRC parsing & inline Japanese ruby stripping;
   - Aligned LRC lyric track injection when foreground dialogue masks singing in ASR;
   - Preventing high-trust ONNX acoustic intervals from stamping concurrent character
     dialogue as OP_JP/OP_CN while preserving single-singer/duet song lyrics;
   - Simultaneous top OP_CN/OP_JP + bottom CN/JP ASS rendering without collision.
"""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from ab_monitor.acoustic.ncm_afp import (
    RecognizedSong,
    check_netease_song_has_lyrics,
    get_cached_netease_song_lrc,
    parse_lrc_lines,
    recognize_interval_song,
    strip_lyric_ruby,
)
from ab_monitor.acoustic.service import AcousticService
from ab_monitor.acoustic.song_boundaries import refine_song_interval_boundaries
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.aisubs.asr import AsrChunkResult, WordTiming, merge_chunk_results
from ab_monitor.aisubs.lrc_align import inject_aligned_song_lyrics
from ab_monitor.aisubs.oped import ROLE_OP, resolve_cue_roles
from ab_monitor.aisubs.subtitle_output import build_bilingual_ass
from ab_monitor.aisubs.timeline import build_cues
from ab_monitor.aisubs.translation import _same_speaker_continuations
from ab_monitor.repositories.state import StateRepository

# ------------------------------------------------------------------ 1. ASR chunk overlap splicing


def test_chunk_overlap_splice_eliminates_duplicate_truncation_and_false_overlap() -> None:
    """Reproduces the 600s (10:01) chunk boundary with ElevenLabs per-chunk speaker reset."""
    chunk0 = AsrChunkResult(
        offset=0.0,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(599.00, 599.48, "イカナツ", "speaker_3"),
            WordTiming(599.48, 599.78, "さんの", "speaker_3"),
            WordTiming(599.80, 600.16, "愛情", "speaker_3"),
            WordTiming(600.18, 600.52, "があった", "speaker_3"),
            WordTiming(600.52, 600.62, "か", "speaker_3"),
            WordTiming(600.62, 600.76, "ら", "speaker_3"),
            WordTiming(600.76, 600.76, "、", "speaker_3"),
            # Truncated tail right at chunk0 end (602.0s)
            WordTiming(601.30, 601.44, "き", "speaker_3"),
            WordTiming(601.44, 601.48, "っ", "speaker_3"),
            WordTiming(601.48, 601.68, "と", "speaker_3"),
            WordTiming(601.68, 601.86, "こ", "speaker_3"),
            WordTiming(601.86, 601.98, "の", "speaker_3"),
            WordTiming(601.98, 601.98, "子", "speaker_3"),
            WordTiming(601.98, 601.98, "-", "speaker_3"),
        ],
    )
    # Chunk 1 overlaps [600.5, 602.0] and resets diarization numbering to speaker_0
    chunk1 = AsrChunkResult(
        offset=600.5,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(600.54, 600.62, "か", "speaker_0"),
            WordTiming(600.62, 600.76, "ら", "speaker_0"),
            WordTiming(600.76, 600.76, "、", "speaker_0"),
            WordTiming(601.30, 601.40, "き", "speaker_0"),
            WordTiming(601.42, 601.48, "っ", "speaker_0"),
            WordTiming(601.48, 601.66, "と", "speaker_0"),
            WordTiming(601.68, 601.78, "こ", "speaker_0"),
            WordTiming(601.80, 601.90, "ん", "speaker_0"),
            WordTiming(601.90, 601.98, "な", "speaker_0"),
            WordTiming(601.98, 602.16, "に", "speaker_0"),
            WordTiming(602.16, 602.34, "育", "speaker_0"),
            WordTiming(602.36, 602.44, "っ", "speaker_0"),
            WordTiming(602.44, 602.52, "た", "speaker_0"),
            WordTiming(602.52, 602.58, "ん", "speaker_0"),
            WordTiming(602.58, 602.72, "で", "speaker_0"),
            WordTiming(602.72, 602.82, "す", "speaker_0"),
            WordTiming(602.82, 602.98, "よ", "speaker_0"),
            WordTiming(602.98, 602.98, "。", "speaker_0"),
        ],
    )
    words, _ = merge_chunk_results([chunk0, chunk1], overlap_seconds=1.5)
    cues = build_cues(words, total_duration=1200.0)
    texts = [c["text"] for c in cues]
    assert texts == [
        "イカナツさんの愛情があったから、",
        "きっとこんなに育ったんですよ。",
    ]
    assert all(not c.get("overlap_id") for c in cues)
    assert cues[0]["end"] < cues[1]["start"]


def test_chunk_overlap_splice_continuous_mid_sentence_keeps_single_cue() -> None:
    """Continuous rapid speech with no pause across the chunk boundary aligns cleanly and avoids splitting."""
    chunk0 = AsrChunkResult(
        offset=0.0,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(600.20, 600.50, "今日", "speaker_2"),
            WordTiming(600.52, 600.80, "は", "speaker_2"),
            WordTiming(600.82, 601.10, "とても", "speaker_2"),
            WordTiming(601.12, 601.40, "いい", "speaker_2"),
            WordTiming(601.42, 601.72, "天気", "speaker_2"),
            WordTiming(601.74, 601.98, "で", "speaker_2"),
        ],
    )
    chunk1 = AsrChunkResult(
        offset=600.5,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(600.54, 600.80, "は", "speaker_0"),
            WordTiming(600.82, 601.10, "とても", "speaker_0"),
            WordTiming(601.12, 601.40, "いい", "speaker_0"),
            WordTiming(601.42, 601.72, "天気", "speaker_0"),
            WordTiming(601.74, 602.05, "です", "speaker_0"),
            WordTiming(602.05, 602.30, "ね。", "speaker_0"),
        ],
    )
    words, _ = merge_chunk_results([chunk0, chunk1], overlap_seconds=1.5)
    cues = build_cues(words, total_duration=1200.0)
    assert len(cues) == 1
    assert cues[0]["text"] == "今日はとてもいい天気ですね。"
    assert not cues[0].get("overlap_id")


def test_chunk_overlap_splice_dedupes_utterance_contained_inside_overlap() -> None:
    """Reproduces the 1201s (20:01) boundary where a complete short line sits inside [1201.0, 1202.5]."""
    chunk1 = AsrChunkResult(
        offset=600.5,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(1201.43, 1201.70, "も、", "speaker_3"),
            WordTiming(1201.72, 1202.35, "もうやだ。", "speaker_3"),
        ],
    )
    chunk2 = AsrChunkResult(
        offset=1201.0,
        duration=602.0,
        planned_duration=602.0,
        language="ja",
        text="",
        words=[
            WordTiming(1201.44, 1202.36, "もうやだ。", "speaker_0"),
            WordTiming(1204.44, 1206.08, "もう嫌だあ！", "speaker_0"),
        ],
    )
    words, _ = merge_chunk_results([chunk1, chunk2], overlap_seconds=1.5)
    cues = build_cues(words, total_duration=1800.0)
    assert len(cues) == 2
    assert cues[0]["text"] in {"も、もうやだ。", "もうやだ。"}
    assert cues[1]["text"] == "もう嫌だあ！"
    assert all(not c.get("overlap_id") for c in cues)


# ------------------------------------------------------------------ 2. NCM-AFP origin, LRC & boundary refinement


def test_lrc_parser_strips_inline_furigana_and_credits() -> None:
    assert strip_lyric_ruby("遠(とお)い空(そら)に 星（ほし）が落(お)ちて") == "遠い空に 星が落ちて"
    # Keep non-kana English parenthetical text intact.
    assert strip_lyric_ruby("Fly away (Yeah)") == "Fly away (Yeah)"
    raw = (
        "[00:00.00]作词 : Test\n"
        "[00:15.870]遠(とお)い空(そら)に 星(ほし)が落(お)ちて\n"
        "[00:23.460]君(きみ)はそれを 綺麗(きれい)と言(い)った\n"
        "[03:50.00]~END~\n"
    )
    parsed = parse_lrc_lines(raw)
    assert parsed == [
        {"t": 15.87, "text": "遠い空に 星が落ちて"},
        {"t": 23.46, "text": "君はそれを 綺麗と言った"},
    ]


def test_recognize_interval_song_computes_verified_origin_and_caches_lrc(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"fake")
    dummy_pcm = np.ones(8000 * 9, dtype=np.float32) * 0.1
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.extract_clip_pcm", lambda *a, **kw: dummy_pcm)
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.encode_fingerprint", lambda pcm: ("fp", 120, 9))

    probed_positions: list[float] = []

    def fake_extract(_ff: str, _vp: Path, start: float, _dur: int, **_kw: Any) -> Any:
        probed_positions.append(start)
        return dummy_pcm

    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.extract_clip_pcm", fake_extract)

    true_origin = 489.06

    def fake_match(_fp: str, _dur: int, **_kw: Any) -> RecognizedSong:
        pos = probed_positions[-1]
        return RecognizedSong(
            song_id=28481580,
            title="ERASE",
            artists="blue drops",
            album="Final",
            cover_url="",
            netease_url="https://music.163.com/#/song?id=28481580",
            start_offset_ms=round((pos - true_origin) * 1000),
            duration_ms=251226,
        )

    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", fake_match)
    matched = recognize_interval_song("ffmpeg", video, 508.56, 551.76)
    assert matched is not None
    assert matched.song_origin_sec == pytest.approx(true_origin, abs=0.05)

    # Verify check_netease_song_has_lyrics also populates timestamped LRC cache.
    class _FakeOpener:
        def open(self, _req: Any, timeout: float = 6.0) -> Any:
            del timeout
            payload = {
                "code": 200,
                "lrc": {
                    "lyric": (
                        "[00:15.870]遠(とお)い空(そら)に 星(ほし)が落(お)ちて\n"
                        "[00:23.460]君(きみ)はそれを 綺麗(きれい)と言(い)った\n"
                    )
                },
            }
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

    assert check_netease_song_has_lyrics(28481580, opener=_FakeOpener()) is True
    cached_lrc = get_cached_netease_song_lrc(28481580)
    assert len(cached_lrc) == 2
    assert cached_lrc[0] == {"t": 15.87, "text": "遠い空に 星が落ちて"}


def test_refine_song_interval_boundaries_extends_dialogue_covered_tail_and_intro(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """Reproduces 508.56..551.76s ONNX interval whose true song runs 500..591s with a loud shout dip around 578s."""
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"fake")
    dummy_pcm = np.ones(8000 * 6, dtype=np.float32) * 0.1
    true_origin = 489.06
    song = RecognizedSong(
        song_id=28481580,
        title="ERASE",
        artists="blue drops",
        album="Final",
        cover_url="",
        netease_url="https://music.163.com/#/song?id=28481580",
        start_offset_ms=31600,
        duration_ms=251226,
        song_origin_sec=true_origin,
    )
    last_pos = [0.0]

    def fake_extract(_ff: str, _vp: Path, start: float, dur: int, **_kw: Any) -> Any:
        last_pos[0] = start
        return dummy_pcm[: 8000 * dur]

    def fake_match(_fp: str, _dur: int, **_kw: Any) -> RecognizedSong | None:
        pos = last_pos[0]
        # Song is audible from 500s to 591s, with a brief loud shouting dropout around 575..580s.
        if 575.0 <= pos <= 580.0:
            return None
        if 499.0 <= pos <= 588.5:
            return RecognizedSong(
                song_id=28481580,
                title="ERASE",
                artists="blue drops",
                album="Final",
                cover_url="",
                netease_url="https://music.163.com/#/song?id=28481580",
                start_offset_ms=round((pos - true_origin) * 1000),
            )
        return None

    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.extract_clip_pcm", fake_extract)
    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.encode_fingerprint", lambda pcm: ("fp", 100, 6))
    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.match_netease_fingerprint", fake_match)

    ref_s, ref_e, changed = refine_song_interval_boundaries(
        "ffmpeg",
        video,
        508.56,
        551.76,
        3028.0,
        song,
        source="onnx_interval",
    )
    assert changed is True
    assert 499.0 <= ref_s <= 502.0
    assert 589.0 <= ref_e <= 592.0


def test_refine_song_interval_boundaries_leaves_clean_song_unchanged(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """Clean ED starting at origin=2800.0 and ending at 3019.44 exits immediately without altering bounds."""
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"fake")
    dummy_pcm = np.ones(8000 * 6, dtype=np.float32) * 0.1
    ed_song = RecognizedSong(
        song_id=28481591,
        title="always smiling",
        artists="blue drops",
        album="Final",
        cover_url="",
        netease_url="https://music.163.com/#/song?id=28481591",
        start_offset_ms=0,
        song_origin_sec=2800.0,
    )
    probes = [0]

    def fake_extract(_ff: str, _vp: Path, _start: float, _dur: int, **_kw: Any) -> Any:
        probes[0] += 1
        return dummy_pcm

    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.extract_clip_pcm", fake_extract)
    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.encode_fingerprint", lambda pcm: ("fp", 50, 6))
    monkeypatch.setattr("ab_monitor.acoustic.song_boundaries.match_netease_fingerprint", lambda *a, **kw: None)

    ref_s, ref_e, changed = refine_song_interval_boundaries(
        "ffmpeg",
        video,
        2800.08,
        3019.44,
        3028.0,
        ed_song,
        source="onnx_interval",
    )
    assert changed is False
    assert (ref_s, ref_e) == (2800.08, 3019.44)
    assert probes[0] <= 2


def test_acoustic_service_enriches_legacy_record_and_exposes_lrc_for_aisubs(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        video = tmp_path / "movie.mkv"
        video.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(video, (old_ts, old_ts))
        fk = file_fingerprint_key(video)
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        # Legacy v5 record: recognized via ncm_afp, truncated at 551.76, missing boundary_refined & lyrics_lrc
        svc.store.save_episode(fk, {
            "file_key": fk,
            "bangumi_id": 1000000291,
            "episode": 1.0,
            "path": str(video),
            "duration": 3028.0,
            "analyzer_version": 5,
            "detector_backend": "onnx_interval",
            "songs_recognized": True,
            "segments": [{
                "kind": "op",
                "start": 508.56,
                "end": 551.76,
                "confidence": 0.961,
                "source": "onnx_interval",
                "song_source": "ncm_afp",
                "badge_visible": True,
                "lyrics_verified": True,
                "song": {
                    "song_id": 28481580,
                    "title": "ERASE",
                    "artists": "blue drops",
                    "album": "Final",
                    "cover_url": "",
                    "netease_url": "https://music.163.com/#/song?id=28481580",
                    "start_offset_ms": 31600,
                },
            }],
        })
        enriched_song = RecognizedSong(
            song_id=28481580,
            title="ERASE",
            artists="blue drops",
            album="Final",
            cover_url="",
            netease_url="https://music.163.com/#/song?id=28481580",
            start_offset_ms=31600,
            duration_ms=251226,
            song_origin_sec=489.06,
        )
        monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", lambda *a, **kw: enriched_song)
        monkeypatch.setattr("ab_monitor.acoustic.service.check_netease_song_has_lyrics", lambda *a, **kw: True)
        monkeypatch.setattr("ab_monitor.acoustic.service.get_cached_netease_song_lyrics", lambda _sid: "遠い空に 星が落ちて\n君はそれを 綺麗と言った")
        monkeypatch.setattr("ab_monitor.acoustic.service.get_cached_netease_song_lrc", lambda _sid: [
            {"t": 15.87, "text": "遠い空に 星が落ちて"},
            {"t": 23.46, "text": "君はそれを 綺麗と言った"},
        ])
        monkeypatch.setattr("ab_monitor.acoustic.service.refine_song_interval_boundaries", lambda *a, **kw: (500.56, 591.0, True))

        assert svc.enrich_episode_song_details(video) is True
        # Second call is a no-op because boundary_refined=True
        assert svc.enrich_episode_song_details(video) is False
        auth, intervals = svc.episode_scan_for_video(video)
        assert auth is True
        assert len(intervals) == 1
        assert intervals[0]["start"] == 500.56
        assert intervals[0]["end"] == 591.0
        assert intervals[0]["song_origin_sec"] == 489.06
        assert len(intervals[0]["lyrics_lrc"]) == 2
    finally:
        repo.engine.dispose()


# ------------------------------------------------------------------ 3. Simultaneous top lyrics + bottom dialogue


def test_concurrent_song_injects_top_lyrics_and_keeps_character_dialogue_at_bottom() -> None:
    """When characters speak over an insert/OP song, aligned LRC renders on top (OP_CN/OP_JP)
    while character dialogue stays on bottom (CN/JP) simultaneously!
    """
    dialogue_cues = [
        {"id": "s0001", "start": 505.40, "end": 507.32, "text": "ねえねえ、何食べに行くの？", "speaker": "speaker_3"},
        {"id": "s0002", "start": 507.36, "end": 509.14, "text": "あ、私が行く！", "speaker": "speaker_4"},
        {"id": "s0003", "start": 509.16, "end": 510.04, "text": "帰りなさい！", "speaker": "speaker_4"},
        {"id": "s0004", "start": 518.58, "end": 519.64, "text": "動物園！", "speaker": "speaker_1"},
        {"id": "s0005", "start": 521.00, "end": 522.50, "text": "しめさば！", "speaker": "speaker_1"},
        {"id": "s0006", "start": 528.16, "end": 528.86, "text": "お前ら、", "speaker": "speaker_0"},
        {"id": "s0007", "start": 548.44, "end": 551.04, "text": "やっぱり痛いのがデートなんだ。", "speaker": "speaker_4"},
        {"id": "s0008", "start": 551.68, "end": 553.22, "text": "違う！", "speaker": "speaker_0"},
    ]
    acoustic_intervals = [{
        "kind": "op",
        "start": 500.56,
        "end": 591.0,
        "confidence": 0.961,
        "source": "onnx_interval",
        "song_title": "ERASE",
        "song_origin_sec": 489.06,
        "lyrics_ref": "遠い空に 星が落ちて\n君はそれを 綺麗と言った\n手を伸ばして つかみたいと\n願っていた 夢も消えた",
        "lyrics_lrc": [
            {"t": 15.87, "text": "遠い空に 星が落ちて"},
            {"t": 23.46, "text": "君はそれを 綺麗と言った"},
            {"t": 31.03, "text": "手を伸ばして つかみたいと"},
            {"t": 38.57, "text": "願っていた 夢も消えた"},
            {"t": 46.07, "text": "光の中で 僕が見つけた"},
            {"t": 61.33, "text": "ケシゴムみたいに 嫌なことだけを"},
            # Verse 2 after 591s must NOT be injected!
            {"t": 106.59, "text": "眠ることは できなくても"},
        ],
    }]

    merged_cues = inject_aligned_song_lyrics(dialogue_cues, acoustic_intervals, total_duration=3028.0)
    lrc_cues = [c for c in merged_cues if c.get("lyric_source") == "ncm_lrc"]
    asr_cues = [c for c in merged_cues if c.get("lyric_source") != "ncm_lrc"]
    # 6 lines inside [500.56, 591.0] injected; Verse 2 (595.65s) excluded!
    assert len(lrc_cues) == 6
    assert len(asr_cues) == len(dialogue_cues)
    assert lrc_cues[0]["start"] == pytest.approx(504.93, abs=0.02)
    assert lrc_cues[0]["text"] == "遠い空に 星が落ちて"
    assert lrc_cues[-1]["start"] == pytest.approx(550.39, abs=0.02)

    # Top lyrics do not trigger false dialogue continuation pointers across characters.
    conts = _same_speaker_continuations(merged_cues)
    assert all(merged_cues[idx]["lyric_source"] != "ncm_lrc" for idx, c in enumerate(merged_cues) if c["id"] in conts and "lyric_source" in merged_cues[idx])

    # Role resolution locks LRC cues to OP while keeping ALL spoken character lines as dialogue!
    roles = resolve_cue_roles(
        merged_cues,
        total_duration=3028.0,
        glossary={"oped_analyzed": True},
        acoustic_intervals=acoustic_intervals,
    )
    for c in lrc_cues:
        assert roles.get(c["id"]) == ROLE_OP
    for c in asr_cues:
        assert c["id"] not in roles

    # Render ASS and verify simultaneous top OP_CN/OP_JP + bottom CN/JP!
    render_cues = [dict(c, role=roles.get(c["id"], "")) for c in merged_cues]
    translations = {c["id"]: f"中:{c['text']}" for c in render_cues}
    ass_text = build_bilingual_ass(render_cues, translations, title="Test")
    assert ",OP_JP,," in ass_text and ",OP_CN,," in ass_text
    assert ",JP,," in ass_text and ",CN,," in ass_text
    # Spoken dialogue line MUST be bottom CN/JP, never top OP_CN/OP_JP!
    for line in ass_text.splitlines():
        if "あ、私が行く！" in line:
            assert (",JP,," in line or ",CN,," in line) and ",OP_JP,," not in line and ",OP_CN,," not in line
        if "遠い空に 星が落ちて" in line:
            assert ",OP_JP,," in line or ",OP_CN,," in line


def test_high_trust_onnx_interval_without_lrc_still_protects_multi_speaker_dialogue() -> None:
    """Even when NetEase LRC is unavailable, multi-speaker character dialogue inside a high-trust
    ONNX song interval must NOT be blindly relabeled as OP_JP/OP_CN.
    """
    dialogue_cues = [
        {"id": "s0154", "start": 507.36, "end": 509.14, "text": "あ、私が行く！", "speaker": "speaker_4"},
        {"id": "s0155", "start": 509.16, "end": 510.04, "text": "帰りなさい！", "speaker": "speaker_4"},
        {"id": "s0156", "start": 518.58, "end": 519.64, "text": "動物園！", "speaker": "speaker_1"},
        {"id": "s0158", "start": 521.00, "end": 522.50, "text": "しめさば！", "speaker": "speaker_1"},
        {"id": "s0162", "start": 528.16, "end": 528.86, "text": "お前ら、", "speaker": "speaker_0"},
        {"id": "s0168", "start": 548.44, "end": 551.04, "text": "やっぱり痛いのがデートなんだ。", "speaker": "speaker_4"},
    ]
    intervals = [{
        "kind": "op",
        "start": 502.0,
        "end": 591.0,
        "confidence": 0.96,
        "source": "onnx_interval",
        "lyrics_ref": "遠い空に 星が落ちて\n君はそれを 綺麗と言った\n手を伸ばして つかみたいと",
    }]
    roles = resolve_cue_roles(dialogue_cues, total_duration=3028.0, acoustic_intervals=intervals)
    assert roles == {}


def test_lrc_injection_skips_when_asr_already_transcribed_song_lyrics() -> None:
    """When ASR already captured the clean song lyrics, LRC injection must NOT duplicate them."""
    asr_song_cues = [
        {"id": "s0001", "start": 504.9, "end": 511.5, "text": "遠い空に星が落ちて", "speaker": "speaker_6"},
        {"id": "s0002", "start": 512.5, "end": 519.0, "text": "君はそれを綺麗と言った", "speaker": "speaker_6"},
        {"id": "s0003", "start": 520.1, "end": 526.8, "text": "手を伸ばしてつかみたいと", "speaker": "speaker_6"},
    ]
    intervals = [{
        "kind": "op",
        "start": 500.56,
        "end": 591.0,
        "confidence": 0.96,
        "source": "onnx_interval",
        "song_origin_sec": 489.06,
        "lyrics_ref": "遠い空に 星が落ちて\n君はそれを 綺麗と言った\n手を伸ばして つかみたいと",
        "lyrics_lrc": [
            {"t": 15.87, "text": "遠い空に 星が落ちて"},
            {"t": 23.46, "text": "君はそれを 綺麗と言った"},
            {"t": 31.03, "text": "手を伸ばして つかみたいと"},
        ],
    }]
    merged = inject_aligned_song_lyrics(asr_song_cues, intervals, total_duration=3028.0)
    assert len(merged) == 3
    assert all(c.get("lyric_source") != "ncm_lrc" for c in merged)
    # And high-trust ONNX still tags real single-singer ASR song lyrics as OP!
    roles = resolve_cue_roles(merged, total_duration=3028.0, acoustic_intervals=intervals)
    assert roles == {"s0001": ROLE_OP, "s0002": ROLE_OP, "s0003": ROLE_OP}
