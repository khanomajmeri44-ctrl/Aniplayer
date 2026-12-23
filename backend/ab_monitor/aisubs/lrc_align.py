"""Timestamped LRC lyric alignment & concurrent dialogue/lyric track separation.

When an OP/ED/insert song plays underneath loud foreground character dialogue,
ASR transcribes the character dialogue rather than the background singing.
Given a time-locked NetEase NCM-AFP match (``song_origin_sec`` + ``lyrics_lrc``),
this module:
1. Measures lexical overlap between ASR cues and reference song lyrics so
   dialogue spoken over a song is never misclassified as song lyrics.
2. Projects timestamped LRC lines onto the video timeline
   (``video_t = song_origin_sec + lrc_t``) as an independent top lyric track
   (``role = op|ed|lyric``, ``lyric_source = "ncm_lrc"``) whenever ASR did not
   already capture the song lyrics, while keeping all concurrent character
   dialogue cues intact on the bottom track.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..acoustic.ncm_afp import strip_lyric_ruby

_SONG_KINDS = frozenset({"op", "ed", "lyric"})
_PUNCT_WS_RE = re.compile(r"[\s\u3000、，,。．.？！?!…・･·~〜\-—―「」『』（）()\[\]【】\"'`]+")


def _normalize_lyric_compare(text: str) -> str:
    cleaned = strip_lyric_ruby(str(text or ""))
    return _PUNCT_WS_RE.sub("", cleaned).casefold()


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def cue_matches_lyrics_text(cue_text: str, lyric_text: str) -> float:
    """Return 0.0..1.0 lexical containment similarity between a cue and a lyric snippet."""
    a = _normalize_lyric_compare(cue_text)
    b = _normalize_lyric_compare(lyric_text)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        shorter = min(len(a), len(b))
        longer = max(len(a), len(b))
        if shorter >= 3 or shorter / max(1, longer) >= 0.5:
            return 1.0
    if min(len(a), len(b)) < 3:
        common = set(a) & set(b)
        return len(common) / max(1, min(len(a), len(b)))
    bg_a = _bigrams(a)
    bg_b = _bigrams(b)
    if not bg_a or not bg_b:
        return 0.0
    inter = len(bg_a & bg_b)
    return inter / max(1, min(len(bg_a), len(bg_b)))


def block_matches_lyrics_ref(cues: Sequence[Mapping[str, Any]], lyrics_ref: str) -> float:
    """Return fraction of cues in *cues* that match any line of *lyrics_ref* (0.0..1.0)."""
    if not cues or not str(lyrics_ref or "").strip():
        return 0.0
    ref_lines = [
        _normalize_lyric_compare(line)
        for line in str(lyrics_ref).splitlines()
        if _normalize_lyric_compare(line)
    ]
    if not ref_lines:
        return 0.0
    ref_joined = "".join(ref_lines)
    hits = 0
    valid = 0
    for cue in cues:
        norm = _normalize_lyric_compare(str(cue.get("text") or ""))
        if len(norm) < 2:
            continue
        valid += 1
        if len(norm) >= 4 and norm in ref_joined:
            hits += 1
            continue
        best = max((cue_matches_lyrics_text(norm, line) for line in ref_lines), default=0.0)
        if best >= 0.32:
            hits += 1
    return (hits / valid) if valid > 0 else 0.0


def _project_interval_lrc_lines(
    interval: Mapping[str, Any],
    *,
    total_duration: float | None = None,
) -> list[dict[str, Any]]:
    """Project one acoustic interval's ``lyrics_lrc`` onto video timestamps clipped to the interval."""
    kind = str(interval.get("kind") or "").strip().lower()
    if kind not in _SONG_KINDS:
        return []
    raw_origin = interval.get("song_origin_sec")
    if not isinstance(raw_origin, (int, float)) or not math.isfinite(float(raw_origin)):
        return []
    origin = float(raw_origin)
    raw_lrc = interval.get("lyrics_lrc")
    if not isinstance(raw_lrc, list) or len(raw_lrc) < 2:
        return []
    seg_start = float(interval.get("start") or 0.0)
    seg_end = float(interval.get("end") or 0.0)
    if seg_end <= seg_start + 5.0:
        return []
    upper_limit = float(total_duration) if total_duration and total_duration > 0 else (seg_end + 10.0)

    timed: list[tuple[float, str]] = []
    for row in raw_lrc:
        if not isinstance(row, Mapping):
            continue
        raw_t = row.get("t")
        if not isinstance(raw_t, (int, float)) or not math.isfinite(float(raw_t)):
            continue
        text = strip_lyric_ruby(str(row.get("text") or ""))
        if not text:
            continue
        v_start = round(origin + float(raw_t), 3)
        timed.append((v_start, text))
    if not timed:
        return []
    timed.sort(key=lambda item: item[0])

    projected: list[dict[str, Any]] = []
    win_lo = max(0.0, seg_start - 1.5)
    win_hi = min(upper_limit, seg_end - 0.3)
    for idx, (v_start, text) in enumerate(timed):
        if v_start < win_lo or v_start > win_hi:
            continue
        next_start = timed[idx + 1][0] if idx + 1 < len(timed) else (seg_end + 1.0)
        natural_span = min(9.5, max(4.0, len(text) * 0.42 + 2.2))
        hard_cap = min(upper_limit, seg_end + 1.0, next_start - 0.12)
        v_end = min(v_start + natural_span, hard_cap)
        if v_end < v_start + 1.2:
            v_end = min(upper_limit, seg_end + 1.0, next_start - 0.04, v_start + 1.2)
        if v_end <= v_start + 0.35:
            continue
        projected.append({
            "start": round(v_start, 3),
            "end": round(v_end, 3),
            "text": text,
            "speaker": f"song_{kind}",
            "role": kind,
            "lyric_source": "ncm_lrc",
        })
    return projected if len(projected) >= 2 else []


