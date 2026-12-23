"""Focused regression tests for Tier 3 ONNX song interval detector and service integration."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from backend.ab_monitor.acoustic.analyzer import AcousticSegment, analyze_episode_audio
from backend.ab_monitor.acoustic.backbone_features import (
    YAMNET_HOP_SAMPLES,
    YAMNET_HOP_SEC,
    YAMNET_WIN_SAMPLES,
    compute_frame_loudness_features,
)
from backend.ab_monitor.acoustic.onnx_detector import (
    DETECTOR_FILENAME,
    ENV_MODEL_DIR,
    YAMNET_FILENAME,
    assign_onnx_segment_roles,
    decode_onnx_song_intervals,
    resolve_acoustic_model_paths,
)
from backend.ab_monitor.acoustic.service import ANALYZER_VERSION, AcousticService, LocalEpisodeCandidate
from backend.ab_monitor.repositories.state import StateRepository


def test_resolve_acoustic_model_paths_explicit_and_env(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.delenv(ENV_MODEL_DIR, raising=False)  # type: ignore[attr-defined]
    assert resolve_acoustic_model_paths(tmp_path) is None

    (tmp_path / YAMNET_FILENAME).write_bytes(b"y")
    assert resolve_acoustic_model_paths(tmp_path) is None

    (tmp_path / DETECTOR_FILENAME).write_bytes(b"d")
    resolved = resolve_acoustic_model_paths(tmp_path)
    assert resolved == (tmp_path / YAMNET_FILENAME, tmp_path / DETECTOR_FILENAME)

    monkeypatch.setenv(ENV_MODEL_DIR, str(tmp_path))  # type: ignore[attr-defined]
    assert resolve_acoustic_model_paths(None) == resolved


def test_compute_frame_loudness_features_shape_and_bounds() -> None:
    n_frames = 40
    n_samples = (n_frames - 1) * YAMNET_HOP_SAMPLES + YAMNET_WIN_SAMPLES
    wav = np.zeros(n_samples, dtype=np.float32)
    wav[n_samples // 2 :] = 0.25
    feats = compute_frame_loudness_features(wav, n_frames)
    assert feats.shape == (n_frames, 2)
    assert float(feats[:, 0].min()) >= -2.5
    assert float(feats[:, 0].max()) <= 1.5
    # Loudness step at midpoint should induce positive delta_db
    assert float(feats[:, 1].max()) > 0.3


def test_decode_onnx_song_intervals_bridges_solo_and_snaps_boundaries() -> None:
    # 1440s episode @ 0.48s hop -> 3000 frames
    n = 3000
    probs = np.zeros((n, 3), dtype=np.float32)

    # OP around frames 125..312 (~60s..150s) with an 8s (~16-frame) guitar-solo dip inside
    probs[128:200, 0] = 0.92
    probs[200:215, 0] = 0.15  # 7.2s dip -> must bridge cleanly!
    probs[215:308, 0] = 0.94
    # Sharp onset/offset peaks right at 123 (~59.3s) and 310 (~149.5s)
    probs[123, 1] = 0.85
    probs[310, 2] = 0.88

    # Short 10s humming burst (20 frames) -> must be rejected (< 28s min_dur)
    probs[1000:1020, 0] = 0.95

    intervals = decode_onnx_song_intervals(probs, duration=1440.0)
    assert len(intervals) == 1
    s, e, conf = intervals[0]
    assert abs(s - (123 + 0.5) * YAMNET_HOP_SEC) < 0.05
    assert abs(e - (311 + 0.5) * YAMNET_HOP_SEC) < 0.05
    assert conf > 0.75


def test_assign_onnx_segment_roles_keeps_inserts_and_skips_tier1_overlap() -> None:
    tier1 = [AcousticSegment(kind="op", start=59.0, end=149.0, confidence=0.99, source="chapter")]
    raw = [
        (59.8, 148.1, 0.985),     # Overlaps Tier 1 OP -> skipped!
        (960.0, 1045.0, 0.930),   # Mid-episode Love Live insert song -> "lyric"
        (1330.8, 1418.2, 0.983),  # Tail ED -> "ed"
    ]
    segs = assign_onnx_segment_roles(raw, duration=1420.0, existing_oped=tier1)
    assert [(s.kind, s.start, s.end, s.source) for s in segs] == [
        ("lyric", 960.0, 1045.0, "onnx_interval"),
        ("ed", 1330.8, 1418.2, "onnx_interval"),
    ]


def test_analyze_episode_audio_uses_tier3_onnx_and_falls_back_when_absent(tmp_path: Path) -> None:
    vid = tmp_path / "ep09.mkv"
    vid.write_bytes(b"fake")
    fake_pcm = np.zeros(8000 * 60, dtype=np.float32)

    onnx_hit = [AcousticSegment(kind="op", start=59.8, end=148.1, confidence=0.985, source="onnx_interval")]
    with (
        patch("backend.ab_monitor.acoustic.analyzer.decode_episode_pcm", return_value=(fake_pcm, 1420.0)),
        patch("backend.ab_monitor.acoustic.metadata_truth.extract_metadata_song_segments", return_value=[]),
        patch("backend.ab_monitor.acoustic.onnx_detector.detect_onnx_song_segments", return_value=onnx_hit) as mock_onnx,
        patch("backend.ab_monitor.acoustic.analyzer.detect_vocal_song_segments") as mock_dsp,
    ):
        res = analyze_episode_audio("ffmpeg", vid, model_dir=tmp_path)
    assert mock_onnx.called
    assert not mock_dsp.called
    assert len(res.segments) == 1
    assert res.segments[0].source == "onnx_interval"

    # When ONNX detector returns None (weights absent), vocal_dsp fallback MUST run.
    dsp_hit = [AcousticSegment(kind="ed", start=1320.0, end=1410.0, confidence=0.80, source="vocal_dsp")]
    with (
        patch("backend.ab_monitor.acoustic.analyzer.decode_episode_pcm", return_value=(fake_pcm, 1420.0)),
        patch("backend.ab_monitor.acoustic.metadata_truth.extract_metadata_song_segments", return_value=[]),
        patch("backend.ab_monitor.acoustic.onnx_detector.detect_onnx_song_segments", return_value=None),
        patch("backend.ab_monitor.acoustic.analyzer.detect_vocal_song_segments", return_value=dsp_hit) as mock_dsp2,
    ):
        res2 = analyze_episode_audio("ffmpeg", vid, model_dir=tmp_path)
    assert mock_dsp2.called
    assert len(res2.segments) == 1
    assert res2.segments[0].source == "vocal_dsp"


def test_service_prioritizes_unscanned_before_onnx_legacy_upgrade(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        model_dir = tmp_path / "acoustic-models"
        model_dir.mkdir()
        (model_dir / YAMNET_FILENAME).write_bytes(b"y")
        (model_dir / DETECTOR_FILENAME).write_bytes(b"d")

        vid = tmp_path / "ep01.mkv"
        vid.write_bytes(b"0" * 16)
        now = time.time() - 3600

        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(
            runtime,
            ffmpeg_path=lambda: "ffmpeg",
            transcode_dir=lambda: tmp_path / "tc",
            model_dir=lambda: model_dir,
        )
        c_new = LocalEpisodeCandidate(10, "ShowA", 1, 0, "tv", vid, "k-new", now - 500, 16_000_000)
        c_v1 = LocalEpisodeCandidate(20, "ShowB", 1, 0, "tv", vid, "k-v1", now, 16_000_000)
        c_v3 = LocalEpisodeCandidate(30, "ShowC", 1, 0, "tv", vid, "k-v3", now, 16_000_000)
        existing = {
            "k-v1": {"file_key": "k-v1", "bangumi_id": 20, "analyzer_version": 1},
            "k-v3": {"file_key": "k-v3", "bangumi_id": 30, "analyzer_version": ANALYZER_VERSION},
        }

        with patch("backend.ab_monitor.acoustic.service.onnx_models_available", return_value=True):
            ordered = svc.prioritize_candidates([c_v1, c_new, c_v3], existing)
        # Unscanned k-new comes first; legacy k-v1 queued for upgrade; up-to-date k-v3 skipped!
        assert [c.file_key for c in ordered] == ["k-new", "k-v1"]

        # Without ONNX weights, legacy k-v1 is NOT re-queued.
        with patch("backend.ab_monitor.acoustic.service.onnx_models_available", return_value=False):
            ordered_no_onnx = svc.prioritize_candidates([c_v1, c_new, c_v3], existing)
        assert [c.file_key for c in ordered_no_onnx] == ["k-new"]
    finally:
        repo.engine.dispose()
        os.environ.pop(ENV_MODEL_DIR, None)


def test_decode_onnx_keeps_long_movie_ed_and_splits_back_to_back_songs() -> None:
    # 1200s clip (~2500 frames @ 0.48s hop):
    # - 100s..660s (560s continuous double-ED) with internal song transition at ~400s (p_on=0.88, brief dip p_song=0.68)
    # - 800s..890s (90s single song with a false chorus onset pulse inside) -> must NOT split!
    n = 2500
    probs = np.zeros((n, 3), dtype=np.float32)

    s1 = round(100.0 / YAMNET_HOP_SEC)
    mid = round(400.0 / YAMNET_HOP_SEC)
    e2 = round(660.0 / YAMNET_HOP_SEC)
    probs[s1:e2, 0] = 0.98
    probs[s1, 1] = 0.92
    probs[mid - 1 : mid + 2, 0] = 0.68
    probs[mid, 1] = 0.88
    probs[e2 - 1, 2] = 0.86

    # Normal 90s song with an internal onset spike -> span < 140s so MUST stay 1 interval.
    s3 = round(800.0 / YAMNET_HOP_SEC)
    e3 = round(890.0 / YAMNET_HOP_SEC)
    probs[s3:e3, 0] = 0.96
    probs[(s3 + e3) // 2, 0] = 0.70
    probs[(s3 + e3) // 2, 1] = 0.90

    intervals = decode_onnx_song_intervals(probs, duration=1200.0)
    assert len(intervals) == 3
    (a0, a1, _), (b0, b1, _), (c0, c1, _) = intervals
    # Split double-ED into two non-overlapping full-length songs (~300s + ~260s)
    assert 98.0 <= a0 <= 102.0
    assert 398.0 <= a1 <= 402.0
    assert abs(b0 - a1) < 0.05  # Seamless, zero overlap
    assert 658.0 <= b1 <= 662.0
    # 90s single song stayed intact
    assert 798.0 <= c0 <= 802.0
    assert 888.0 <= c1 <= 892.0


def test_long_movie_role_assignment_and_reconciliation_keeps_inserts_and_double_ed() -> None:
    from backend.ab_monitor.acoustic.metadata_truth import parse_ass_song_segments
    from backend.ab_monitor.acoustic.service import _reconcile_segment_roles

    # 142-minute movie (8520s): 1 OP + 7 insert songs + 2 contiguous closing-credit EDs (300s + 260s)
    raw = [
        (206.6, 289.7, 0.98),
        (1707.1, 1846.3, 0.99),
        (2409.8, 2500.6, 0.91),
        (4521.4, 4626.0, 0.99),
        (4826.6, 5035.0, 0.98),
        (6158.6, 6245.0, 0.98),
        (6259.0, 6384.2, 0.94),
        (6798.5, 6857.0, 0.99),   # Late insert song ~30 min before end -> must stay lyric!
        (7829.0, 8128.5, 0.99),   # Full-length ED 1 (300s)
        (8128.5, 8391.1, 0.97),   # Contiguous full-length ED 2 (262s)
    ]
    segs = assign_onnx_segment_roles(raw, duration=8520.0)
    assert len(segs) == 10  # Zero insert songs truncated!
    kinds = [s.kind for s in segs]
    assert kinds == ["op", "lyric", "lyric", "lyric", "lyric", "lyric", "lyric", "lyric", "ed", "ed"]

    # Reconciling after NetEase matching preserves the exact same movie OP + 7 lyrics + 2 EDs.
    seg_dicts = [
        {
            "kind": "lyric",
            "start": s.start,
            "end": s.end,
            "source": "onnx_interval",
            "badge_visible": True,
            "song": {"song_id": 100 + idx, "title": f"Track {idx}", "album": "Movie Album"},
        }
        for idx, s in enumerate(segs)
    ]
    _reconcile_segment_roles(seg_dicts, duration=8520.0)
    assert [d["kind"] for d in seg_dicts] == ["op", "lyric", "lyric", "lyric", "lyric", "lyric", "lyric", "lyric", "ed", "ed"]

    # Long-form ASS ED track (~340s) is accepted when duration >= 2700s.
    ass_lines = [
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for step in range(34):
        t0 = 7830 + step * 10
        t1 = t0 + 8
        h0, m0, s0 = t0 // 3600, (t0 % 3600) // 60, t0 % 60
        h1, m1, s1 = t1 // 3600, (t1 % 3600) // 60, t1 % 60
        ass_lines.append(f"Dialogue: 0,{h0}:{m0:02d}:{s0:02d}.00,{h1}:{m1:02d}:{s1:02d}.00,ED_JP,,0,0,0,,Line {step}")
    ass_segs = parse_ass_song_segments("\n".join(ass_lines), duration=8520.0)
    assert len(ass_segs) == 1
    assert ass_segs[0].kind == "ed"
    assert ass_segs[0].end - ass_segs[0].start > 300.0


def test_extract_yamnet_sequence_chunking_matches_single_pass() -> None:
    from backend.ab_monitor.acoustic.backbone_features import (
        FEATURE_DIM,
        extract_yamnet_sequence,
    )

    # Synthetic deterministic YAMNet stand-in: emits exact floor((len - win)/hop) + 1 frames,
    # where each frame's embedding encodes its exact sample mean so any misalignment fails immediately.
    class FakeYamnetSession:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, _outputs: list[str], feeds: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
            self.calls += 1
            w = feeds["waveform"]
            n_frames = 1 + max(0, (len(w) - YAMNET_WIN_SAMPLES) // YAMNET_HOP_SAMPLES)
            scores = np.zeros((n_frames, 521), dtype=np.float32)
            emb = np.zeros((n_frames, 1024), dtype=np.float32)
            for idx in range(n_frames):
                seg = w[idx * YAMNET_HOP_SAMPLES : idx * YAMNET_HOP_SAMPLES + YAMNET_WIN_SAMPLES]
                val = float(np.mean(seg))
                emb[idx, 0] = val
                scores[idx, 24] = val
            return scores, emb

    # 150 frames (~72s) -> 3 chunks when chunk_frames=64 vs 1 pass when chunk_frames=200
    n_target = 150
    wav = np.linspace(-0.5, 0.5, (n_target - 1) * YAMNET_HOP_SAMPLES + YAMNET_WIN_SAMPLES, dtype=np.float32)
    sess_chunked = FakeYamnetSession()
    sess_full = FakeYamnetSession()
    f_chunked = extract_yamnet_sequence(sess_chunked, wav, chunk_frames=64)
    f_full = extract_yamnet_sequence(sess_full, wav, chunk_frames=200)

    assert sess_chunked.calls == 3
    assert sess_full.calls == 1
    assert f_chunked.shape == (n_target, FEATURE_DIM)
    assert np.allclose(f_chunked, f_full, atol=1e-6)


def test_analyze_episode_audio_single_pass_16k_skips_second_decode_and_vocal_dsp(tmp_path: Path) -> None:
    from backend.ab_monitor.acoustic.analyzer import (
        StreamingCompactFingerprintAccumulator,
        _compute_compact_fingerprint,
        _downsample_16k_to_8k,
    )

    vid = tmp_path / "ep02.mkv"
    vid.write_bytes(b"fake-mkv")
    rng = np.random.default_rng(7)
    wav_16k = (rng.standard_normal(16000 * 16) * 0.2).astype(np.float32)
    fake_probs = np.zeros((125, 3), dtype=np.float32)
    onnx_hit = [AcousticSegment(kind="op", start=10.0, end=45.0, confidence=0.98, source="onnx_interval")]

    def fake_stream(
        _ffmpeg: str,
        _path: Path,
        *,
        model_dir: object = None,
        low_priority: bool = True,
        on_16k_hop: object = None,
    ) -> tuple[np.ndarray, float]:
        del model_dir, low_priority
        if callable(on_16k_hop):
            # Feed in uneven chunks to verify carry-over alignment!
            for off in range(0, len(wav_16k), 50003):
                on_16k_hop(wav_16k[off : off + 50003])
        return fake_probs, 60.0

    with (
        patch("backend.ab_monitor.acoustic.onnx_detector.onnx_models_available", return_value=True),
        patch("backend.ab_monitor.acoustic.onnx_detector.stream_onnx_song_probabilities", side_effect=fake_stream) as mock_stream,
        patch("backend.ab_monitor.acoustic.analyzer.decode_episode_pcm") as mock_8k,
        patch("backend.ab_monitor.acoustic.analyzer._compute_features") as mock_dsp_feats,
        patch("backend.ab_monitor.acoustic.metadata_truth.extract_metadata_song_segments", return_value=[]),
        patch("backend.ab_monitor.acoustic.onnx_detector.detect_onnx_song_segments", return_value=onnx_hit),
    ):
        res = analyze_episode_audio("ffmpeg", vid, model_dir=tmp_path)

    assert mock_stream.call_count == 1
    assert not mock_8k.called
    assert not mock_dsp_feats.called
    assert res.fingerprint_steps > 0
    assert len(res.segments) == 1 and res.segments[0].source == "onnx_interval"

    # Streaming fingerprint accumulator must match batch _compute_compact_fingerprint!
    acc = StreamingCompactFingerprintAccumulator()
    for off in range(0, len(wav_16k), 37777):
        acc.feed_16k(wav_16k[off : off + 37777])
    fp_stream = acc.finalize()
    fp_batch = _compute_compact_fingerprint(_downsample_16k_to_8k(wav_16k))
    assert fp_stream.shape == fp_batch.shape
    assert np.array_equal(fp_stream, fp_batch)


def test_metadata_truth_single_ffprobe_skips_embedded_ass_when_chapters_complete(tmp_path: Path) -> None:
    import json
    import subprocess

    from backend.ab_monitor.acoustic.metadata_truth import extract_metadata_song_segments

    vid = tmp_path / "ep03.mkv"
    vid.write_bytes(b"fake-mkv")
    probe_json = json.dumps({
        "chapters": [
            {"start_time": "60.0", "end_time": "150.0", "tags": {"title": "OP"}},
            {"start_time": "1320.0", "end_time": "1410.0", "tags": {"title": "ED"}},
        ],
        "streams": [{"index": 2, "codec_name": "ass", "tags": {"title": "Subs"}}],
    }).encode("utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, probe_json, b"")

    with patch("backend.ab_monitor.acoustic.metadata_truth.subprocess.run", side_effect=fake_run):
        segs = extract_metadata_song_segments("ffmpeg", vid, duration=1420.0)

    # Exactly 1 ffprobe call, ZERO embedded ASS ffmpeg demux calls!
    assert len(calls) == 1
    assert "-show_chapters" in calls[0] and "-select_streams" in calls[0]
    assert [(s.kind, s.start, s.end) for s in segs] == [("op", 60.0, 150.0), ("ed", 1320.0, 1410.0)]


def test_aisubs_acoustic_guided_gap_rescue_and_long_movie_ed_validation() -> None:
    from backend.ab_monitor.aisubs.asr import WordTiming
    from backend.ab_monitor.aisubs.oped import (
        ROLE_ED,
        find_acoustic_song_asr_gaps,
        resolve_cue_roles,
    )

    # 142-minute movie where main ASR caught dialogue up to 7800s but missed BOTH 5-min EDs (7829..8128, 8128..8391)
    # and an insert song (4521..4626), while catching lyrics in OP (206..289).
    words = [
        WordTiming(210.0, 212.0, "a"),
        WordTiming(220.0, 222.0, "b"),
        WordTiming(230.0, 232.0, "c"),
        WordTiming(240.0, 242.0, "d"),
        WordTiming(250.0, 252.0, "e"),
        WordTiming(260.0, 262.0, "f"),  # 6 words -> OP already transcribed, no rescue needed
        WordTiming(7790.0, 7795.0, "終わるよ"),
    ]
    acoustic = [
        {"kind": "op", "start": 206.6, "end": 289.7, "confidence": 0.98, "source": "onnx_interval"},
        {"kind": "lyric", "start": 4521.4, "end": 4626.0, "confidence": 0.98, "source": "onnx_interval"},
        {"kind": "ed", "start": 7829.0, "end": 8128.5, "confidence": 0.99, "source": "onnx_interval"},
        {"kind": "ed", "start": 8128.5, "end": 8391.1, "confidence": 0.97, "source": "onnx_interval"},
    ]
    gaps = find_acoustic_song_asr_gaps(words, acoustic, total_duration=8523.0)
    assert [g[0] for g in gaps] == ["lyric", "ed", "ed"]
    assert gaps[1][2] - gaps[1][1] > 290.0  # Full 5-min movie ED rescued!

    # Glossary ed_range spanning 300s in a 142-min movie is accepted by resolve_cue_roles (not dropped by 150s cap!)
    cues = [
        {"id": "s01", "start": 7830.0, "end": 7840.0, "text": "星が降る夜に"},
        {"id": "s02", "start": 7980.0, "end": 7990.0, "text": "君の名を呼ぶ"},
        {"id": "s03", "start": 8120.0, "end": 8130.0, "text": "光の中へ"},
    ]
    roles = resolve_cue_roles(
        cues,
        total_duration=8523.0,
        glossary={"ed_range": {"start_id": "s01", "end_id": "s03"}, "oped_analyzed": True},
    )
    assert roles == {"s01": ROLE_ED, "s02": ROLE_ED, "s03": ROLE_ED}


def test_aisubs_skips_blind_song_rescue_when_authoritative_onnx_found_zero_songs(tmp_path: Path) -> None:
    from backend.ab_monitor.aisubs.asr import AsrChunkResult, WordTiming
    from backend.ab_monitor.aisubs.config import AiSubsConfig
    from backend.ab_monitor.aisubs.service import AiSubtitleService

    vid = tmp_path / "ep01_no_oped.mkv"
    vid.write_bytes(b"fake")
    runtime = SimpleNamespace(repository=None, playback_sources=None)
    svc = AiSubtitleService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "artifacts",
    )
    called = False

    class _FailIfCalledClient:
        def transcribe(self, *args: object, **kwargs: object) -> AsrChunkResult:
            nonlocal called
            called = True
            raise AssertionError("Should not waste paid STT on authoritative 0-song episode")

    # 85s dialogue-free action scene in the opening 38% (100s..185s) that blind find_oped_asr_gaps WOULD trigger on!
    words = [WordTiming(10.0, 12.0, "行くぞ"), WordTiming(100.0, 102.0, "うわっ"), WordTiming(187.0, 190.0, "助かった")]
    base = [AsrChunkResult(offset=0.0, duration=1420.0, language="ja", words=words, segments=[], text="x", usage_seconds=10.0)]
    cfg = AiSubsConfig(provider="openai", api_key="k", base_url="https://example.invalid", model="m", language="ja")
    _r, _s, _c, _u, _chk, count = svc._rescue_song_gaps(
        "j1", "t1", {}, SimpleNamespace(checkpoint=lambda: None), cfg, _FailIfCalledClient(),  # type: ignore[arg-type]
        vid, {"index": 1}, 1420.0, "", "ck1", "ja", base, [],
        already_checked_offsets=set(), cost_total=0.0, usage_total=0.0,
        acoustic_intervals=[], acoustic_authoritative=True,
    )
    assert count == 0
    assert called is False


def test_adaptive_chunk_frames_idle_stamp_cache_and_netease_lyric_ref_prompt(tmp_path: Path, monkeypatch: object) -> None:
    import io
    import json

    from backend.ab_monitor.acoustic.backbone_features import ENV_CHUNK_FRAMES, resolve_adaptive_chunk_frames
    from backend.ab_monitor.acoustic.ncm_afp import check_netease_song_has_lyrics, get_cached_netease_song_lyrics
    from backend.ab_monitor.aisubs.translation import translate_batch

    # 1) Memory-adaptive chunk sizing tiers + env override
    monkeypatch.delenv(ENV_CHUNK_FRAMES, raising=False)  # type: ignore[attr-defined]
    gib = 1024 ** 3
    assert resolve_adaptive_chunk_frames(int(1.0 * gib)) == 32
    assert resolve_adaptive_chunk_frames(int(3.5 * gib)) == 64
    assert resolve_adaptive_chunk_frames(int(16.0 * gib)) == 128
    monkeypatch.setenv(ENV_CHUNK_FRAMES, "96")  # type: ignore[attr-defined]
    assert resolve_adaptive_chunk_frames(int(1.0 * gib)) == 96
    monkeypatch.delenv(ENV_CHUNK_FRAMES, raising=False)  # type: ignore[attr-defined]

    # 2) Idle catalog stamp cache prevents repeated disk stat() wakeups when library hasn't changed
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        svc.store.update_settings(enabled=True, song_recognize_enabled=True)
        stamp_val = [(10, 1000.0, ANALYZER_VERSION, False)]
        discover_calls = 0

        def fake_discover() -> list[LocalEpisodeCandidate]:
            nonlocal discover_calls
            discover_calls += 1
            return []

        with (
            patch.object(svc, "_idle_catalog_stamp", side_effect=lambda: stamp_val[0]),
            patch.object(svc, "discover_local_episodes", side_effect=fake_discover),
        ):
            assert svc.has_pending_episodes() is False
            assert discover_calls == 1
            # Second 120s worker tick with unchanged catalog stamp skips discover_local_episodes completely!
            assert svc.has_pending_episodes() is False
            assert discover_calls == 1
            # New file arrives in media_files -> stamp changes -> re-checks immediately!
            stamp_val[0] = (11, 2000.0, ANALYZER_VERSION, False)
            assert svc.has_pending_episodes() is False
            assert discover_calls == 2
            # Manual scan request invalidates idle cache too!
            svc.request_scan()
            assert svc.has_pending_episodes() is False
            assert discover_calls == 3
    finally:
        repo.engine.dispose()

    # 3) NetEase lyric check caches cleaned lyrics text and translate_batch injects it ONLY for song batches
    class _FakeLyricOpener:
        def open(self, _req: object, timeout: float = 6.0) -> io.BytesIO:
            del timeout
            payload = {"code": 200, "lrc": {"lyric": "[00:01.00]光る星を追いかけて\n[00:05.00]夜空へ飛び出そう\n"}}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

    assert check_netease_song_has_lyrics(987654321, opener=_FakeLyricOpener()) is True
    cached_lyrics = get_cached_netease_song_lyrics(987654321)
    assert "光る星を追いかけて" in cached_lyrics and "[00:01.00]" not in cached_lyrics

    seen_messages: list[list[dict[str, str]]] = []

    class _FakeModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, object]:
            del max_tokens
            seen_messages.append(messages)
            return {"lines": [{"id": "s0001", "zh": "追逐闪耀的星光"}]}

    cues = [{"id": "s0001", "start": 60.0, "end": 65.0, "text": "光る星を追いかけて"}]
    translate_batch(
        _FakeModel(), cues, title="Test", roles={"s0001": "op"},
        song_references=[{"kind": "op", "title": "Starlight", "lyrics": cached_lyrics}],
    )
    assert "参考歌词" in seen_messages[0][1]["content"]
    assert "参考歌词校对" in seen_messages[0][0]["content"]

    seen_messages.clear()
    translate_batch(_FakeModel(), cues, title="Test")
    assert "参考歌词" not in seen_messages[0][1]["content"]
    assert "参考歌词校对" not in seen_messages[0][0]["content"]
