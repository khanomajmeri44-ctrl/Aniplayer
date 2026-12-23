"""Focused regression tests for Phase 1 acoustic upgrades (Tier 1 metadata, unwindowed Tier 2, canonical ID)."""
from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from backend.ab_monitor.acoustic.analyzer import (
    SAMPLE_RATE,
    AcousticAnalysisResult,
    AcousticSegment,
    _compute_features,
    _merge_tier1_and_cross,
    encode_compact_fingerprint,
    match_cross_episode_oped,
)
from backend.ab_monitor.acoustic.metadata_truth import (
    classify_ass_style,
    classify_chapter_title,
    extract_chapter_segments,
    parse_ass_song_segments,
)
from backend.ab_monitor.acoustic.ncm_afp import RecognizedSong
from backend.ab_monitor.acoustic.service import ANALYZER_VERSION, AcousticService
from backend.ab_monitor.repositories.state import StateRepository


def _make_rich_music(seconds: float, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    # Structured time-varying chord progression so diagonal similarity peaks sharply at exact alignment.
    sig = np.zeros(n, dtype=np.float32)
    seg_len = SAMPLE_RATE * 2
    for offset in range(0, n, seg_len):
        end = min(n, offset + seg_len)
        tt = t[offset:end]
        f0 = float(rng.choice([196.0, 220.0, 246.9, 261.6, 293.7, 329.6, 392.0]))
        f1 = f0 * float(rng.choice([1.25, 1.5, 2.0, 2.5]))
        f2 = f0 * float(rng.choice([3.0, 4.0, 5.0]))
        sig[offset:end] = (
            0.22 * np.sin(2.0 * math.pi * f0 * tt)
            + 0.16 * np.sin(2.0 * math.pi * f1 * tt)
            + 0.12 * np.sin(2.0 * math.pi * f2 * tt)
        )
    return sig


def _make_noise_speech(seconds: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SAMPLE_RATE)
    return (rng.standard_normal(n).astype(np.float32) * 0.08)


def test_chapter_title_and_ass_style_classification() -> None:
    assert classify_chapter_title("Intro") == "op"
    assert classify_chapter_title("Opening Theme") == "op"
    assert classify_chapter_title("オープニング") == "op"
    assert classify_chapter_title("片头曲") == "op"
    assert classify_chapter_title("Credits") == "ed"
    assert classify_chapter_title("エンディング") == "ed"
    assert classify_chapter_title("Insert Song") == "lyric"
    assert classify_chapter_title("挿入歌") == "lyric"
    # Non-song structural chapters must never be classified as songs.
    assert classify_chapter_title("Prologue") is None
    assert classify_chapter_title("Avant") is None
    assert classify_chapter_title("Part A") is None
    assert classify_chapter_title("Preview") is None
    assert classify_chapter_title("アバン") is None

    assert classify_ass_style("OPJP") == "op"
    assert classify_ass_style("OP-CN") == "op"
    assert classify_ass_style("ED_Romaji") == "ed"
    assert classify_ass_style("Insert_Lyric") == "lyric"
    assert classify_ass_style("Dialogue") is None
    assert classify_ass_style("Default") is None
    assert classify_ass_style("Sign_Title") is None


def test_parse_ass_song_segments_and_skip_self_generated() -> None:
    ass_lines = [
        "[Script Info]",
        "Title: Fansub Release",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        # Bilingual OP cues (same timestamps for JP + CN) spanning 62s..145s with a 10s instrumental bridge
        "Dialogue: 0,0:01:02.00,0:01:08.00,OPJP,,0,0,0,,Line 1 JP",
        "Dialogue: 0,0:01:02.00,0:01:08.00,OPCN,,0,0,0,,Line 1 CN",
        "Dialogue: 0,0:01:12.00,0:01:22.00,OPJP,,0,0,0,,Line 2 JP",
        "Dialogue: 0,0:01:32.00,0:01:48.00,OPJP,,0,0,0,,Line 3 JP",
        "Dialogue: 0,0:01:55.00,0:02:25.00,OPJP,,0,0,0,,Line 4 JP",
        # Ordinary dialogue should be ignored
        "Dialogue: 0,0:03:00.00,0:03:50.00,Default,,0,0,0,,Hello world",
    ]
    segs = parse_ass_song_segments("\n".join(ass_lines), duration=1420.0)
    assert len(segs) == 1
    assert segs[0].kind == "op"
    assert segs[0].source == "ass_style"
    assert segs[0].start == 62.0
    assert segs[0].end == 145.0

    # AniPlayer self-generated AI subtitles must be skipped to prevent self-looping.
    self_gen = "[Script Info]\nTitle: [aniplayer生成] Ep 9\n" + "\n".join(ass_lines[2:])
    assert parse_ass_song_segments(self_gen, duration=1420.0) == []


def test_extract_chapter_segments_from_ffprobe(tmp_path: Path) -> None:
    vid = tmp_path / "ep09.mkv"
    vid.write_bytes(b"fake-mkv")
    fake_json = json.dumps({
        "chapters": [
            {"start_time": "0.0", "end_time": "59.0", "tags": {"title": "Prologue"}},
            {"start_time": "59.0", "end_time": "149.0", "tags": {"title": "Intro"}},
            {"start_time": "149.0", "end_time": "1334.0", "tags": {"title": "Episode"}},
            {"start_time": "1334.0", "end_time": "1420.0", "tags": {"title": "Credits"}},
        ]
    }).encode("utf-8")
    with patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=fake_json, stderr=b"")):
        segs = extract_chapter_segments("ffmpeg", vid, duration=1420.44)
    assert [(s.kind, s.start, s.end, s.source) for s in segs] == [
        ("op", 59.0, 149.0, "chapter"),
        ("ed", 1334.0, 1420.0, "chapter"),
    ]