def interval_has_aligned_lrc(
    interval: Mapping[str, Any],
    *,
    total_duration: float | None = None,
) -> bool:
    """Return True when *interval* already carries >= 2 time-locked LRC lines inside its span."""
    return len(_project_interval_lrc_lines(interval, total_duration=total_duration)) >= 2


def inject_aligned_song_lyrics(
    cues: Sequence[Mapping[str, Any]],
    acoustic_intervals: Sequence[Mapping[str, Any]] | None,
    *,
    total_duration: float | None = None,
) -> list[dict[str, Any]]:
    """Inject aligned top-track song lyric cues when ASR missed the song (e.g. drowned out by dialogue).

    - Preserves all foreground character dialogue cues untouched (timestamps, speakers, overlap_ids);
    - Skips injection for intervals where ASR already transcribed >= 45% of the LRC lines;
    - Deduplicates any isolated stray ASR cue inside an injected interval that literally repeats
      an injected LRC line at the same time;
    - Sorts combined cues chronologically and re-indexes IDs cleanly (``s0001..sNNNN``).
    """
    base_cues = [dict(cue) for cue in cues]
    if not acoustic_intervals:
        return base_cues

    injected_all: list[dict[str, Any]] = []
    drop_asr_indices: set[int] = set()

    for interval in acoustic_intervals:
        if not isinstance(interval, Mapping):
            continue
        projected = _project_interval_lrc_lines(interval, total_duration=total_duration)
        if not projected:
            continue
        seg_start = float(interval.get("start") or 0.0)
        seg_end = float(interval.get("end") or 0.0)
        nearby_asr = [
            (idx, cue)
            for idx, cue in enumerate(base_cues)
            if (seg_start - 1.5) <= ((float(cue.get("start") or 0.0) + float(cue.get("end") or 0.0)) * 0.5) <= (seg_end + 1.5)
        ]

        matched_lines = 0
        for lrc_cue in projected:
            lrc_s = float(lrc_cue["start"])
            lrc_text = str(lrc_cue["text"])
            if any(
                abs(float(asr_cue.get("start") or 0.0) - lrc_s) <= 4.5
                and cue_matches_lyrics_text(str(asr_cue.get("text") or ""), lrc_text) >= 0.35
                for _idx, asr_cue in nearby_asr
            ):
                matched_lines += 1

        if (matched_lines / len(projected)) >= 0.45:
            # ASR already captured these song lyrics; avoid duplicating them.
            continue

        # ASR missed the singing (silent gap or loud concurrent character dialogue).
        # Drop any stray 1-2 ASR cues that literally duplicate an injected lyric line so the
        # same lyric never appears on both top and bottom tracks; keep all character dialogue intact.
        for asr_idx, asr_cue in nearby_asr:
            asr_s = float(asr_cue.get("start") or 0.0)
            asr_text = str(asr_cue.get("text") or "")
            if any(
                abs(float(lrc_cue["start"]) - asr_s) <= 4.0
                and cue_matches_lyrics_text(asr_text, str(lrc_cue["text"])) >= 0.45
                for lrc_cue in projected
            ):
                drop_asr_indices.add(asr_idx)

        injected_all.extend(projected)

    if not injected_all:
        return base_cues

    combined = [cue for idx, cue in enumerate(base_cues) if idx not in drop_asr_indices]
    combined.extend(injected_all)
    combined.sort(
        key=lambda item: (
            float(item.get("start") or 0.0),
            float(item.get("end") or 0.0),
            0 if item.get("lyric_source") == "ncm_lrc" else 1,
        )
    )
    for index, cue in enumerate(combined):
        cue["id"] = f"s{index + 1:04d}"
    return combined
