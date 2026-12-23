"""Tier 3 learned 1D Temporal Song Interval Detector (YAMNet ONNX + Dilated TCN/BiGRU ONNX).

Replaces brittle hand-tuned DSP thresholds and hardcoded time-window heuristics with a
position-independent neural interval detector trained on domain-aligned anime timelines:
- Frozen ``yamnet.onnx`` (16 MB): raw 16 kHz mono waveform -> (T, 1044) @ 0.48 s hop (~1.06 s / 24 min CPU)
- ``song_interval_detector.onnx`` (3.2 MB): (1, T, 1044) -> (1, T, 3) [p_song, p_onset, p_offset] (~27 ms CPU)
- Validated on 55 unseen real anime episodes (Hybrid Model v2): 100% exact-chapter
  recall (97.3% mean IoU, 0.38 s / 0.43 s median boundary error, 1.26 s MAE), 97.9%
  overall recall, near-zero BGM/dialogue false positives.

Gracefully returns ``None`` when ONNX Runtime or the weight files are absent so local dev
and unit-test environments fall back cleanly to the lightweight ``vocal_dsp`` detector.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

from .analyzer import AcousticSegment
from .backbone_features import (
    YAMNET_HOP_SEC,
    decode_audio_16k_mono,
    extract_yamnet_sequence,
    load_yamnet_session,
    stream_yamnet_sequence,
)

LOG = logging.getLogger("ab_monitor.acoustic.onnx_detector")

YAMNET_FILENAME = "yamnet.onnx"
DETECTOR_FILENAME = "song_interval_detector.onnx"
ENV_MODEL_DIR = "ANIPLAYER_ACOUSTIC_MODEL_DIR"

# Calibrated decoder defaults from 55-episode real-gold validation sweep (Model v2).
DEFAULT_TH_HIGH = 0.60
DEFAULT_TH_LOW = 0.32
DEFAULT_TH_MEAN = 0.58
DEFAULT_MIN_DUR = 28.0
DEFAULT_MAX_DUR = 720.0
DEFAULT_BRIDGE_SEC = 12.0
DEFAULT_BOUNDARY_SNAP_SEC = 5.0
DEFAULT_BOUNDARY_MIN_PROB = 0.25
DEFAULT_INTERNAL_SPLIT_MIN_SPAN = 140.0
DEFAULT_INTERNAL_SPLIT_MARGIN_SEC = 45.0
DEFAULT_INTERNAL_SPLIT_ONSET_PROB = 0.75
DEFAULT_INTERNAL_SPLIT_DIP_MAX = 0.82

_SESSION_LOCK = threading.Lock()
_SESSION_CACHE: dict[tuple[str, str, int, int], tuple[Any, Any]] = {}


def resolve_acoustic_model_paths(model_dir: Path | str | None = None) -> tuple[Path, Path] | None:
    """Resolve (yamnet.onnx, song_interval_detector.onnx) if both files exist on disk."""
    candidates: list[Path] = []
    if model_dir is not None and str(model_dir).strip():
        candidates.append(Path(model_dir))
    env_dir = str(os.environ.get(ENV_MODEL_DIR) or "").strip()
    if env_dir:
        candidates.append(Path(env_dir))

    for base in candidates:
        yam = base / YAMNET_FILENAME
        det = base / DETECTOR_FILENAME
        if yam.is_file() and det.is_file():
            return yam, det
    return None


def onnx_models_available(model_dir: Path | str | None = None) -> bool:
    """Return True when both ONNX weights exist and onnxruntime is importable."""
    if resolve_acoustic_model_paths(model_dir) is None:
        return False
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return True


def _get_cached_sessions(
    yamnet_path: Path,
    detector_path: Path,
    *,
    intra_threads: int = 2,
) -> tuple[Any, Any]:
    import onnxruntime as ort

    y_stat = yamnet_path.stat()
    d_stat = detector_path.stat()
    key = (str(yamnet_path.resolve()), str(detector_path.resolve()), y_stat.st_mtime_ns, d_stat.st_mtime_ns)
    with _SESSION_LOCK:
        cached = _SESSION_CACHE.get(key)
        if cached is not None:
            return cached
        yam_sess = load_yamnet_session(yamnet_path, intra_threads=intra_threads)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, int(intra_threads))
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        det_sess = ort.InferenceSession(
            str(detector_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        # Keep cache bounded to at most 2 model pairs in case weights are hot-swapped.
        if len(_SESSION_CACHE) >= 2:
            _SESSION_CACHE.clear()
        _SESSION_CACHE[key] = (yam_sess, det_sess)
        return yam_sess, det_sess


def decode_onnx_song_intervals(
    probs: Any,
    duration: float,
    *,
    th_high: float = DEFAULT_TH_HIGH,
    th_low: float = DEFAULT_TH_LOW,
    th_mean: float = DEFAULT_TH_MEAN,
    min_dur: float = DEFAULT_MIN_DUR,
    max_dur: float = DEFAULT_MAX_DUR,
    bridge_sec: float = DEFAULT_BRIDGE_SEC,
    boundary_snap_sec: float = DEFAULT_BOUNDARY_SNAP_SEC,
    boundary_min_prob: float = DEFAULT_BOUNDARY_MIN_PROB,
    internal_split_min_span: float = DEFAULT_INTERNAL_SPLIT_MIN_SPAN,
    internal_split_margin_sec: float = DEFAULT_INTERNAL_SPLIT_MARGIN_SEC,
    internal_split_onset_prob: float = DEFAULT_INTERNAL_SPLIT_ONSET_PROB,
    internal_split_dip_max: float = DEFAULT_INTERNAL_SPLIT_DIP_MAX,
) -> list[tuple[float, float, float]]:
    """Decode (T, 3) [p_song, p_onset, p_offset] probabilities into (start, end, confidence) tuples."""
    import numpy as np

    arr = np.asarray(probs, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] < 10 or arr.shape[1] < 3:
        return []
    p_song = arr[:, 0]
    p_on = arr[:, 1]
    p_off = arr[:, 2]

    if len(p_song) >= 3:
        kernel = np.array([0.25, 0.5, 0.25], dtype=np.float32)
        p_smooth = np.convolve(p_song, kernel, mode="same")
    else:
        p_smooth = p_song

    mask = p_smooth >= th_low
    raw_runs: list[list[int]] = []
    i = 0
    n = len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if float(np.max(p_smooth[i:j])) >= th_high:
                raw_runs.append([i, j])
            i = j
        else:
            i += 1

    max_gap_frames = round(bridge_sec / YAMNET_HOP_SEC)
    merged: list[list[int]] = []
    for run in raw_runs:
        if merged and (run[0] - merged[-1][1]) <= max_gap_frames:
            cand_s, cand_e = merged[-1][0], run[1]
            if (cand_e - cand_s) * YAMNET_HOP_SEC <= max_dur and float(np.mean(p_smooth[cand_s:cand_e])) >= th_low:
                merged[-1][1] = cand_e
                continue
        merged.append(run)

    # Split back-to-back continuous vocal songs (e.g. movie double-ED credit rolls or medley
    # transitions) when the onset head fires strongly inside a long run alongside a local dip.
    margin_frames = round(internal_split_margin_sec / YAMNET_HOP_SEC)
    dip_rad = round(3.0 / YAMNET_HOP_SEC)
    split_runs: list[tuple[int, int, bool, bool]] = []  # (r0, r1, pinned_start, pinned_end)
    for r0, r1 in merged:
        if (r1 - r0) * YAMNET_HOP_SEC < internal_split_min_span or (r1 - r0) < 2 * margin_frames:
            split_runs.append((r0, r1, False, False))
            continue
        lo, hi = r0 + margin_frames, r1 - margin_frames
        cand_peaks: list[tuple[float, int]] = []
        for k in range(lo, hi):
            if float(p_on[k]) < internal_split_onset_prob:
                continue
            w0, w1 = max(lo, k - 5), min(hi, k + 6)
            if float(p_on[k]) < float(np.max(p_on[w0:w1])):
                continue
            d0, d1 = max(r0, k - dip_rad), min(r1, k + dip_rad + 1)
            if float(np.min(p_song[d0:d1])) <= internal_split_dip_max:
                cand_peaks.append((float(p_on[k]), k))
        cand_peaks.sort(reverse=True)
        cuts: list[int] = []
        for _score, k in cand_peaks:
            if all(abs(k - c) >= margin_frames for c in cuts):
                cuts.append(k)
        cuts.sort()
        if not cuts:
            split_runs.append((r0, r1, False, False))
        else:
            pts = [r0, *cuts, r1]
            for seg_i, (a, b) in enumerate(pairwise(pts)):
                split_runs.append((a, b, seg_i > 0, seg_i < len(pts) - 2))

    snap_rad = round(boundary_snap_sec / YAMNET_HOP_SEC)
    decoded: list[tuple[float, float, float]] = []
    for r0, r1, pinned_start, pinned_end in split_runs:
        if not pinned_start:
            lo0, hi0 = max(0, r0 - snap_rad), min(n, r0 + snap_rad + 1)
            if hi0 > lo0:
                pk0 = lo0 + int(np.argmax(p_on[lo0:hi0]))
                if float(p_on[pk0]) >= boundary_min_prob:
                    r0 = pk0
        if not pinned_end:
            lo1, hi1 = max(0, r1 - 1 - snap_rad), min(n, r1 - 1 + snap_rad + 1)
            if hi1 > lo1:
                pk1 = lo1 + int(np.argmax(p_off[lo1:hi1]))
                if float(p_off[pk1]) >= boundary_min_prob:
                    r1 = pk1 + 1

        if r1 <= r0:
            continue
        start_s = max(0.0, (r0 + 0.5) * YAMNET_HOP_SEC)
        end_s = min(float(duration), (r1 + 0.5) * YAMNET_HOP_SEC)
        span = end_s - start_s
        if not (min_dur <= span <= max_dur):
            continue
        conf = float(np.mean(p_smooth[r0:r1]))
        if conf < th_mean:
            continue
        decoded.append((round(start_s, 2), round(end_s, 2), round(conf, 3)))
    return decoded


def _overlaps_existing(start: float, end: float, existing: Sequence[AcousticSegment]) -> bool:
    return any((min(end, seg.end) - max(start, seg.start)) > 10.0 for seg in existing)


def assign_onnx_segment_roles(
    intervals: Sequence[tuple[float, float, float]],
    duration: float,
    existing_oped: Sequence[AcousticSegment] = (),
) -> list[AcousticSegment]:
    """Label position-independent ONNX vocal intervals as 'op', 'ed', or 'lyric' without dropping songs."""
    candidates = [
        (s, e, c)
        for s, e, c in sorted(intervals, key=lambda item: item[0])
        if not _overlaps_existing(s, e, existing_oped)
    ]
    if not candidates:
        return []

    has_op = any(seg.kind == "op" for seg in existing_oped)
    has_ed = any(seg.kind == "ed" for seg in existing_oped)

    roles: list[str] = ["lyric"] * len(candidates)
    if duration < 300.0:
        # Short standalone clip (e.g. NCOP / NCED / PV)
        for idx, (s, e, _c) in enumerate(candidates):
            if not has_op and (e - s) >= 28.0:
                roles[idx] = "op"
                has_op = True
                break
    else:
        is_long_form = duration >= 2700.0
        op_max_span = 360.0 if is_long_form else 180.0
        ed_max_span = 660.0 if is_long_form else 240.0
        # Earliest song in the opening half (<= 45%) -> OP if not yet covered by Tier 1/2
        if not has_op:
            for idx, (s, e, _c) in enumerate(candidates):
                mid = (s + e) * 0.5
                span = e - s
                if mid <= duration * 0.45 and 30.0 <= span <= op_max_span:
                    roles[idx] = "op"
                    has_op = True
                    break
        # Latest song in the closing section (>= 65%) -> ED if not yet covered by Tier 1/2
        ed_idx = -1
        if not has_ed:
            for idx in range(len(candidates) - 1, -1, -1):
                if roles[idx] != "lyric":
                    continue
                s, e, _c = candidates[idx]
                mid = (s + e) * 0.5
                span = e - s
                if mid >= duration * 0.65 and 30.0 <= span <= ed_max_span:
                    roles[idx] = "ed"
                    has_ed = True
                    ed_idx = idx
                    break
        # Long-form movies/OVAs frequently run two contiguous full-length ED songs back-to-back
        # during the closing credit roll: mark contiguous tail songs (>= 85%, gap <= 20s) as ED too.
        if is_long_form and ed_idx > 0:
            anchor_start = candidates[ed_idx][0]
            for prev_idx in range(ed_idx - 1, -1, -1):
                if roles[prev_idx] != "lyric":
                    break
                ps, pe, _pc = candidates[prev_idx]
                pmid = (ps + pe) * 0.5
                if pmid >= duration * 0.85 and 0.0 <= (anchor_start - pe) <= 20.0 and (pe - ps) <= ed_max_span:
                    roles[prev_idx] = "ed"
                    anchor_start = ps
                else:
                    break

    segments = [
        AcousticSegment(
            kind=role,
            start=s,
            end=e,
            confidence=conf,
            source="onnx_interval",
        )
        for role, (s, e, conf) in zip(roles, candidates, strict=True)
    ]
    # Keep all OP/ED plus a duration-scaled budget of insert songs (3-4 for TV episodes, up to 16
    # for long musical films/OVAs so genuine insert songs aren't truncated).
    max_lyrics = max(3, min(16, int(max(0.0, float(duration)) // 600.0) + 2))
    oped = [seg for seg in segments if seg.kind in {"op", "ed"}]
    lyrics = sorted((seg for seg in segments if seg.kind == "lyric"), key=lambda s: -s.confidence)[:max_lyrics]
    return sorted([*oped, *lyrics], key=lambda seg: seg.start)


def onnx_span_mean_song_prob(probs: Any, start: float, end: float) -> float:
    """Return mean frame-level vocal-song probability inside [start, end] seconds."""
    import numpy as np

    arr = np.asarray(probs, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] == 0 or end <= start:
        return 0.0
    i0 = max(0, int(start / YAMNET_HOP_SEC))
    i1 = min(int(arr.shape[0]), max(i0 + 1, int(end / YAMNET_HOP_SEC) + 1))
    if i1 <= i0:
        return 0.0
    return float(np.mean(arr[i0:i1, 0]))


def stream_onnx_song_probabilities(
    ffmpeg_path: str,
    video_path: Path,
    *,
    model_dir: Path | str | None = None,
    low_priority: bool = True,
    on_16k_hop: Any = None,
    stop_event: Any = None,
) -> tuple[Any, float] | None:
    """Single-pass streaming s16le decode -> memory-adaptive YAMNet -> 1D ONNX detector.

    Returns ``(probs[T, 3], decoded_duration)`` or ``None`` if ONNX is unavailable or fails.
    """
    paths = resolve_acoustic_model_paths(model_dir)
    if paths is None or not isinstance(video_path, Path) or not video_path.is_file():
        return None
    yamnet_path, detector_path = paths
    try:
        import numpy as np

        yam_sess, det_sess = _get_cached_sessions(yamnet_path, detector_path, intra_threads=2)
        yam_kwargs: dict[str, Any] = {
            "low_priority": low_priority,
            "on_16k_hop": on_16k_hop,
        }
        if stop_event is not None:
            yam_kwargs["stop_event"] = stop_event
        feats, decoded_dur = stream_yamnet_sequence(
            ffmpeg_path,
            video_path,
            yam_sess,
            **yam_kwargs,
        )
        if decoded_dur < 30.0 or int(feats.shape[0]) == 0:
            return np.zeros((0, 3), dtype=np.float32), decoded_dur
        logits = det_sess.run(["logits"], {"features": feats[None, :, :]})[0][0]
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))
        return probs, decoded_dur
    except InterruptedError:
        raise
    except Exception:
        LOG.warning("tier3 streaming onnx song detector failed for %s; falling back", video_path.name, exc_info=True)
        return None


def run_onnx_song_probabilities(
    ffmpeg_path: str,
    video_path: Path,
    *,
    duration: float | None = None,
    model_dir: Path | str | None = None,
    low_priority: bool = True,
    wav_16k: Any = None,
) -> tuple[Any, float] | None:
    """Run frozen YAMNet + 1D interval detector once, returning (probs[T,3], effective_duration) or None."""
    paths = resolve_acoustic_model_paths(model_dir)
    if paths is None:
        return None
    if wav_16k is None and (not isinstance(video_path, Path) or not video_path.is_file()):
        return None

    yamnet_path, detector_path = paths
    try:
        import numpy as np

        yam_sess, det_sess = _get_cached_sessions(yamnet_path, detector_path, intra_threads=2)
        if wav_16k is None:
            wav_16k, decoded_dur = decode_audio_16k_mono(ffmpeg_path, video_path, low_priority=low_priority)
        else:
            decoded_dur = float(len(wav_16k)) / 16000.0
        eff_dur = float(duration) if duration and duration > 0 else decoded_dur
        if eff_dur < 30.0:
            return np.zeros((0, 3), dtype=np.float32), eff_dur
        feats = extract_yamnet_sequence(yam_sess, wav_16k).astype(np.float32)
        del wav_16k
        logits = det_sess.run(["logits"], {"features": feats[None, :, :]})[0][0]
        probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))
        return probs, eff_dur
    except Exception:
        LOG.warning("tier3 onnx song detector failed for %s; falling back to vocal_dsp", video_path.name, exc_info=True)
        return None


def detect_onnx_song_segments(
    ffmpeg_path: str,
    video_path: Path,
    *,
    duration: float | None = None,
    model_dir: Path | str | None = None,
    existing_oped: Sequence[AcousticSegment] = (),
    low_priority: bool = True,
    precomputed_probs: Any = None,
) -> list[AcousticSegment] | None:
    """Run Tier 3 ONNX vocal-song interval detection.

    Returns ``None`` when ONNX weights or runtime are unavailable (signaling fallback to ``vocal_dsp``),
    or a list of ``AcousticSegment`` (possibly empty when the episode genuinely has no extra songs).
    """
    if precomputed_probs is not None:
        eff_dur = float(duration) if duration and duration > 0 else 0.0
        if eff_dur < 30.0:
            return []
        raw_intervals = decode_onnx_song_intervals(precomputed_probs, eff_dur)
        return assign_onnx_segment_roles(raw_intervals, eff_dur, existing_oped=existing_oped)

    res = run_onnx_song_probabilities(
        ffmpeg_path,
        video_path,
        duration=duration,
        model_dir=model_dir,
        low_priority=low_priority,
    )
    if res is None:
        return None
    probs, eff_dur = res
    if eff_dur < 30.0:
        return []
    raw_intervals = decode_onnx_song_intervals(probs, eff_dur)
    return assign_onnx_segment_roles(raw_intervals, eff_dur, existing_oped=existing_oped)