def test_silence_masking_prevents_pre_op_bleed_and_unwindowed_late_op_matches() -> None:
    """Silence before OP must stay zero in fingerprint, and Ep 1 OP played at 85% still labels as 'op'."""
    op_audio = _make_rich_music(60.0, seed=42)

    # Peer episode (Ep 2): 20s silence -> 60s OP (20..80s) -> 320s dialogue = 400s total.
    ep2_pcm = np.concatenate([
        np.zeros(20 * SAMPLE_RATE, dtype=np.float32),
        op_audio,
        _make_noise_speech(320.0, seed=101),
    ])
    fp2, _ = _compute_features(ep2_pcm)
    # Leading 20s silence steps must be exact zero vectors so silence never correlates!
    assert int(np.count_nonzero(fp2[:35])) == 0
    fp2_b64 = encode_compact_fingerprint(fp2)

    # Target episode (Ep 1): 310s dialogue -> 20s silence -> 60s OP at 330..390s (82.5..97.5%!) -> 10s silence.
    ep1_pcm = np.concatenate([
        _make_noise_speech(310.0, seed=202),
        np.zeros(20 * SAMPLE_RATE, dtype=np.float32),
        op_audio,
        np.zeros(10 * SAMPLE_RATE, dtype=np.float32),
    ])
    fp1, _ = _compute_features(ep1_pcm)
    fp1_b64 = encode_compact_fingerprint(fp1)

    matched = match_cross_episode_oped(
        fp1_b64,
        int(fp1.shape[0]),
        400.0,
        peers=[("ep2_key", fp2_b64, int(fp2.shape[0]), 400.0)],
    )
    assert len(matched) == 1
    seg = matched[0]
    # Even though OP played at 330..390s (end of Ep 1), peer Ep 2 has it at 20..80s -> still labeled "op"!
    assert seg.kind == "op"
    assert seg.cross_verified is True
    # Silence masking keeps start tight to real 330.0s onset (no 5-10s pre-OP silence bleed!).
    assert abs(seg.start - 330.0) <= 2.0
    assert abs(seg.end - 390.0) <= 2.0


def test_merge_tier1_and_cross_preserves_exact_chapter_bounds() -> None:
    t1 = [AcousticSegment(kind="op", start=59.0, end=149.0, confidence=0.99, source="chapter")]
    t2 = [
        AcousticSegment(
            kind="op",
            start=56.5,
            end=150.5,
            confidence=0.94,
            source="cross_episode",
            matched_peer="ep8",
            peer_start=2.0,
            peer_end=92.0,
            cross_verified=True,
        )
    ]
    merged = _merge_tier1_and_cross(t1, t2)
    assert len(merged) == 1
    assert merged[0].start == 59.0
    assert merged[0].end == 149.0
    assert merged[0].source == "chapter"
    assert merged[0].cross_verified is True
    assert merged[0].matched_peer == "ep8"


