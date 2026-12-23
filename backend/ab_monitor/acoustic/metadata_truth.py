"""Tier 1 zero-cost structural OP/ED/insert-song ground truth from MKV/MP4 chapters & ASS styles.

Extracts exact human/studio-authored song intervals without time-window heuristics:
1. Embedded MKV/MP4 chapters via ``ffprobe -show_chapters`` (EN/JA/ZH OP/ED/Insert tags).
2. External sidecar or embedded ASS/SSA subtitle song-style cues (OP/ED/IN/Song/Lyric styles),
   strictly excluding AniPlayer's own AI-generated subtitles (``[aniplayer生成]``) to prevent
   any self-reinforcing feedback loop.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .analyzer import AcousticSegment

LOG = logging.getLogger("ab_monitor.acoustic.metadata_truth")

# Chapter title matchers (EN / JA / ZH).
_CHAPTER_EXCLUDE_RE = re.compile(
    r"(?:prologue|cold\s*open|pre[\s_-]*op|before\s*op|avant|アバン|本編|part\s*[abc]|"
    r"[abc]\s*パート|preview|next\s*episode|预告|預告|予告|epilogue|recap|summary|sponsor|"
    r"提供|eyecatch|アイキャッチ|cm\b)",
    re.IGNORECASE,
)
_CHAPTER_OP_RE = re.compile(
    r"(?:^|\b)(?:op(?:\s*\d+)?|opening(?:\s*(?:theme|song|credits?))?|intro(?:duction)?)"
    r"(?:\b|$)|オープニング|片头曲?|片頭曲?|主题曲|主題曲",
    re.IGNORECASE,
)
_CHAPTER_ED_RE = re.compile(
    r"(?:^|\b)(?:ed(?:\s*\d+)?|ending(?:\s*(?:theme|song|credits?))?|outro|(?:end\s*)?credits?)"
    r"(?:\b|$)|エンディング|片尾曲?|片尾",
    re.IGNORECASE,
)
_CHAPTER_INSERT_RE = re.compile(
    r"(?:^|\b)(?:insert\s*song|in(?:\s*\d+)?)(?:\b|$)|挿入歌|插曲|插入曲",
    re.IGNORECASE,
)

# ASS style matchers (case-insensitive).
_ASS_SELF_GENERATED_RE = re.compile(r"(?:\[aniplayer生成\]|aniplayer[_\s-]*ai)", re.IGNORECASE)
_ASS_STYLE_EXCLUDE_RE = re.compile(
    r"(?:dialogue|default|sign|screen|title|note|staff|comment|caption|sub\b|preview|next|"
    r"预告|予告|注释|注釋|屏幕|标题|標題|对话|對話|台词|台詞|normal|main)",
    re.IGNORECASE,
)
_ASS_OP_STYLE_RE = re.compile(
    r"(?:^|[\s_\-\.\[\(])op(?:[\s_\-\.\]\)]|\d|$|jp|cn|zh|ch|sc|tc|en|romaji|kanji|lyric|sub|k|fx)"
    r"|opening|オープニング|片头|片頭",
    re.IGNORECASE,
)
_ASS_ED_STYLE_RE = re.compile(
    r"(?:^|[\s_\-\.\[\(])ed(?:[\s_\-\.\]\)]|\d|$|jp|cn|zh|ch|sc|tc|en|romaji|kanji|lyric|sub|k|fx)"
    r"|ending|エンディング|片尾",
    re.IGNORECASE,
)
_ASS_INSERT_STYLE_RE = re.compile(
    r"(?:^|[\s_\-\.\[\(])(?:in|tm)(?:[\s_\-\.\]\)]|\d|$|jp|cn|zh|ch|sc|tc|en|romaji|kanji|lyric)"
    r"|insert|lyric|song|歌曲|歌词|歌詞|插曲|挿入歌|插入曲",
    re.IGNORECASE,
)

_ASS_OVERRIDE_RE = re.compile(r"\{[^}]*\}")
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})(?:\.(\d{1,3}))?$")


def derive_ffprobe_path(ffmpeg_path: str) -> str:
    """Resolve sibling ffprobe executable from ffmpeg path."""
    raw = str(ffmpeg_path or "").strip()
    if not raw or raw == "ffmpeg":
        return "ffprobe"
    p = Path(raw)
    name = p.name
    if "ffmpeg" in name.lower():
        probe_name = re.sub(r"ffmpeg", "ffprobe", name, flags=re.IGNORECASE)
        candidate = p.with_name(probe_name)
        if candidate.exists():
            return str(candidate)
    return "ffprobe"


def classify_chapter_title(title: str) -> str | None:
    """Classify a chapter title into 'op', 'ed', 'lyric', or None."""
    cleaned = str(title or "").strip()
    if not cleaned:
        return None
    if _CHAPTER_EXCLUDE_RE.search(cleaned):
        return None
    if _CHAPTER_OP_RE.search(cleaned):
        return "op"
    if _CHAPTER_ED_RE.search(cleaned):
        return "ed"
    if _CHAPTER_INSERT_RE.search(cleaned):
        return "lyric"
    return None


def _parse_chapter_segments(
    chapters: Any,
    *,
    duration: float | None = None,
) -> list[AcousticSegment]:
    if not isinstance(chapters, list) or not chapters:
        return []

    found: list[AcousticSegment] = []
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        tags = ch.get("tags") if isinstance(ch.get("tags"), dict) else {}
        title = str((tags or {}).get("title") or (tags or {}).get("TITLE") or "").strip()
        kind = classify_chapter_title(title)
        if kind is None:
            continue
        try:
            start = float(ch.get("start_time") or 0)
            end = float(ch.get("end_time") or 0)
        except (TypeError, ValueError):
            continue
        if duration is not None and duration > 0:
            end = min(end, float(duration))
        span = end - start
        min_span = 25.0 if kind == "lyric" else 30.0
        is_long_form = duration is not None and float(duration) >= 2700.0
        if is_long_form:
            max_span = 360.0 if kind == "op" else 660.0
        else:
            max_span = 300.0 if kind == "lyric" else (240.0 if kind == "ed" else 180.0)
        if not (min_span <= span <= max_span):
            continue
        found.append(
            AcousticSegment(
                kind=kind,
                start=round(max(0.0, start), 2),
                end=round(end, 2),
                confidence=0.99,
                source="chapter",
            )
        )
    return _dedupe_segments_by_kind_and_overlap(found)


def _probe_chapters_and_sub_streams(
    ffmpeg_path: str,
    video_path: Path,
    *,
    timeout: float = 12.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Single ffprobe call retrieving both chapters and subtitle stream metadata."""
    ffprobe = derive_ffprobe_path(ffmpeg_path)
    cmd = [
        ffprobe,
        "-v", "error",
        "-print_format", "json",
        "-show_chapters",
        "-select_streams", "s",
        "-show_entries", "stream=index,codec_name:stream_tags=title,language",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return [], []
    if res.returncode != 0 or not res.stdout:
        return [], []
    try:
        doc = json.loads(res.stdout.decode("utf-8", "replace"))
    except ValueError:
        return [], []
    raw_ch = doc.get("chapters")
    raw_st = doc.get("streams")
    chapters = [c for c in raw_ch if isinstance(c, dict)] if isinstance(raw_ch, list) else []
    streams = [s for s in raw_st if isinstance(s, dict)] if isinstance(raw_st, list) else []
    return chapters, streams


def extract_chapter_segments(
    ffmpeg_path: str,
    video_path: Path,
    *,
    duration: float | None = None,
    timeout: float = 12.0,
) -> list[AcousticSegment]:
    """Extract OP/ED/insert intervals from embedded MKV/MP4 chapters via ffprobe."""
    if not video_path.is_file():
        return []
    ffprobe = derive_ffprobe_path(ffmpeg_path)
    cmd = [
        ffprobe,
        "-v", "error",
        "-print_format", "json",
        "-show_chapters",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0 or not res.stdout:
        return []
    try:
        doc = json.loads(res.stdout.decode("utf-8", "replace"))
    except ValueError:
        return []
    return _parse_chapter_segments(doc.get("chapters"), duration=duration)


def classify_ass_style(style: str) -> str | None:
    """Classify an ASS style name into 'op', 'ed', 'lyric', or None."""
    cleaned = str(style or "").strip()
    if not cleaned:
        return None
    if _ASS_OP_STYLE_RE.search(cleaned):
        return "op"
    if _ASS_ED_STYLE_RE.search(cleaned):
        return "ed"
    if _ASS_STYLE_EXCLUDE_RE.search(cleaned):
        return None
    if _ASS_INSERT_STYLE_RE.search(cleaned):
        return "lyric"
    return None


def _parse_ass_time(raw: str) -> float | None:
    m = _ASS_TIME_RE.match(str(raw or "").strip())
    if not m:
        return None
    hours = int(m.group(1))
    minutes = int(m.group(2))
    seconds = int(m.group(3))
    frac_str = m.group(4) or "0"
    if len(frac_str) == 1:
        frac = int(frac_str) / 10.0
    elif len(frac_str) == 2:
        frac = int(frac_str) / 100.0
    else:
        frac = int(frac_str[:3]) / 1000.0
    return hours * 3600.0 + minutes * 60.0 + seconds + frac


def parse_ass_song_segments(
    ass_text: str,
    *,
    duration: float | None = None,
    max_gap_sec: float = 18.0,
) -> list[AcousticSegment]:
    """Parse OP/ED/insert-song clusters from raw ASS/SSA subtitle text."""
    if not ass_text or _ASS_SELF_GENERATED_RE.search(ass_text[:1200]):
        return []

    events_by_kind: dict[str, list[tuple[float, float]]] = {"op": [], "ed": [], "lyric": []}
    in_events = False
    format_fields: list[str] = []
    idx_start = 1
    idx_end = 2
    idx_style = 3
    idx_text = 9

    for raw_line in ass_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_events = line.lower() == "[events]"
            continue
        if not in_events:
            continue
        lower = line.lower()
        if lower.startswith("format:"):
            format_fields = [f.strip().lower() for f in line.split(":", 1)[1].split(",")]
            if "start" in format_fields:
                idx_start = format_fields.index("start")
            if "end" in format_fields:
                idx_end = format_fields.index("end")
            if "style" in format_fields:
                idx_style = format_fields.index("style")
            if "text" in format_fields:
                idx_text = format_fields.index("text")
            continue
        if not lower.startswith("dialogue:"):
            continue
        body = line.split(":", 1)[1].lstrip()
        max_split = max(idx_start, idx_end, idx_style, idx_text)
        parts = body.split(",", max_split)
        if len(parts) <= max(idx_start, idx_end, idx_style):
            continue
        kind = classify_ass_style(parts[idx_style])
        if kind is None:
            continue
        text_val = parts[idx_text] if idx_text < len(parts) else ""
        plain_text = _ASS_OVERRIDE_RE.sub("", text_val).replace("\\N", " ").replace("\\n", " ").strip()
        if not plain_text:
            continue
        t0 = _parse_ass_time(parts[idx_start])
        t1 = _parse_ass_time(parts[idx_end])
        if t0 is None or t1 is None or t1 <= t0:
            continue
        if duration is not None and duration > 0:
            if t0 >= duration:
                continue
            t1 = min(t1, float(duration))
        events_by_kind[kind].append((t0, t1))

    segments: list[AcousticSegment] = []
    for kind, cues in events_by_kind.items():
        if not cues:
            continue
        cues.sort(key=lambda item: (item[0], item[1]))
        clusters: list[tuple[float, float, int]] = []
        c_start, c_end = cues[0]
        distinct_starts = [c_start]
        for t0, t1 in cues[1:]:
            if t0 - c_end <= max_gap_sec:
                c_end = max(c_end, t1)
                if t0 - distinct_starts[-1] >= 0.4:
                    distinct_starts.append(t0)
            else:
                clusters.append((c_start, c_end, len(distinct_starts)))
                c_start, c_end = t0, t1
                distinct_starts = [c_start]
        clusters.append((c_start, c_end, len(distinct_starts)))

        min_span = 25.0 if kind == "lyric" else 30.0
        is_long_form = duration is not None and float(duration) >= 2700.0
        if is_long_form:
            max_span = 360.0 if kind == "op" else 660.0
        else:
            max_span = 300.0 if kind == "lyric" else (240.0 if kind == "ed" else 180.0)
        for c_start, c_end, n_lines in clusters:
            span = c_end - c_start
            if n_lines < 4 or not (min_span <= span <= max_span):
                continue
            segments.append(
                AcousticSegment(
                    kind=kind,
                    start=round(max(0.0, c_start), 2),
                    end=round(c_end, 2),
                    confidence=0.97,
                    source="ass_style",
                )
            )
    return _dedupe_segments_by_kind_and_overlap(segments)


def _find_external_ass_files(video_path: Path) -> list[Path]:
    """Locate sibling external .ass/.ssa subtitle files for video_path, skipping AniPlayer AI subs."""
    parent = video_path.parent
    stem_lower = video_path.stem.lower()
    if not parent.is_dir():
        return []
    matches: list[Path] = []
    try:
        for child in sorted(parent.iterdir()):
            if not child.is_file():
                continue
            if child.suffix.lower() not in {".ass", ".ssa"}:
                continue
            name_lower = child.name.lower()
            if _ASS_SELF_GENERATED_RE.search(name_lower):
                continue
            if child.stem.lower() == stem_lower or name_lower.startswith(stem_lower + "."):
                matches.append(child)
    except OSError:
        return []
    return matches[:3]


def _extract_embedded_ass_segments(
    ffmpeg_path: str,
    video_path: Path,
    *,
    duration: float | None = None,
    low_priority: bool = True,
    timeout: float = 15.0,
    preprobed_streams: Sequence[dict[str, Any]] | None = None,
) -> list[AcousticSegment]:
    if preprobed_streams is None:
        ffprobe = derive_ffprobe_path(ffmpeg_path)
        probe_cmd = [
            ffprobe,
            "-v", "error",
            "-select_streams", "s",
            "-show_entries", "stream=index,codec_name:stream_tags=title,language",
            "-of", "json",
            str(video_path),
        ]
        try:
            probe = subprocess.run(probe_cmd, capture_output=True, timeout=min(10.0, timeout), check=False)
        except (OSError, subprocess.SubprocessError):
            return []
        if probe.returncode != 0 or not probe.stdout:
            return []
        try:
            streams = json.loads(probe.stdout.decode("utf-8", "replace")).get("streams") or []
        except ValueError:
            return []
    else:
        streams = list(preprobed_streams)

    ass_indices: list[int] = []
    for sub_pos, stream in enumerate(streams):
        if not isinstance(stream, dict):
            continue
        codec = str(stream.get("codec_name") or "").lower()
        if codec not in {"ass", "ssa"}:
            continue
        tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
        title = str((tags or {}).get("title") or "")
        if _ASS_SELF_GENERATED_RE.search(title):
            continue
        ass_indices.append(sub_pos)

    collected: list[AcousticSegment] = []
    for sub_pos in ass_indices[:2]:
        cmd: list[str] = []
        if low_priority and os.name == "posix":
            cmd.extend(["nice", "-n", "15"])
        cmd.extend([
            ffmpeg_path,
            "-nostdin",
            "-v", "error",
            "-i", str(video_path),
            "-map", f"0:s:{sub_pos}",
            "-f", "ass",
            "pipe:1",
        ])
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if res.returncode != 0 or not res.stdout:
            continue
        text = res.stdout.decode("utf-8", "replace")
        segs = parse_ass_song_segments(text, duration=duration)
        if segs:
            collected.extend(segs)
            if any(s.kind == "op" for s in collected) and any(s.kind == "ed" for s in collected):
                break
    return _dedupe_segments_by_kind_and_overlap(collected)


def _overlaps_any(seg: AcousticSegment, existing: Sequence[AcousticSegment], min_overlap: float = 10.0) -> bool:
    return any(min(seg.end, other.end) - max(seg.start, other.start) >= min_overlap for other in existing)


def _dedupe_segments_by_kind_and_overlap(segments: Sequence[AcousticSegment]) -> list[AcousticSegment]:
    ordered = sorted(segments, key=lambda s: (-s.confidence, -(s.end - s.start), s.start))
    kept: list[AcousticSegment] = []
    for seg in ordered:
        if _overlaps_any(seg, kept, min_overlap=10.0):
            continue
        kept.append(seg)
    return sorted(kept, key=lambda s: s.start)


def extract_metadata_song_segments(
    ffmpeg_path: str,
    video_path: Path,
    *,
    duration: float | None = None,
    low_priority: bool = True,
) -> list[AcousticSegment]:
    """Tier 1 extraction: single ffprobe for chapters + subtitle stream check, plus external/embedded ASS."""
    if not isinstance(video_path, Path) or not video_path.is_file():
        return []
    raw_chapters, sub_streams = _probe_chapters_and_sub_streams(ffmpeg_path, video_path)
    chapters = _parse_chapter_segments(raw_chapters, duration=duration)

    ass_segs: list[AcousticSegment] = []
    for sub_path in _find_external_ass_files(video_path):
        try:
            raw_bytes = sub_path.read_bytes()
        except OSError:
            continue
        text = ""
        for enc in ("utf-8-sig", "utf-16", "gb18030", "utf-8"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw_bytes.decode("utf-8", "replace")
        ass_segs.extend(parse_ass_song_segments(text, duration=duration))

    # Skip expensive full-file MKV embedded ASS demux when chapters already cover both OP and ED,
    # or when ffprobe confirms no embedded ASS/SSA streams exist (e.g. Netflix SRT-only MKVs).
    chapters_cover_oped = (
        any(s.kind == "op" for s in chapters) and any(s.kind == "ed" for s in chapters)
    )
    has_embedded_ass = any(
        str(st.get("codec_name") or "").lower() in {"ass", "ssa"} for st in sub_streams
    )
    if not ass_segs and not chapters_cover_oped and has_embedded_ass and video_path.suffix.lower() in {".mkv", ".mka"}:
        ass_segs = _extract_embedded_ass_segments(
            ffmpeg_path,
            video_path,
            duration=duration,
            low_priority=low_priority,
            preprobed_streams=sub_streams,
        )

    merged: list[AcousticSegment] = list(chapters)
    for seg in _dedupe_segments_by_kind_and_overlap(ass_segs):
        if _overlaps_any(seg, merged, min_overlap=10.0):
            continue
        merged.append(seg)
    return sorted(merged, key=lambda s: s.start)
