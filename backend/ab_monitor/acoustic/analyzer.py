"""High-throughput vectorized NumPy + FFmpeg acoustic OP/ED/insert-song detector.

Architecture (designed for sub-second per-episode throughput on NAS CPUs and zero BGM/SFX false triggers):
1. Single streaming FFmpeg pass (-threads 1, nice 15) decodes the full episode to 8 kHz mono f32le (~0.3s / 24min).
2. Vectorized C-speed NumPy STFT computes:
   - Compact 2 Hz 16-band log-energy chroma/spectral fingerprint (~24 KB / 24min) for cross-episode OP/ED matching
     (inspired by Jellyfin intro-skipper diagonal fingerprint correlation, ~99% precision when >=2 episodes exist).
   - 5-gate anti-false-positive singing-voice vs BGM/SFX/speech features at 2 Hz:
     (G1) Spectral tonality (1 - Wiener flatness) to reject wideband SFX/explosions/noise.
     (G2) Continuous music bed (low-end bass/rhythm + mid/high harmonic accompaniment continuity + beat periodicity)
          to reject unaccompanied dialogue/speech.
     (G3) Vocal-band harmonic comb salience + HPSS harmonic continuity + 2.5-7.5 Hz syllabic modulation energy
          to distinguish singing vocals with lyrics from pure instrumental/ambient BGM.
     (G4) Foreground loudness check relative to episode dialogue median to reject quiet ducked background BGM.
     (G5) Minimum duration & structural windowing (OP/ED: 55-130s; insert song: >=38s continuous vocal music).
"""
from __future__ import annotations

import base64
import logging
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import spectrum
from .dsp import StreamingSongFeatures
from .pcm_stream import pcm_stream
from .spectrum import FP_BANDS, SAMPLE_RATE, SpectrumAccumulator

# Compatibility exports for tools that benchmark the detector's original API.
FRAME_RATE = spectrum.FRAME_RATE
FRAMES_PER_STEP = spectrum.FRAMES_PER_STEP
STFT_HOP = spectrum.STFT_HOP
STFT_NFFT = spectrum.STFT_NFFT
SUMMARY_HZ = spectrum.SUMMARY_HZ
_build_band_edges = spectrum._build_band_edges

LOG = logging.getLogger("ab_monitor.acoustic.analyzer")


@dataclass(frozen=True)
class AcousticSegment:
    kind: str  # "op" | "ed" | "lyric"
    start: float
    end: float
    confidence: float
    source: str  # "chapter" | "ass_style" | "cross_episode" | "onnx_interval" | "vocal_dsp"
    matched_peer: str = ""
    peer_start: float | None = None
    peer_end: float | None = None
    cross_verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": self.kind,
            "start": round(self.start, 2),
            "end": round(self.end, 2),
            "confidence": round(self.confidence, 3),
            "source": self.source,
            "matched_peer": self.matched_peer,
        }
        if self.cross_verified:
            payload["cross_verified"] = True
        return payload


@dataclass(frozen=True)
class AcousticAnalysisResult:
    duration: float
    fingerprint_b64: str  # zlib + base64 of int8 (T, 16) matrix
    fingerprint_steps: int
    segments: list[AcousticSegment]


def _load_numpy() -> Any:
    import numpy as np

    return np


def decode_episode_pcm(
    ffmpeg_path: str,
    video_path: Path,
    *,
    low_priority: bool = True,
    timeout: float = 120.0,
    on_chunk: Callable[[Any], None] | None = None,
    stop_event: Any = None,
) -> tuple[Any, float]:
    """Decode mono PCM. With a consumer, return only unconsumed samples and total duration."""
    np = _load_numpy()
    parts: list[Any] = []
    total = 0
    with pcm_stream(
        ffmpeg_path, video_path, sample_rate=SAMPLE_RATE, pcm_format="f32le",
        low_priority=low_priority, timeout=timeout, stop_event=stop_event,
    ) as read:
        while data := read(16 * SAMPLE_RATE):
            chunk = np.frombuffer(data, dtype="<f4")
            total += len(chunk)
            if on_chunk is None:
                parts.append(chunk)
            else:
                on_chunk(chunk)
    return (np.concatenate(parts) if parts else np.empty(0, np.float32)), total / SAMPLE_RATE