def test_canonical_series_id_unification_and_incremental_op_first_save(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        _run_canonical_and_incremental_assertions(tmp_path, repo)
    finally:
        repo.engine.dispose()


def _run_canonical_and_incremental_assertions(tmp_path: Path, repo: StateRepository) -> None:
    video = tmp_path / "ep09.mkv"
    video.write_bytes(b"0" * (16 * 1024 * 1024))

    fake_item = {"id": 4056, "bangumi_subject_id": 646154, "title": "Test Anime"}

    class FakePlaybackSources:
        def status_item_by_id(self, identifier: int) -> dict | None:
            return fake_item if identifier == 4056 else None

        def video_payload(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str) -> dict:
            return {
                "ok": True,
                "item": fake_item,
                "file": {"path": str(video)},
            }

        def ensure_media_file_path(self, path: Path) -> Path:
            return path

    runtime = SimpleNamespace(repository=repo, playback_sources=FakePlaybackSources())
    svc = AcousticService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        transcode_dir=lambda: tmp_path / "transcode",
    )
    svc.store.update_settings(enabled=True, song_recognize_enabled=True)

    # Seed legacy series song under catalog ID 4056 (as happened before unification).
    op_song = {
        "song_id": 2748112345,
        "title": "影響力∞アイドル",
        "artists": "Test Singer",
        "album": "OP Single",
        "cover_url": "",
        "netease_url": "https://music.163.com/#/song?id=2748112345",
    }
    svc.store.save_series_song(4056, "op", op_song, source_file_key="ep5_key")

    # Scanning ep09 under subject ID 646154 with a cross-verified chapter OP must hit the 4056 alias cache!
    fake_analysis = AcousticAnalysisResult(
        duration=1420.0,
        fingerprint_b64="AAAA",
        fingerprint_steps=10,
        segments=[
            AcousticSegment(
                kind="lyric", start=700.0, end=760.0, confidence=0.80, source="vocal_dsp"
            ),
            AcousticSegment(
                kind="op",
                start=59.0,
                end=149.0,
                confidence=0.99,
                source="chapter",
                matched_peer="ep5_key",
                cross_verified=True,
            ),
        ],
    )
    with patch("backend.ab_monitor.acoustic.service.analyze_episode_audio", return_value=fake_analysis):
        rec = svc.scan_episode_file(bangumi_id=4056, episode=9.0, path=video, low_priority=False)

    assert rec["bangumi_id"] == 646154
    assert rec["analyzer_version"] in {2, ANALYZER_VERSION}
    op_seg = next(s for s in rec["segments"] if s["kind"] == "op")
    assert op_seg["song"]["title"] == "影響力∞アイドル"
    assert op_seg["song_source"] == "series_cache"

    # Now test incremental persistence + OP-first ordering when OP isn't cached yet.
    rec["segments"] = [
        {"kind": "lyric", "start": 700.0, "end": 760.0, "confidence": 0.80, "source": "vocal_dsp"},
        {"kind": "op", "start": 59.0, "end": 149.0, "confidence": 0.99, "source": "chapter"},
    ]
    rec["songs_recognized"] = False
    fk = rec["file_key"]
    svc.store.save_episode(fk, rec)

    probe_order: list[tuple[float, float]] = []
    op_saved_before_lyric = False

    def fake_recognize(ffmpeg_path: str, path: Path, start: float, end: float, **kwargs: object) -> RecognizedSong | None:
        nonlocal op_saved_before_lyric
        probe_order.append((start, end))
        if start == 59.0:
            return RecognizedSong(
                song_id=12345,
                title="Real OP",
                artists="Artist",
                album="OP",
                cover_url="",
                netease_url="https://music.163.com/#/song?id=12345",
            )
        # When the lyric probe starts, OP must ALREADY be persisted in the store for live frontend polls!
        mid_rec = svc.store.get_episode(fk)
        assert mid_rec is not None
        mid_op = next(s for s in mid_rec["segments"] if s["kind"] == "op")
        if isinstance(mid_op.get("song"), dict) and mid_op["song"]["title"] == "Real OP":
            op_saved_before_lyric = True
        return None

    with (
        patch("backend.ab_monitor.acoustic.service.recognize_interval_song", side_effect=fake_recognize),
        patch("backend.ab_monitor.acoustic.service.check_netease_song_has_lyrics", return_value=True),
    ):
        final_rec = svc.recognize_episode_songs(bangumi_id=4056, episode=9.0, path=video)

    assert probe_order == [(59.0, 149.0), (700.0, 760.0)]
    assert op_saved_before_lyric is True
    assert final_rec["songs_recognized"] is True
