"""NCM-AFP continuity boundary refinement for detected vocal song intervals.

When loud character dialogue overlaps the intro or second half of an OP/ED/insert song,
pure audio-energy/ONNX classifiers can drop below threshold early (e.g. detecting 43 s
instead of the true ~90 s song). Because NCM-AFP returns the matched studio track offset
``start_offset_ms``, every matched probe defines a wall-clock alignment
``song_origin_sec = probe_pos - start_offset_ms / 1000.0``.

Probing past the detected boundaries and accepting only hits that match the exact same
song AND stay time-locked to ``song_origin_sec`` (±2.5 s) recovers dialogue-covered song
tails and intros with ~1-2 s accuracy while exiting in 1-2 probes on clean boundaries.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .ncm_afp import (
    FFT_LEN,
    RecognizedSong,
    _same_recognized_song,
    encode_fingerprint,
    extract_clip_pcm,
    match_netease_fingerprint,
)

LOG = logging.getLogger("ab_monitor.acoustic.song_boundaries")

_AUTHORITATIVE_BOUNDARY_SOURCES = frozenset({"chapter", "ass_style"})
_ORIGIN_TOLERANCE_SEC = 2.5
_MAX_FORWARD_EXTEND_SEC = 120.0
_MAX_BACKWARD_EXTEND_SEC = 10.0
_FORWARD_STEP_SEC = 9.0
_BACKWARD_STEP_SEC = 4.0
_MAX_CONSECUTIVE_MISSES = 2


def refine_song_interval_boundaries(
    ffmpeg_path: str,
    video_path: Path,
    start_sec: float,
    end_sec: float,
    total_duration: float,
    matched_song: RecognizedSong,
    *,
    source: str = "",
    prev_bound: float = 0.0,
    next_bound: float | None = None,
    opener: Any = None,
    low_priority: bool = False,
    stop_event: Any = None,
) -> tuple[float, float, bool]:
    """Refine ``(start_sec, end_sec)`` via time-locked NCM-AFP continuity probes.

    Returns ``(refined_start, refined_end, changed)``. Never overrides authoritative
    chapter/ASS boundaries or crosses into neighboring song segments.
    """
    orig_start = round(float(start_sec), 2)
    orig_end = round(float(end_sec), 2)
    if (
        source in _AUTHORITATIVE_BOUNDARY_SOURCES
        or matched_song.song_origin_sec is None
        or not isinstance(video_path, Path)
        or not video_path.is_file()
        or total_duration <= 0.0
        or orig_end <= orig_start
    ):
        return orig_start, orig_end, False

    origin = float(matched_song.song_origin_sec)

    def _matches_same_pass(probe_start: float, dur: int) -> bool:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("boundary refinement canceled")
        if probe_start < 0.0 or probe_start + dur > total_duration + 0.5:
            return False
        try:
            pcm = extract_clip_pcm(
                ffmpeg_path,
                video_path,
                probe_start,
                dur,
                low_priority=low_priority, stop_event=stop_event,
            )
            if len(pcm) < FFT_LEN * 2:
                return False
            fp_b64, peaks, bucket = encode_fingerprint(pcm)
            if peaks < 8:
                return False
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("boundary refinement canceled")
            hit = match_netease_fingerprint(fp_b64, bucket, opener=opener)
            if hit is None or not _same_recognized_song(hit, matched_song):
                return False
            hit_origin = probe_start - (hit.start_offset_ms / 1000.0)
            return abs(hit_origin - origin) <= _ORIGIN_TOLERANCE_SEC
        except Exception as exc:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("boundary refinement canceled") from exc
            LOG.debug("song boundary probe failed at %.1fs (%ds)", probe_start, dur, exc_info=True)
            return False

    new_start = orig_start
    new_end = orig_end

    # ---- 1. Forward extension (recovers dialogue-covered chorus/outro tails) ----
    max_end = min(
        float(total_duration),
        (float(next_bound) - 0.5) if next_bound is not None else float(total_duration),
        orig_end + _MAX_FORWARD_EXTEND_SEC,
    )
    if matched_song.duration_ms > 0:
        max_end = min(max_end, origin + matched_song.duration_ms / 1000.0 + 3.0)

    cursor = orig_end + 1.5
    consecutive_misses = 0
    last_hit_start: float | None = None
    last_hit_end = orig_end
    while cursor + 3.0 <= max_end and consecutive_misses < _MAX_CONSECUTIVE_MISSES:
        probe_dur = 6 if cursor + 6.0 <= max_end else 3
        if _matches_same_pass(cursor, probe_dur):
            last_hit_start = cursor
            last_hit_end = min(max_end, cursor + probe_dur)
            consecutive_misses = 0
        else:
            consecutive_misses += 1
        cursor += _FORWARD_STEP_SEC

    if last_hit_start is not None and last_hit_end > orig_end:
        # Fine-tune exact ending edge using short 3 s clips stepping +2 s.
        edge_cursor = last_hit_start + 3.0
        edge_limit = min(max_end, last_hit_end + 5.0)
        steps = 0
        while edge_cursor + 3.0 <= edge_limit and steps < 3:
            steps += 1
            if _matches_same_pass(edge_cursor, 3):
                last_hit_end = min(max_end, edge_cursor + 3.0)
                edge_cursor += 2.0
            else:
                break
        new_end = round(max(orig_end, last_hit_end), 2)

    # ---- 2. Backward extension (recovers dialogue-covered intro/opening) ----
    min_start = max(
        0.0,
        float(prev_bound) + 0.5 if prev_bound > 0.0 else 0.0,
        origin - 0.5,
        orig_start - _MAX_BACKWARD_EXTEND_SEC,
    )
    if orig_start - min_start >= 3.0:
        back_cursor = orig_start - _BACKWARD_STEP_SEC
        steps = 0
        while back_cursor >= min_start - 0.5 and steps < 3:
            steps += 1
            clamped = max(min_start, back_cursor)
            if _matches_same_pass(clamped, 4):
                new_start = round(min(new_start, clamped), 2)
                back_cursor -= _BACKWARD_STEP_SEC
            else:
                break

    changed = abs(new_start - orig_start) >= 1.0 or abs(new_end - orig_end) >= 1.0
    if changed:
        LOG.info(
            "ncm-afp refined song boundaries title=%r %.2f..%.2fs -> %.2f..%.2fs (origin=%.2fs)",
            matched_song.title,
            orig_start,
            orig_end,
            new_start,
            new_end,
            origin,
        )
    return new_start, new_end, changed