def encode_compact_fingerprint(fp_matrix: Any) -> str:
    """Compress (T, 16) int8 matrix into compact base64 string (~6 KB per 24min episode)."""
    np = _load_numpy()
    arr = np.asarray(fp_matrix, dtype=np.int8)
    raw = arr.tobytes()
    return base64.b64encode(zlib.compress(raw, level=6)).decode("ascii")


def decode_compact_fingerprint(fp_b64: str, steps: int) -> Any:
    """Decompress base64 fingerprint back into float32 normalized (T, 16) matrix."""
    np = _load_numpy()
    raw = zlib.decompress(base64.b64decode(fp_b64))
    arr = np.frombuffer(raw, dtype=np.int8).reshape((steps, FP_BANDS)).astype(np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.maximum(norms, 1e-6)


def _downsample_16k_to_8k(wav_16k: Any) -> Any:
    """Fast anti-aliased 2:1 box-filter decimation from 16 kHz mono to 8 kHz mono float32."""
    np = _load_numpy()
    arr = np.asarray(wav_16k, dtype=np.float32).reshape(-1)
    even = (len(arr) // 2) * 2
    if even <= 0:
        return np.zeros(0, dtype=np.float32)
    return 0.5 * (arr[0:even:2] + arr[1:even:2])


def _compute_compact_fingerprint(pcm: Any) -> Any:
    """Fast vectorized 2 Hz 16-band silence-masked fingerprint ONLY (skips unused vocal_dsp loops)."""
    spectrum = SpectrumAccumulator()
    spectrum.feed(pcm)
    return spectrum.summary()[0]


class StreamingCompactFingerprintAccumulator:
    """Accumulates 2 Hz 16-band cross-episode fingerprints directly from streaming 16 kHz chunks.

    Uses O(1) PCM memory (~16 KB carry-over) regardless of video length, finalizing exact
    episode-global p75 loudness silence masking once the stream completes.
    """

    def __init__(self) -> None:
        np = _load_numpy()
        self._np = np
        self._carry_16k = np.zeros(0, dtype=np.float32)
        self._spectrum = SpectrumAccumulator()

    def feed_16k(self, chunk_16k: Any) -> None:
        np = self._np
        arr = np.asarray(chunk_16k, dtype=np.float32).reshape(-1)
        if len(arr) == 0:
            return
        if len(self._carry_16k) > 0:
            arr = np.concatenate([self._carry_16k, arr])
        even = (len(arr) // 2) * 2
        self._carry_16k = arr[even:].copy()
        if even == 0:
            return
        pcm_8k = 0.5 * (arr[0:even:2] + arr[1:even:2])
        self._spectrum.feed(pcm_8k)

    def finalize(self) -> Any:
        return self._spectrum.summary(min_samples=0)[0]


def _compute_features(pcm: Any) -> tuple[Any, dict[str, Any]]:
    """Analyze an already decoded waveform using the same block boundaries as a stream."""
    accumulator = StreamingSongFeatures()
    accumulator.feed(pcm)
    return accumulator.finalize()


def _find_diagonal_matches(
    fp_a: Any,
    fp_b: Any,
    *,
    a_start: int,
    a_end: int,
    b_start: int,
    b_end: int,
    step_sec: float,
    peer_step_sec: float | None = None,
    sim_threshold: float = 0.72,
    min_mean_sim: float = 0.74,
    min_seconds: float = 45.0,
    max_seconds: float = 135.0,
    max_results: int = 3,
) -> list[tuple[float, float, float, float, float]]:
    """Find top disjoint diagonal cosine-correlation matches across arbitrary ranges of two episodes.

    Returns a list of ``(a_start_s, a_end_s, b_start_s, b_end_s, confidence)`` sorted by
    match score descending. Trims weak boundary steps and rejects silence-dominated runs.
    """
    np = _load_numpy()
    sub_a = fp_a[a_start:a_end]
    sub_b = fp_b[b_start:b_end]
    na, nb = int(sub_a.shape[0]), int(sub_b.shape[0])
    min_steps = round(min_seconds / step_sec)
    max_steps = round(max_seconds / step_sec)
    if na < min_steps or nb < min_steps:
        return []
    b_step = float(peer_step_sec) if peer_step_sec and peer_step_sec > 0 else step_sec
    active_a = np.linalg.norm(sub_a, axis=1) > 0.1
    active_b = np.linalg.norm(sub_b, axis=1) > 0.1
    sim = sub_a @ sub_b.T  # (na, nb) float32 cosine similarity in C BLAS (~10-15 ms full episode!)
    candidates: list[tuple[float, float, float, float, float, float]] = []
    # Tolerate up to 6s of brief voiceover/narration or sponsor-card dip inside OP/ED.
    max_gap = max(4, round(6.0 / step_sec))

    def _consider(offset: int, diag: Any, run_start: int, run_end: int) -> None:
        # Trim leading/trailing sub-threshold or silent boundary bleed.
        while run_start <= run_end and float(diag[run_start]) < sim_threshold:
            run_start += 1
        while run_end >= run_start and float(diag[run_end]) < sim_threshold:
            run_end -= 1
        length = run_end - run_start + 1
        if not (min_steps <= length <= max_steps):
            return
        mean_sim = float(np.mean(diag[run_start : run_end + 1]))
        if mean_sim < min_mean_sim:
            return
        if offset >= 0:
            a_local = run_start
            b_local = run_start + offset
        else:
            a_local = run_start - offset
            b_local = run_start
        # Require active (non-silent) audio across the majority of the matched span.
        if (
            float(np.mean(active_a[a_local : a_local + length])) < 0.72
            or float(np.mean(active_b[b_local : b_local + length])) < 0.72
        ):
            return
        a0 = a_start + a_local
        b0 = b_start + b_local
        a1 = a0 + length
        b1 = b0 + length
        score = mean_sim * length
        candidates.append((score, a0 * step_sec, a1 * step_sec, b0 * b_step, b1 * b_step, min(0.99, mean_sim)))

    for offset in range(-(na - min_steps), nb - min_steps + 1):
        diag = np.diagonal(sim, offset=offset)
        if len(diag) < min_steps:
            continue
        if int(np.sum(diag >= sim_threshold)) < max(min_steps - max_gap, int(min_steps * 0.8)):
            continue
        run_start = -1
        gap = 0
        run_end = -1
        for idx, val in enumerate(diag):
            if float(val) >= sim_threshold:
                if run_start < 0:
                    run_start = idx
                run_end = idx
                gap = 0
            elif run_start >= 0:
                gap += 1
                if gap > max_gap:
                    _consider(offset, diag, run_start, run_end)
                    run_start = -1
                    gap = 0
        if run_start >= 0:
            _consider(offset, diag, run_start, run_end)

    candidates.sort(key=lambda item: -item[0])
    chosen: list[tuple[float, float, float, float, float]] = []
    for _score, a0_s, a1_s, b0_s, b1_s, conf in candidates:
        overlaps = any(
            (min(a1_s, c[1]) - max(a0_s, c[0]) > 12.0) or (min(b1_s, c[3]) - max(b0_s, c[2]) > 12.0)
            for c in chosen
        )
        if overlaps:
            continue
        chosen.append((a0_s, a1_s, b0_s, b1_s, conf))
        if len(chosen) >= max_results:
            break
    return chosen


def _longest_diagonal_match(
    fp_a: Any,
    fp_b: Any,
    *,
    a_start: int,
    a_end: int,
    b_start: int,
    b_end: int,
    step_sec: float,
    peer_step_sec: float | None = None,
    sim_threshold: float = 0.72,
    min_mean_sim: float = 0.74,
    min_seconds: float = 45.0,
    max_seconds: float = 135.0,
) -> tuple[float, float, float, float, float] | None:
    """Intro-skipper-style vectorized diagonal cosine correlation across two episodes."""
    matches = _find_diagonal_matches(
        fp_a,
        fp_b,
        a_start=a_start,
        a_end=a_end,
        b_start=b_start,
        b_end=b_end,
        step_sec=step_sec,
        peer_step_sec=peer_step_sec,
        sim_threshold=sim_threshold,
        min_mean_sim=min_mean_sim,
        min_seconds=min_seconds,
        max_seconds=max_seconds,
        max_results=1,
    )
    return matches[0] if matches else None


def match_cross_episode_oped(
    fp_b64: str,
    steps: int,
    duration: float,
    peers: Sequence[tuple[str, str, int, float]],
) -> list[AcousticSegment]:
    """Unwindowed full-timeline cross-episode OP/ED matching against peer episodes.

    Matches across the entire episode without brittle 0..42% / 62..100% hard position windows,
    so Ep 1/finale OP-at-end or late-intro cold opens still match accurately. Theme roles
    (``op`` vs ``ed``) are assigned from series-wide peer position & relative order.
    """
    if duration < 300.0 or steps < 100 or not peers:
        return []
    fp_a = decode_compact_fingerprint(fp_b64, steps)
    step_sec = duration / max(1, steps)

    # Prefer peers with similar episode duration (full TV episodes before shorter SP/OVA clips).
    ordered_peers = sorted(
        peers,
        key=lambda p: abs(float(p[3]) - duration),
    )[:8]

    # Collect distinct repeated-theme clusters on episode A across all peers.
    # Each entry: dict with start, end, conf, peer_key, peer_start, peer_end, peer_rel_positions.
    clusters: list[dict[str, Any]] = []

    for peer_key, peer_fp_b64, peer_steps, peer_duration in ordered_peers:
        if peer_duration < 300.0 or peer_steps < 100:
            continue
        try:
            fp_b = decode_compact_fingerprint(peer_fp_b64, peer_steps)
        except Exception:
            continue
        peer_step_sec = peer_duration / max(1, peer_steps)
        matches = _find_diagonal_matches(
            fp_a,
            fp_b,
            a_start=0,
            a_end=steps,
            b_start=0,
            b_end=peer_steps,
            step_sec=step_sec,
            peer_step_sec=peer_step_sec,
            max_results=3,
        )
        for start_s, end_s, b_start_s, b_end_s, conf in matches:
            peer_rel_mid = ((b_start_s + b_end_s) * 0.5) / max(1.0, peer_duration)
            matched_cluster: dict[str, Any] | None = None
            for cl in clusters:
                ov = min(end_s, cl["end"]) - max(start_s, cl["start"])
                if ov > 12.0:
                    matched_cluster = cl
                    break
            if matched_cluster is None:
                clusters.append({
                    "start": start_s,
                    "end": end_s,
                    "confidence": conf,
                    "peer_key": peer_key,
                    "peer_start": b_start_s,
                    "peer_end": b_end_s,
                    "peer_rel_mids": [peer_rel_mid],
                })
            else:
                matched_cluster["peer_rel_mids"].append(peer_rel_mid)
                if conf > matched_cluster["confidence"]:
                    matched_cluster["start"] = start_s
                    matched_cluster["end"] = end_s
                    matched_cluster["confidence"] = conf
                    matched_cluster["peer_key"] = peer_key
                    matched_cluster["peer_start"] = b_start_s
                    matched_cluster["peer_end"] = b_end_s

    if not clusters:
        return []

    # Rank distinct repeated themes by peer support count then confidence, keeping top 2 themes.
    clusters.sort(key=lambda cl: (-len(cl["peer_rel_mids"]), -cl["confidence"]))
    top_themes = clusters[:2]

    def _median(vals: list[float]) -> float:
        s = sorted(vals)
        return s[len(s) // 2]

    assigned: list[AcousticSegment] = []
    if len(top_themes) == 2:
        # Order the two distinct series themes by their typical position across peers
        # (falling back to current episode start time if peers tie).
        top_themes.sort(key=lambda cl: (_median(cl["peer_rel_mids"]), cl["start"]))
        roles = ("op", "ed")
        for role, cl in zip(roles, top_themes, strict=True):
            assigned.append(
                AcousticSegment(
                    kind=role,
                    start=cl["start"],
                    end=cl["end"],
                    confidence=cl["confidence"],
                    source="cross_episode",
                    matched_peer=cl["peer_key"],
                    peer_start=cl["peer_start"],
                    peer_end=cl["peer_end"],
                    cross_verified=True,
                )
            )
    else:
        cl = top_themes[0]
        peer_rel = _median(cl["peer_rel_mids"])
        self_rel = ((cl["start"] + cl["end"]) * 0.5) / max(1.0, duration)
        # Trust peer median relative position when clearly in first or second half
        # (handles Ep 1 playing OP at 22:00 matching Ep 2's OP at 01:00 -> still "op"!).
        if peer_rel < 0.48:
            role = "op"
        elif peer_rel > 0.52:
            role = "ed"
        else:
            role = "op" if self_rel < 0.50 else "ed"
        assigned.append(
            AcousticSegment(
                kind=role,
                start=cl["start"],
                end=cl["end"],
                confidence=cl["confidence"],
                source="cross_episode",
                matched_peer=cl["peer_key"],
                peer_start=cl["peer_start"],
                peer_end=cl["peer_end"],
                cross_verified=True,
            )
        )
    return sorted(assigned, key=lambda seg: seg.start)


def _overlaps_any(start: float, end: float, existing: Sequence[AcousticSegment]) -> bool:
    for seg in existing:
        ov = min(end, seg.end) - max(start, seg.start)
        if ov > 10.0:
            return True
    return False


def detect_vocal_song_segments(
    features: dict[str, Any],
    duration: float,
    existing_oped: Sequence[AcousticSegment] = (),
) -> list[AcousticSegment]:
    """5-gate anti-BGM / anti-SFX / anti-dialogue detector for vocal OP/ED/insert songs."""
    if not features or duration < 60.0:
        return []
    np = _load_numpy()
    n_steps = int(features["n_steps"])
    step_sec = float(features["step_sec"])
    if n_steps < 20:
        return []

    rel_db = features["rel_db"]
    tonality = features["tonality"]
    fill_ratio = features["fill_ratio"]
    bass_ratio = features["bass_ratio"]
    high_ratio = features["high_ratio"]
    vocal_ratio = features["vocal_ratio"]
    vocal_harm = features["vocal_harm"]
    syllabic_mod = features["syllabic_mod"]
    beat = features["beat"]
    flux_peak = features["flux_peak_ratio"]

    # Smooth per-step scores across ~3 seconds (6 steps) to suppress momentary BGM swells or SFX hits.
    win = 6
    kernel = np.ones(win, dtype=np.float32) / float(win)

    def smooth(v: Any) -> Any:
        return np.convolve(v.astype(np.float32), kernel, mode="same")

    s_db = smooth(rel_db)
    s_ton = smooth(tonality)
    s_fill = smooth(fill_ratio)
    s_bass = smooth(bass_ratio)
    s_high = smooth(high_ratio)
    s_vrat = smooth(vocal_ratio)
    s_vharm = smooth(vocal_harm)
    s_mod = smooth(syllabic_mod)
    s_beat = smooth(beat)
    s_flux_pk = smooth(flux_peak)

    # Gate 1: Reject wideband noise/explosions/SFX (requires strong harmonic tonality & non-spiky flux).
    g_not_sfx = (s_ton >= 0.42) & (s_flux_pk <= 2.9)
    # Gate 2: Reject unaccompanied speech/dialogue (requires continuous full-band accompaniment bed).
    g_music_bed = (s_fill >= 0.78) & ((s_bass >= 0.14) | (s_beat >= 0.24)) & (s_high >= 0.012)
    # Gate 3: Reject pure instrumental/ambient BGM (requires vocal-band harmonic comb + syllabic modulation).
    g_vocal_singing = (s_vrat >= 0.22) & (s_vharm >= 0.26) & (s_mod >= 0.16)
    # Gate 4: Reject quiet ducked background BGM (songs sit near or above foreground dialogue level).
    g_foreground = s_db >= -6.5

    # Continuous composite singing-song score in [0, 1] for confidence ranking.
    vocal_score = (
        0.26 * np.clip((s_ton - 0.35) / 0.45, 0.0, 1.0)
        + 0.24 * np.clip((s_fill - 0.65) / 0.32, 0.0, 1.0)
        + 0.25 * np.clip((s_vharm - 0.18) / 0.45, 0.0, 1.0)
        + 0.25 * np.clip((s_mod - 0.10) / 0.30, 0.0, 1.0)
    )
    is_strict_song_step = g_not_sfx & g_music_bed & g_vocal_singing & g_foreground & (vocal_score >= 0.56)

    # Inside OP (<=36%) and ED (>=76%) structural windows of full episodes, accommodate gentler
    # acoustic/piano ballad EDs and dense rock/orchestral OPs while keeping strict anti-BGM/SFX/speech gates.
    # (Mid-episode 36%..76% uses strict gates so 12:10 / 14:09 orchestral BGM over dialogue cannot hijack ED.)
    step_times = np.arange(n_steps, dtype=np.float32) * step_sec
    if duration >= 300.0:
        in_oped_window = (step_times <= duration * 0.36) | (step_times >= duration * 0.76)
        g_oped_music_bed = (
            (s_fill >= 0.72)
            & ((s_bass >= 0.08) | (s_beat >= 0.18) | ((s_ton >= 0.56) & (s_fill >= 0.85)))
            & (s_high >= 0.004)
        )
        g_oped_vocal = (s_vrat >= 0.18) & (s_vharm >= 0.20) & (s_mod >= 0.14)
        g_oped_foreground = s_db >= -8.0
        is_oped_song_step = (
            in_oped_window & g_not_sfx & g_oped_music_bed & g_oped_vocal & g_oped_foreground & (vocal_score >= 0.48)
        )
        is_song_step = is_strict_song_step | is_oped_song_step
    else:
        is_song_step = is_strict_song_step

    def _extract_runs(mask: Any, bridge_sec: float) -> list[tuple[int, int]]:
        max_b = round(bridge_sec / step_sec)
        runs: list[tuple[int, int]] = []
        s_i = -1
        g_i = 0
        e_i = -1
        for i in range(len(mask)):
            if bool(mask[i]):
                if s_i < 0:
                    s_i = i
                e_i = i
                g_i = 0
            elif s_i >= 0:
                g_i += 1
                if g_i > max_b:
                    runs.append((s_i, e_i + 1))
                    s_i = -1
                    g_i = 0
        if s_i >= 0:
            runs.append((s_i, e_i + 1))
        return runs

    # Extract contiguous runs allowing <= 12s instrumental solos/bridges inside a song.
    raw_runs = _extract_runs(is_song_step, 12.0)

    # Split mega-runs (> 130s, e.g., pre-ED climax BGM glued onto the real 90s ED, or cold-open BGM glued onto OP)
    # by isolating the loudest sustained foreground core (mastered songs sit consistently near run p75 loudness).
    refined_runs: list[tuple[int, int]] = []
    for r0, r1 in raw_runs:
        span_sec = (r1 - r0) * step_sec
        mid_sec = ((r0 + r1) / 2.0) * step_sec
        if duration >= 300.0 and (span_sec > 130.0 or (mid_sec >= duration * 0.72 and span_sec > 115.0)):
            sub_db = s_db[r0:r1]
            core_thresh = max(-3.5, float(np.percentile(sub_db, 75)) - 3.0)
            core_mask = is_song_step[r0:r1] & (sub_db >= core_thresh)
            sub_runs = [
                (r0 + sr0, r0 + sr1)
                for sr0, sr1 in _extract_runs(core_mask, 5.0)
                if 34.0 <= (sr1 - sr0) * step_sec <= 145.0
            ]
            if sub_runs:
                refined_runs.extend(sub_runs)
                continue
        refined_runs.append((r0, r1))

    has_op = any(seg.kind == "op" for seg in existing_oped)
    has_ed = any(seg.kind == "ed" for seg in existing_oped)
    detected: list[AcousticSegment] = []

    for r0, r1 in refined_runs:
        s_sec = r0 * step_sec
        e_sec = min(duration, r1 * step_sec)
        span = e_sec - s_sec
        if span < 34.0 or span > 210.0:
            continue
        if _overlaps_any(s_sec, e_sec, existing_oped):
            continue
        mid = (s_sec + e_sec) / 2.0
        kind = "lyric"
        if duration >= 300.0:
            if not has_op and mid <= duration * 0.36 and 36.0 <= span <= 145.0:
                kind = "op"
            elif not has_ed and mid >= duration * 0.76 and 34.0 <= span <= 145.0:
                kind = "ed"
        elif span >= 45.0:
            # Short standalone clip (e.g. NCOP/NCED test video)
            kind = "op"

        # Never emit a late tail segment (>= 88% of episode) as a mid-episode insert song ("lyric"):
        # that zone belongs strictly to ED (or post-ED epilogue/preview).
        if kind == "lyric" and duration >= 300.0 and mid >= duration * 0.88:
            continue

        # Verify sustained core vocal density across the whole candidate (blocks long BGM with brief vocal hum).
        core_density = float(np.mean(is_song_step[r0:r1]))
        strict_density = float(np.mean(is_strict_song_step[r0:r1]))
        mean_score = float(np.mean(vocal_score[r0:r1]))
        mean_mod = float(np.mean(s_mod[r0:r1]))
        p25_db = float(np.percentile(rel_db[r0:r1], 25))
        if kind in {"op", "ed"}:
            if core_density < 0.52 or mean_score < 0.52 or mean_mod < 0.15:
                continue
            if kind == "op":
                has_op = True
            else:
                has_ed = True
        else:
            # Insert songs must clear a stricter anti-BGM bar AND maintain consistent foreground loudness
            # (p25_db >= -3.8 rejects orchestral BGM ducked between dialogue lines).
            if (
                span < 38.0
                or strict_density < 0.68
                or mean_score < 0.67
                or mean_mod < 0.22
                or (duration >= 300.0 and p25_db < -3.8)
            ):
                continue

        conf = min(0.95, round(0.55 + 0.40 * mean_score, 3))
        detected.append(
            AcousticSegment(
                kind=kind,
                start=s_sec,
                end=e_sec,
                confidence=conf,
                source="vocal_dsp",
            )
        )

    # Cap insert songs per episode to at most 2 highest-confidence intervals to prevent clutter.
    oped = [seg for seg in detected if seg.kind in {"op", "ed"}]
    lyrics = sorted((seg for seg in detected if seg.kind == "lyric"), key=lambda s: -s.confidence)[:2]
    return sorted([*oped, *lyrics], key=lambda seg: seg.start)


def _merge_tier1_and_cross(
    tier1_segs: Sequence[AcousticSegment],
    cross_segs: Sequence[AcousticSegment],
) -> list[AcousticSegment]:
    """Keep exact Tier 1 (chapter/ASS) boundaries while inheriting cross-episode verification."""
    merged: list[AcousticSegment] = []
    used_cross: set[int] = set()
    for seg in tier1_segs:
        best_idx = -1
        best_ov = 0.0
        for idx, cseg in enumerate(cross_segs):
            ov = min(seg.end, cseg.end) - max(seg.start, cseg.start)
            if ov >= 20.0 and ov > best_ov:
                best_ov = ov
                best_idx = idx
        if best_idx >= 0:
            used_cross.add(best_idx)
            cseg = cross_segs[best_idx]
            merged.append(
                AcousticSegment(
                    kind=seg.kind,
                    start=seg.start,
                    end=seg.end,
                    confidence=max(seg.confidence, cseg.confidence),
                    source=seg.source,
                    matched_peer=cseg.matched_peer,
                    peer_start=cseg.peer_start,
                    peer_end=cseg.peer_end,
                    cross_verified=True,
                )
            )
        else:
            merged.append(seg)

    for idx, cseg in enumerate(cross_segs):
        if idx in used_cross or _overlaps_any(cseg.start, cseg.end, merged):
            continue
        merged.append(cseg)
    return sorted(merged, key=lambda seg: seg.start)


def _merge_onnx_and_cross(
    tier1_segs: Sequence[AcousticSegment],
    cross_segs: Sequence[AcousticSegment],
    onnx_segs: Sequence[AcousticSegment],
) -> list[AcousticSegment]:
    """Combine Tier 1 (chapter/ASS), ONNX-verified cross-episode matches, and ONNX intervals.

    When ONNX is active:
    - Tier 1 chapters/ASS always keep their exact boundaries (inheriting cross_verified from peer match).
    - ONNX intervals keep their tight ~1s boundaries instead of letting loose cross-episode matches
      stretch OP/ED into adjacent cold-open/BGM (e.g. 30..150s vs true 59..149s), while inheriting
      cross_verified + peer metadata (and OP/ED role from peer position) so 0ms series cache still works!
    """
    high_trust = _merge_tier1_and_cross(tier1_segs, cross_segs)
    if not onnx_segs:
        return high_trust

    merged: list[AcousticSegment] = []
    used_onnx: set[int] = set()
    for seg in high_trust:
        if seg.source in {"chapter", "ass_style"}:
            merged.append(seg)
            continue
        # seg is cross_episode: check if an ONNX vocal interval overlaps it cleanly.
        best_idx = -1
        best_ov = 0.0
        for idx, oseg in enumerate(onnx_segs):
            ov = min(seg.end, oseg.end) - max(seg.start, oseg.start)
            if ov >= 20.0 and ov > best_ov:
                best_ov = ov
                best_idx = idx
        if best_idx >= 0:
            used_onnx.add(best_idx)
            oseg = onnx_segs[best_idx]
            # Prefer ONNX's tight boundaries over cross-episode bleed while keeping peer verification!
            merged.append(
                AcousticSegment(
                    kind=seg.kind if seg.kind in {"op", "ed"} else oseg.kind,
                    start=oseg.start,
                    end=oseg.end,
                    confidence=max(oseg.confidence, seg.confidence),
                    source="onnx_interval",
                    matched_peer=seg.matched_peer,
                    peer_start=seg.peer_start,
                    peer_end=seg.peer_end,
                    cross_verified=True,
                )
            )
        else:
            merged.append(seg)

    for idx, oseg in enumerate(onnx_segs):
        if idx in used_onnx or _overlaps_any(oseg.start, oseg.end, merged):
            continue
        merged.append(oseg)
    return sorted(merged, key=lambda s: s.start)


def analyze_episode_audio(
    ffmpeg_path: str,
    video_path: Path,
    *,
    peer_fingerprints: Sequence[tuple[str, str, int, float]] = (),
    model_dir: Path | str | None = None,
    low_priority: bool = True,
    stop_event: Any = None,
) -> AcousticAnalysisResult:
    """End-to-end episode acoustic analysis: Tier 1 metadata + ONNX-gated Tier 2 cross-ep + Tier 3 ONNX/DSP."""
    from .metadata_truth import extract_metadata_song_segments
    from .onnx_detector import (
        detect_onnx_song_segments,
        onnx_models_available,
        onnx_span_mean_song_prob,
        run_onnx_song_probabilities,
        stream_onnx_song_probabilities,
    )

    use_streaming_onnx = (
        isinstance(video_path, Path)
        and video_path.is_file()
        and onnx_models_available(model_dir)
    )

    features: dict[str, Any] | None = None
    onnx_prob_res: tuple[Any, float] | None = None
    duration = 0.0
    fp_int8: Any = None

    if use_streaming_onnx:
        # Single streaming s16le FFmpeg pass: simultaneously runs memory-adaptive YAMNet chunks +
        # Model v2 ONNX probabilities + O(1)-RAM compact cross-episode fingerprint (zero full-movie
        # PCM allocation and zero unused vocal_dsp loops!).
        fp_acc = StreamingCompactFingerprintAccumulator()
        stream_kwargs: dict[str, Any] = {
            "model_dir": model_dir,
            "low_priority": low_priority,
            "on_16k_hop": fp_acc.feed_16k,
        }
        if stop_event is not None:
            stream_kwargs["stop_event"] = stop_event
        onnx_prob_res = stream_onnx_song_probabilities(
            ffmpeg_path,
            video_path,
            **stream_kwargs,
        )
        if onnx_prob_res is not None:
            duration = float(onnx_prob_res[1])
            fp_int8 = fp_acc.finalize()

    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("acoustic scan canceled")
    if fp_int8 is None:
        dsp = StreamingSongFeatures()
        remainder, duration = decode_episode_pcm(
            ffmpeg_path, video_path, low_priority=low_priority, on_chunk=dsp.feed, stop_event=stop_event,
        )
        dsp.feed(remainder)
        fp_int8, features = dsp.finalize()
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("acoustic scan canceled")

    steps = int(fp_int8.shape[0])
    fp_b64 = encode_compact_fingerprint(fp_int8) if steps > 0 else ""

    tier1_segs = extract_metadata_song_segments(
        ffmpeg_path,
        video_path,
        duration=duration,
        low_priority=low_priority,
    )
    cross_oped_raw = match_cross_episode_oped(fp_b64, steps, duration, peer_fingerprints)

    if onnx_prob_res is None and not use_streaming_onnx:
        onnx_prob_res = run_onnx_song_probabilities(
            ffmpeg_path,
            video_path,
            duration=duration,
            model_dir=model_dir,
            low_priority=low_priority,
        )

    if onnx_prob_res is not None:
        onnx_probs, eff_dur = onnx_prob_res
        cross_oped = [
            seg
            for seg in cross_oped_raw
            if onnx_span_mean_song_prob(onnx_probs, seg.start, seg.end) >= 0.45
        ]
        # Pass Tier 1 + ONNX-verified cross_oped so OP/ED roles align, then refine bounds with ONNX.
        onnx_raw_segs = detect_onnx_song_segments(
            ffmpeg_path,
            video_path,
            duration=eff_dur,
            model_dir=model_dir,
            existing_oped=tier1_segs,
            low_priority=low_priority,
            precomputed_probs=onnx_probs,
        ) or []
        merged = _merge_onnx_and_cross(tier1_segs, cross_oped, onnx_raw_segs)
    else:
        high_trust = _merge_tier1_and_cross(tier1_segs, cross_oped_raw)
        # A failed streaming model must not retry with a full 16 kHz waveform.
        tier3_segs = None if use_streaming_onnx else detect_onnx_song_segments(
            ffmpeg_path,
            video_path,
            duration=duration,
            model_dir=model_dir,
            existing_oped=high_trust,
            low_priority=low_priority,
        )
        if tier3_segs is None:
            assert features is not None
            tier3_segs = detect_vocal_song_segments(features, duration, existing_oped=high_trust)
        merged = sorted([*high_trust, *tier3_segs], key=lambda seg: seg.start)

    return AcousticAnalysisResult(
        duration=round(duration, 2),
        fingerprint_b64=fp_b64,
        fingerprint_steps=steps,
        segments=merged,
    )
