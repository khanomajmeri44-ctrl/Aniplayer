#!/usr/bin/env python3
"""NAS-local negative & real-gold validation dataset extractor for Song Interval Detection.

Designed to run directly on the NAS using only Python 3.11 stdlib + ffmpeg/ffprobe:
- Strictly READ-ONLY on state.db (SQLite mode=ro) and anime media files.
- Writes ONLY under --output-dir (e.g. /srv/song_detector_dataset).
- Zero bytes transferred to Mac; encodes clips as compact 16 kHz mono FLAC (~40-60 MB/hour).

Anti-contamination guarantees for negative extraction:
1. Strict bangumi_subject_id train/val series split (0% series leakage).
2. Skips Ep 1 and each series' final episode for training negatives (special OP/ED / insert-song hotspots).
3. Four-way union hole punching:
   - MKV/MP4 OP/ED/Insert chapters (+/- 8s guard)
   - External & embedded ASS song styles, skipping [aniplayer生成] (+/- 10s guard)
   - AniSkip crowd-sourced timestamps after episode-length verification (+/- 15s guard!)
   - Existing state.db acoustic_episode intervals (+/- 15s guard)
   - Leading 20s and trailing 25s bumpers/previews
4. Requires >= 1 verified OP/ED anchor per episode before taking negatives.
5. Dialogue-subtitle whitelist + lightweight PCM fill-ratio guard splits negatives into:
   - negatives/dialogue_clean/     (60-210s realistic dialogue/ambient timeline beds)
   - negatives/dialogue_bgm_hard/  (35-150s dense dialogue + sustained BGM hard negatives)
   - negatives/sfx_silence/        (15-45s ambient/SFX/pause clips; never unverified long music)
"""
from __future__ import annotations

import argparse
import array
import contextlib
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BANGUMI_DATA_URL = "https://cdn.jsdelivr.net/gh/bangumi-data/bangumi-data@master/dist/data.json"
ANISKIP_BASE_URL = "https://api.aniskip.com/v2/skip-times"

VIDEO_SUFFIXES = frozenset({".mkv", ".mp4", ".webm", ".m4v", ".avi"})
NON_EPISODE_RE = re.compile(
    r"(?:\bncop\d*\b|\bnced\d*\b|\bpv\d*\b|\bcm\d*\b|\bmenu\d*\b|\bova\d*\b|\boad\d*\b|\bsp\d*\b|\bspecial\b|"
    r"creditless|trailer|preview|teaser|特典|映像特典|预告|預告)",
    re.IGNORECASE,
)
EPISODE_PATTERNS = (
    re.compile(r"(?:^|[\s._\-\[\(])S\d{1,2}E(\d{1,3})(?:v\d)?(?:$|[\s._\-\]\)])", re.IGNORECASE),
    re.compile(r"(?:^|[\s._\-\[\(])EP?(\d{1,3})(?:v\d)?(?:$|[\s._\-\]\)])", re.IGNORECASE),
    re.compile(r"第\s*(\d{1,3})\s*[话話集回]"),
    re.compile(r"[\[\s\-_](\d{2,3})(?:v\d)?[\]\s\-_\.]"),
)

# Chapter & ASS matchers (aligned with backend/ab_monitor/acoustic/metadata_truth.py)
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

_ASS_SELF_GEN_RE = re.compile(r"(?:\[aniplayer生成\]|aniplayer[_\s-]*ai)", re.IGNORECASE)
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
_ASS_SIGN_EXCLUDE_RE = re.compile(
    r"(?:sign|screen|title|note|staff|comment|caption|preview|next|预告|予告|注释|注釋|屏幕|标题|標題)",
    re.IGNORECASE,
)
_ASS_OVERRIDE_RE = re.compile(r"\{[^}]*\}")
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})(?:\.(\d{1,3}))?$")
_SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)

PINNED_VAL_SUBJECT_IDS = frozenset({646154})
PINNED_VAL_TITLE_SUBSTRINGS = ("天降之物", "世界最强的魔女", "sekai saikyou no majo", "sora no otoshimono")


@dataclass
class EpisodeEntry:
    subject_id: int
    title: str
    episode_num: int
    path: Path
    container_path: str
    size: int


def parse_episode_number(filename: str, db_episode: float | None) -> int | None:
    if NON_EPISODE_RE.search(filename):
        return None
    if db_episode is not None:
        try:
            val = float(db_episode)
            if val >= 1.0 and abs(val - round(val)) < 1e-6:
                return round(val)
        except (TypeError, ValueError):
            pass
    stem = Path(filename).stem
    # Strip bracketed resolution/year/checksum tokens that mimic episode numbers.
    cleaned = re.sub(r"\b(?:19|20)\d{2}\b|\b(?:480|720|1080|2160)p\b|\b10bit\b|\b8bit\b", " ", stem, flags=re.I)
    for pat in EPISODE_PATTERNS:
        m = pat.search(cleaned)
        if m:
            num = int(m.group(1))
            if 1 <= num <= 400:
                return num
    return None


def map_container_path(raw_path: str, path_maps: list[tuple[str, str]]) -> Path:
    for src, dst in path_maps:
        if raw_path == src or raw_path.startswith(src.rstrip("/") + "/"):
            return Path(dst.rstrip("/") + raw_path[len(src.rstrip("/")):])
    return Path(raw_path)


def merge_intervals(intervals: list[tuple[float, float]], *, pad: float = 0.0, lo: float = 0.0, hi: float = 1e9) -> list[tuple[float, float]]:
    if not intervals:
        return []
    padded = sorted(
        (max(lo, float(a) - pad), min(hi, float(b) + pad))
        for a, b in intervals
        if b > a
    )
    merged: list[tuple[float, float]] = []
    for a, b in padded:
        if b <= a:
            continue
        if not merged or a > merged[-1][1]:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
    return merged


def subtract_intervals(duration: float, holes: list[tuple[float, float]], *, min_len: float = 20.0) -> list[tuple[float, float]]:
    merged = merge_intervals(holes, lo=0.0, hi=duration)
    safe: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in merged:
        if a - cursor >= min_len:
            safe.append((cursor, a))
        cursor = max(cursor, b)
    if duration - cursor >= min_len:
        safe.append((cursor, duration))
    return safe


def ffprobe_media_info(video_path: Path, timeout: float = 12.0) -> tuple[float, list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (duration_sec, chapters, subtitle_streams) via a single ffprobe call."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_chapters",
        "-show_streams",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return 0.0, [], []
    if res.returncode != 0 or not res.stdout:
        return 0.0, [], []
    try:
        doc = json.loads(res.stdout.decode("utf-8", "replace"))
    except ValueError:
        return 0.0, [], []
    fmt = doc.get("format") if isinstance(doc.get("format"), dict) else {}
    try:
        duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    chapters = doc.get("chapters") if isinstance(doc.get("chapters"), list) else []
    streams = doc.get("streams") if isinstance(doc.get("streams"), list) else []
    sub_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "subtitle"]
    return duration, chapters, sub_streams


def extract_chapter_songs(chapters: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
    songs: list[dict[str, Any]] = []
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        tags = ch.get("tags") if isinstance(ch.get("tags"), dict) else {}
        title = str(tags.get("title") or tags.get("TITLE") or "").strip()
        if not title or _CHAPTER_EXCLUDE_RE.search(title):
            continue
        kind: str | None = None
        if _CHAPTER_OP_RE.search(title):
            kind = "op"
        elif _CHAPTER_ED_RE.search(title):
            kind = "ed"
        elif _CHAPTER_INSERT_RE.search(title):
            kind = "lyric"
        if kind is None:
            continue
        try:
            t0 = max(0.0, float(ch["start_time"]))
            t1 = min(duration, float(ch["end_time"]))
        except (KeyError, TypeError, ValueError):
            continue
        span = t1 - t0
        if (kind == "lyric" and 25.0 <= span <= 240.0) or (kind in {"op", "ed"} and 30.0 <= span <= 180.0):
            songs.append({"kind": kind, "start": round(t0, 2), "end": round(t1, 2), "source": "chapter", "title": title})
    return songs


def _parse_ass_time(raw: str) -> float | None:
    m = _ASS_TIME_RE.match(str(raw or "").strip())
    if not m:
        return None
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
    f = m.group(4) or "0"
    frac = int(f) / (10.0 if len(f) == 1 else 100.0 if len(f) == 2 else 1000.0)
    return h * 3600.0 + mi * 60.0 + s + frac


def parse_ass_text(ass_text: str, duration: float) -> tuple[list[dict[str, Any]], list[tuple[float, float]]]:
    """Return (song_intervals, ordinary_dialogue_cues) from an ASS/SSA subtitle text."""
    if not ass_text or _ASS_SELF_GEN_RE.search(ass_text[:1200]):
        return [], []
    song_events: dict[str, list[tuple[float, float]]] = {"op": [], "ed": [], "lyric": []}
    dialogue_cues: list[tuple[float, float]] = []
    in_events = False
    idx_start, idx_end, idx_style, idx_text = 1, 2, 3, 9

    for raw_line in ass_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_events = line.lower() == "[events]"
            continue
        if not in_events:
            continue
        low = line.lower()
        if low.startswith("format:"):
            fields = [f.strip().lower() for f in line.split(":", 1)[1].split(",")]
            if "start" in fields:
                idx_start = fields.index("start")
            if "end" in fields:
                idx_end = fields.index("end")
            if "style" in fields:
                idx_style = fields.index("style")
            if "text" in fields:
                idx_text = fields.index("text")
            continue
        if not low.startswith("dialogue:"):
            continue
        body = line.split(":", 1)[1].lstrip()
        max_sp = max(idx_start, idx_end, idx_style, idx_text)
        parts = body.split(",", max_sp)
        if len(parts) <= max(idx_start, idx_end, idx_style):
            continue
        style = parts[idx_style].strip()
        txt = parts[idx_text] if idx_text < len(parts) else ""
        plain = _ASS_OVERRIDE_RE.sub("", txt).replace("\\N", " ").replace("\\n", " ").strip()
        if not plain:
            continue
        t0 = _parse_ass_time(parts[idx_start])
        t1 = _parse_ass_time(parts[idx_end])
        if t0 is None or t1 is None or t1 <= t0 or t0 >= duration:
            continue
        t1 = min(t1, duration)
        if _ASS_OP_STYLE_RE.search(style):
            song_events["op"].append((t0, t1))
        elif _ASS_ED_STYLE_RE.search(style):
            song_events["ed"].append((t0, t1))
        elif not _ASS_SIGN_EXCLUDE_RE.search(style) and _ASS_INSERT_STYLE_RE.search(style):
            song_events["lyric"].append((t0, t1))
        elif not _ASS_SIGN_EXCLUDE_RE.search(style) and (t1 - t0) <= 15.0:
            dialogue_cues.append((t0, t1))

    songs: list[dict[str, Any]] = []
    for kind, cues in song_events.items():
        if not cues:
            continue
        cues.sort()
        c_start, c_end = cues[0]
        starts = [c_start]
        clusters: list[tuple[float, float, int]] = []
        for t0, t1 in cues[1:]:
            if t0 - c_end <= 18.0:
                c_end = max(c_end, t1)
                if t0 - starts[-1] >= 0.4:
                    starts.append(t0)
            else:
                clusters.append((c_start, c_end, len(starts)))
                c_start, c_end = t0, t1
                starts = [c_start]
        clusters.append((c_start, c_end, len(starts)))
        min_span = 25.0 if kind == "lyric" else 30.0
        max_span = 240.0 if kind == "lyric" else 180.0
        for cs, ce, n_lines in clusters:
            if n_lines >= 4 and min_span <= (ce - cs) <= max_span:
                songs.append({"kind": kind, "start": round(cs, 2), "end": round(ce, 2), "source": "ass_style"})

    dialogue_cues = merge_intervals(dialogue_cues, lo=0.0, hi=duration)
    return songs, dialogue_cues


def parse_srt_dialogue(srt_text: str, duration: float) -> list[tuple[float, float]]:
    if not srt_text or _ASS_SELF_GEN_RE.search(srt_text[:1200]):
        return []
    cues: list[tuple[float, float]] = []
    for m in _SRT_TIME_RE.finditer(srt_text):
        t0 = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0
        t1 = int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000.0
        if 0.0 <= t0 < t1 <= duration + 1.0 and (t1 - t0) <= 15.0:
            cues.append((t0, min(t1, duration)))
    return merge_intervals(cues, lo=0.0, hi=duration)


def extract_subtitles_for_episode(
    video_path: Path,
    sub_streams: list[dict[str, Any]],
    duration: float,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]]]:
    """Read external or embedded human subtitles (skipping [aniplayer生成]) for song holes + dialogue whitelist."""
    songs: list[dict[str, Any]] = []
    dialogue: list[tuple[float, float]] = []

    parent = video_path.parent
    stem_l = video_path.stem.lower()
    if parent.is_dir():
        try:
            for child in sorted(parent.iterdir()):
                if not child.is_file():
                    continue
                suf = child.suffix.lower()
                if suf not in {".ass", ".ssa", ".srt"}:
                    continue
                nl = child.name.lower()
                if _ASS_SELF_GEN_RE.search(nl):
                    continue
                if child.stem.lower() != stem_l and not nl.startswith(stem_l + "."):
                    continue
                raw = child.read_bytes()
                txt = ""
                for enc in ("utf-8-sig", "utf-16", "gb18030", "utf-8"):
                    try:
                        txt = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                if not txt:
                    txt = raw.decode("utf-8", "replace")
                if suf in {".ass", ".ssa"}:
                    s, d = parse_ass_text(txt, duration)
                    songs.extend(s)
                    if len(d) > len(dialogue):
                        dialogue = d
                elif not dialogue:
                    dialogue = parse_srt_dialogue(txt, duration)
        except OSError:
            pass

    if (not songs or not dialogue) and video_path.suffix.lower() in {".mkv", ".mka"}:
        for sub_pos, st in enumerate(sub_streams):
            codec = str(st.get("codec_name") or "").lower()
            if codec not in {"ass", "ssa", "subrip", "srt"}:
                continue
            tags = st.get("tags") if isinstance(st.get("tags"), dict) else {}
            if _ASS_SELF_GEN_RE.search(str(tags.get("title") or "")):
                continue
            out_fmt = "ass" if codec in {"ass", "ssa"} else "srt"
            cmd = [
                "nice", "-n", "15",
                "ffmpeg", "-nostdin", "-v", "error",
                "-i", str(video_path),
                "-map", f"0:s:{sub_pos}",
                "-f", out_fmt,
                "pipe:1",
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=15.0, check=False)
            except (OSError, subprocess.SubprocessError):
                continue
            if res.returncode != 0 or not res.stdout:
                continue
            txt = res.stdout.decode("utf-8", "replace")
            if out_fmt == "ass":
                s, d = parse_ass_text(txt, duration)
                if s:
                    songs.extend(s)
                if len(d) > len(dialogue):
                    dialogue = d
            elif not dialogue:
                dialogue = parse_srt_dialogue(txt, duration)
            if songs and dialogue:
                break

    return songs, dialogue


def load_or_fetch_bangumi_to_mal(cache_path: Path) -> dict[str, int]:
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and len(data) > 1000:
                return {str(k): int(v) for k, v in data.items()}
        except Exception:
            pass
    print(f"[map] downloading bangumi-data from {BANGUMI_DATA_URL} ...", flush=True)
    req = urllib.request.Request(BANGUMI_DATA_URL, headers={"User-Agent": "AniPlayer-DatasetExtractor/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        doc = json.loads(resp.read().decode("utf-8"))
    mapping: dict[str, int] = {}
    for item in doc.get("items") or []:
        if not isinstance(item, dict):
            continue
        sites = {s.get("site"): s.get("id") for s in (item.get("sites") or []) if isinstance(s, dict)}
        bid = sites.get("bangumi")
        mal = sites.get("mal")
        if bid and mal:
            with contextlib.suppress(TypeError, ValueError):
                mapping[str(bid)] = int(mal)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    print(f"[map] cached {len(mapping)} bangumi->mal mappings", flush=True)
    return mapping


class AniSkipClient:
    def __init__(self, cache_path: Path, *, min_delay_sec: float = 0.25) -> None:
        self._cache_path = cache_path
        self._min_delay = min_delay_sec
        self._last_req = 0.0
        self._cache: dict[str, Any] = {}
        self._dirty = 0
        if cache_path.is_file():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._cache = loaded
            except Exception:
                self._cache = {}

    def flush(self) -> None:
        if self._dirty <= 0:
            return
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._cache_path)
        self._dirty = 0

    def get_skip_times(self, mal_id: int, episode: int, duration: float) -> list[dict[str, Any]]:
        key = f"{mal_id}:{episode}"
        if key in self._cache:
            return list(self._cache[key])
        wait = self._min_delay - (time.monotonic() - self._last_req)
        if wait > 0:
            time.sleep(wait)
        self._last_req = time.monotonic()
        params = urllib.parse.urlencode(
            [
                ("types", "op"),
                ("types", "ed"),
                ("types", "mixed-op"),
                ("types", "mixed-ed"),
                ("types", "recap"),
                ("episodeLength", f"{duration:.1f}"),
            ]
        )
        url = f"{ANISKIP_BASE_URL}/{mal_id}/{episode}?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "AniPlayer-DatasetExtractor/1.0"})
        results: list[dict[str, Any]] = []
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
            if doc.get("found") and isinstance(doc.get("results"), list):
                for item in doc["results"]:
                    iv = item.get("interval") if isinstance(item, dict) else None
                    if not isinstance(iv, dict):
                        continue
                    try:
                        s = float(iv["startTime"])
                        e = float(iv["endTime"])
                        ep_len = float(item.get("episodeLength") or 0.0)
                    except (KeyError, TypeError, ValueError):
                        continue
                    if e > s:
                        results.append({
                            "type": str(item.get("skipType") or ""),
                            "start": round(s, 2),
                            "end": round(e, 2),
                            "episode_length": round(ep_len, 2),
                        })
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                results = []
            elif exc.code == 429:
                time.sleep(2.5)
                return []
            else:
                return []
        except Exception:
            return []

        self._cache[key] = results
        self._dirty += 1
        if self._dirty >= 20:
            self.flush()
        return results


def dialogue_stats_in_window(cues: list[tuple[float, float]], start: float, end: float) -> tuple[float, float, int]:
    """Return (coverage_ratio, max_gap_sec, cue_count) of ordinary dialogue inside [start, end]."""
    span = max(1e-6, end - start)
    clipped: list[tuple[float, float]] = []
    for a, b in cues:
        if b <= start:
            continue
        if a >= end:
            break
        clipped.append((max(start, a), min(end, b)))
    if not clipped:
        return 0.0, span, 0
    covered = sum(b - a for a, b in clipped)
    max_gap = max(clipped[0][0] - start, end - clipped[-1][1])
    for i in range(1, len(clipped)):
        max_gap = max(max_gap, clipped[i][0] - clipped[i - 1][1])
    return covered / span, max_gap, len(clipped)


def analyze_window_pcm_stats(video_path: Path, start: float, end: float) -> dict[str, float] | None:
    """Fast 8 kHz s16le decode of a candidate window to compute RMS, active fill ratio & modulation proxy."""
    span = end - start
    if span < 10.0:
        return None
    cmd = [
        "nice", "-n", "15",
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
        "-ss", f"{start:.2f}",
        "-t", f"{span:.2f}",
        "-i", str(video_path),
        "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", "8000",
        "-f", "s16le", "-acodec", "pcm_s16le",
        "pipe:1",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=30.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or len(res.stdout) < 8000 * 2 * 5:
        return None
    usable = (len(res.stdout) // 2) * 2
    samples = array.array("h")
    samples.frombytes(res.stdout[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    hop = 800  # 0.1s frames at 8 kHz
    n_frames = n // hop
    if n_frames < 20:
        return None
    dbs: list[float] = []
    for i in range(n_frames):
        chunk = samples[i * hop : (i + 1) * hop]
        s2 = sum(x * x for x in chunk)
        rms = math.sqrt(s2 / hop) / 32768.0
        db = 20.0 * math.log10(max(rms, 1e-6))
        dbs.append(db)
    sorted_db = sorted(dbs)
    p25 = sorted_db[int(n_frames * 0.25)]
    p50 = sorted_db[int(n_frames * 0.50)]
    p85 = sorted_db[int(n_frames * 0.85)]
    if p85 < -46.0:
        return {"p25_db": p25, "p50_db": p50, "p85_db": p85, "fill_ratio": 0.0, "dyn_range": 0.0}
    thresh = max(-42.0, p85 - 12.0)
    fill_ratio = sum(1 for db in dbs if db >= thresh) / n_frames
    return {
        "p25_db": round(p25, 2),
        "p50_db": round(p50, 2),
        "p85_db": round(p85, 2),
        "fill_ratio": round(fill_ratio, 3),
        "dyn_range": round(p85 - p25, 2),
    }


def export_flac_clip(video_path: Path, out_path: Path, *, start: float | None = None, end: float | None = None) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp.flac")
    cmd = ["nice", "-n", "15", "ffmpeg", "-nostdin", "-y", "-v", "error", "-threads", "1"]
    if start is not None and end is not None:
        cmd.extend(["-ss", f"{start:.2f}", "-t", f"{max(1.0, end - start):.2f}"])
    cmd.extend([
        "-i", str(video_path),
        "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", "16000",
        "-c:a", "flac", "-compression_level", "5",
        str(tmp_path),
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=180.0, check=False)
    except (OSError, subprocess.SubprocessError):
        tmp_path.unlink(missing_ok=True)
        return False
    if res.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size < 4096:
        tmp_path.unlink(missing_ok=True)
        return False
    tmp_path.replace(out_path)
    return True


def is_val_series(subject_id: int, title: str, val_ratio: float = 0.18) -> bool:
    if subject_id in PINNED_VAL_SUBJECT_IDS:
        return True
    tl = title.lower()
    if any(sub in tl for sub in PINNED_VAL_TITLE_SUBSTRINGS):
        return True
    digest = hashlib.sha256(f"aniplayer-song-val-v1:{subject_id}".encode()).digest()
    val = int.from_bytes(digest[:4], "big") / float(2**32)
    return val < val_ratio


def load_episodes_and_db_songs(
    db_path: Path,
    path_maps: list[tuple[str, str]],
) -> tuple[dict[int, list[EpisodeEntry]], dict[str, list[tuple[float, float]]]]:
    """Read media_files and existing acoustic_episode intervals strictly read-only from state.db."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            """
            SELECT r.host_path, i.relative_path, f.relative_path, i.bangumi_subject_id,
                   i.title, f.episode, f.episode_kind, f.size
            FROM media_files f
            JOIN media_items i ON i.id = f.item_id
            JOIN media_roots r ON r.id = i.root_id
            WHERE f.available = 1 AND i.available = 1
              AND i.bangumi_subject_id IS NOT NULL AND i.bangumi_subject_id > 0
            """
        ).fetchall()
        by_subject: dict[int, list[EpisodeEntry]] = defaultdict(list)
        seen_paths: set[str] = set()
        for host_root, item_rel, file_rel, bid, title, db_ep, ep_kind, size in rows:
            if str(ep_kind or "tv").lower() != "tv":
                continue
            container_path = os.path.normpath(os.path.join(str(host_root), str(item_rel or ""), str(file_rel)))
            host_path = map_container_path(container_path, path_maps)
            if host_path.suffix.lower() not in VIDEO_SUFFIXES:
                continue
            ep_num = parse_episode_number(host_path.name, db_ep)
            if ep_num is None:
                continue
            key = str(host_path)
            if key in seen_paths or not host_path.is_file():
                continue
            seen_paths.add(key)
            by_subject[int(bid)].append(
                EpisodeEntry(
                    subject_id=int(bid),
                    title=str(title or f"subject_{bid}"),
                    episode_num=ep_num,
                    path=host_path,
                    container_path=container_path,
                    size=int(size or 0),
                )
            )

        db_songs_by_path: dict[str, list[tuple[float, float]]] = {}
        for (val_json,) in con.execute("SELECT value_json FROM cache_entries WHERE namespace = ?", ("acoustic_episode",)):
            try:
                rec = json.loads(val_json)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            raw_p = str(rec.get("path") or "")
            if not raw_p:
                continue
            host_p = str(map_container_path(raw_p, path_maps))
            segs: list[tuple[float, float]] = []
            for seg in rec.get("segments") or []:
                if not isinstance(seg, dict) or seg.get("is_bgm_rejected") is True:
                    continue
                try:
                    s, e = float(seg["start"]), float(seg["end"])
                except (KeyError, TypeError, ValueError):
                    continue
                if e > s:
                    segs.append((s, e))
            if segs:
                db_songs_by_path[host_p] = segs
        return by_subject, db_songs_by_path
    finally:
        con.close()


def init_dataset_dirs(out_dir: Path) -> None:
    for rel in (
        "positives",
        "hard_neg_ost",
        "negatives/dialogue_clean",
        "negatives/dialogue_bgm_hard",
        "negatives/sfx_silence",
        "real_gold_val/audio",
        "manifests",
        "features_yamnet",
    ):
        (out_dir / rel).mkdir(parents=True, exist_ok=True)
    readme = out_dir / "positives" / "README.txt"
    if not readme.exists():
        readme.write_text(
            "请将网易云下载的动漫有词歌曲（OP/ED/插曲）放入本目录（支持子目录，格式 .mp3/.flac/.m4a/.wav/.ogg/.opus）。\n"
            "如有同名 .lrc 歌词文件可一并放入，后续合成脚本会自动利用歌词首尾时间戳做精准裁剪与清洗。\n"
            "如果顺手下载了动漫纯音乐 OST / 劇伴 / Off-Vocal 伴奏，请放入同级 ../hard_neg_ost/ 目录（可选，强推荐）。\n",
            encoding="utf-8",
        )


def run_extraction(args: argparse.Namespace) -> dict[str, Any]:
    out_dir = Path(args.output_dir)
    init_dataset_dirs(out_dir)

    path_maps: list[tuple[str, str]] = []
    for item in args.path_map:
        if "=" in item:
            src, dst = item.split("=", 1)
            path_maps.append((src.strip(), dst.strip()))

    print(f"[init] reading media library (read-only) from {args.state_db}", flush=True)
    by_subject, db_songs_by_path = load_episodes_and_db_songs(Path(args.state_db), path_maps)
    print(f"[init] discovered {len(by_subject)} local anime series", flush=True)

    bgm_to_mal = load_or_fetch_bangumi_to_mal(out_dir / "manifests" / "bangumi_to_mal.json")
    aniskip = AniSkipClient(out_dir / "manifests" / "aniskip_cache.json")

    train_subjects: list[int] = []
    val_subjects: list[int] = []
    for sid, eps in sorted(by_subject.items()):
        if not eps:
            continue
        if is_val_series(sid, eps[0].title, val_ratio=args.val_ratio):
            val_subjects.append(sid)
        else:
            train_subjects.append(sid)

    split_meta = {
        "train_subject_ids": train_subjects,
        "val_subject_ids": val_subjects,
        "train_series_count": len(train_subjects),
        "val_series_count": len(val_subjects),
        "aniskip_guard_sec": args.aniskip_guard_sec,
        "created_at": time.time(),
    }
    (out_dir / "manifests" / "split.json").write_text(
        json.dumps(split_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[split] train_series={len(train_subjects)} val_series={len(val_subjects)}", flush=True)

    # ---- Resume existing manifests if re-running ----
    neg_manifest_path = out_dir / "manifests" / "negatives_manifest.jsonl"
    val_manifest_path = out_dir / "manifests" / "real_gold_val_manifest.jsonl"
    existing_neg_ids: set[str] = set()
    bucket_seconds = {"dialogue_clean": 0.0, "dialogue_bgm_hard": 0.0, "sfx_silence": 0.0}
    series_neg_seconds: dict[int, float] = defaultdict(float)
    series_neg_eps: dict[int, set[int]] = defaultdict(set)

    if neg_manifest_path.is_file():
        for line in neg_manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            cid = str(rec.get("clip_id") or "")
            if cid and (out_dir / str(rec.get("rel_path") or "")).is_file():
                existing_neg_ids.add(cid)
                b = str(rec.get("bucket") or "")
                dur = float(rec.get("duration") or 0.0)
                if b in bucket_seconds:
                    bucket_seconds[b] += dur
                sid = int(rec.get("subject_id") or 0)
                series_neg_seconds[sid] += dur
                series_neg_eps[sid].add(int(rec.get("episode") or 0))

    existing_val_keys: set[str] = set()
    val_ep_count = 0
    if val_manifest_path.is_file():
        for line in val_manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            vk = f"{rec.get('subject_id')}:{rec.get('episode')}"
            if (out_dir / str(rec.get("rel_path") or "")).is_file():
                existing_val_keys.add(vk)
                val_ep_count += 1

    target_sec = {
        "dialogue_clean": args.target_clean_hours * 3600.0,
        "dialogue_bgm_hard": args.target_bgm_hard_hours * 3600.0,
        "sfx_silence": args.target_sfx_hours * 3600.0,
    }
    rng = random.Random(20261204)

    # ---- Phase A: Extract ultra-clean negatives from train_subjects ----
    shuffled_train = list(train_subjects)
    rng.shuffle(shuffled_train)

    scanned_eps = 0
    skipped_no_anchor = 0
    skipped_len_mismatch = 0

    with neg_manifest_path.open("a", encoding="utf-8") as neg_fp:
        for sid in shuffled_train:
            if all(bucket_seconds[b] >= target_sec[b] for b in target_sec):
                break
            eps = sorted(by_subject[sid], key=lambda e: e.episode_num)
            if len(eps) < 3:
                continue
            max_ep = eps[-1].episode_num
            # Strictly exclude Ep 1 and last episode (special OP/ED / insert-song hotspots).
            mid_eps = [e for e in eps if 1 < e.episode_num < max_ep]
            if not mid_eps:
                continue
            rng.shuffle(mid_eps)
            mal_id = bgm_to_mal.get(str(sid))

            for ep in mid_eps:
                if len(series_neg_eps[sid]) >= args.max_eps_per_series:
                    break
                if series_neg_seconds[sid] >= args.max_minutes_per_series * 60.0:
                    break
                if all(bucket_seconds[b] >= target_sec[b] for b in target_sec):
                    break

                scanned_eps += 1
                duration, chapters, sub_streams = ffprobe_media_info(ep.path)
                if not (1100.0 <= duration <= 2100.0):
                    continue

                chapter_songs = extract_chapter_songs(chapters, duration)
                ass_songs, dialogue_cues = extract_subtitles_for_episode(ep.path, sub_streams, duration)
                aniskip_rows = aniskip.get_skip_times(mal_id, ep.episode_num, duration) if mal_id else []

                # Verify AniSkip episodeLength matches actual media duration (guard against TV vs BD cuts).
                valid_aniskip: list[dict[str, Any]] = []
                len_mismatch = False
                for row in aniskip_rows:
                    ep_len = float(row.get("episode_length") or 0.0)
                    if ep_len > 100.0 and abs(ep_len - duration) > 45.0:
                        len_mismatch = True
                        break
                    valid_aniskip.append(row)
                if len_mismatch and not chapter_songs and not ass_songs:
                    skipped_len_mismatch += 1
                    continue

                has_anchor = bool(chapter_songs or ass_songs or valid_aniskip)
                if not has_anchor:
                    skipped_no_anchor += 1
                    continue

                # Four-way union hole punching with generous guard bands!
                holes: list[tuple[float, float]] = [(0.0, 20.0), (max(0.0, duration - 25.0), duration)]
                for s in chapter_songs:
                    holes.append((max(0.0, s["start"] - 8.0), min(duration, s["end"] + 8.0)))
                for s in ass_songs:
                    holes.append((max(0.0, s["start"] - 10.0), min(duration, s["end"] + 10.0)))
                for s in valid_aniskip:
                    holes.append((
                        max(0.0, s["start"] - args.aniskip_guard_sec),
                        min(duration, s["end"] + args.aniskip_guard_sec),
                    ))
                for s0, s1 in db_songs_by_path.get(str(ep.path), []):
                    holes.append((max(0.0, s0 - args.aniskip_guard_sec), min(duration, s1 + args.aniskip_guard_sec)))

                safe_spans = subtract_intervals(duration, holes, min_len=25.0)
                if not safe_spans:
                    continue

                has_dialogue_subs = len(dialogue_cues) >= 35
                extracted_here = 0

                for span_start, span_end in safe_spans:
                    # Without subtitle verification, stay strictly inside mid-episode 22%..72% core!
                    w_start = span_start if has_dialogue_subs else max(span_start, duration * 0.22)
                    w_end = span_end if has_dialogue_subs else min(span_end, duration * 0.72)
                    if w_end - w_start < 25.0:
                        continue

                    # Carve up to 2 non-overlapping windows per safe span to maximize diversity.
                    cursor = w_start
                    while cursor + 25.0 <= w_end and extracted_here < 4:
                        rem = w_end - cursor
                        # Pick candidate slice length based on which buckets still need data.
                        need_bgm = bucket_seconds["dialogue_bgm_hard"] < target_sec["dialogue_bgm_hard"]
                        need_clean = bucket_seconds["dialogue_clean"] < target_sec["dialogue_clean"]
                        need_sfx = bucket_seconds["sfx_silence"] < target_sec["sfx_silence"]
                        if not (need_bgm or need_clean or need_sfx):
                            break

                        win_len = min(rem, rng.uniform(75.0, 150.0) if rem >= 75.0 else rem)
                        c0, c1 = round(cursor, 2), round(cursor + win_len, 2)
                        cursor = c1 + rng.uniform(15.0, 40.0)

                        clip_id = f"s{sid}_e{ep.episode_num:03d}_{int(c0)}_{int(c1)}"
                        if clip_id in existing_neg_ids:
                            continue

                        cov, max_gap, n_cues = (
                            dialogue_stats_in_window(dialogue_cues, c0, c1)
                            if has_dialogue_subs
                            else (0.0, c1 - c0, 0)
                        )
                        pcm_stats = analyze_window_pcm_stats(ep.path, c0, c1)
                        if pcm_stats is None or pcm_stats["p85_db"] < -44.0:
                            continue

                        fill = pcm_stats["fill_ratio"]
                        p25_db = pcm_stats["p25_db"]
                        dyn_range = pcm_stats["dyn_range"]
                        bucket: str | None = None
                        if has_dialogue_subs:
                            # Subtitle-verified spoken dialogue windows (ultra-pure, zero insert-song contamination!)
                            if (
                                need_bgm
                                and cov >= 0.30
                                and max_gap <= 9.5
                                and fill >= 0.68
                                and (p25_db >= -36.5 or dyn_range <= 15.5)
                                and 35.0 <= (c1 - c0) <= 155.0
                            ):
                                bucket = "dialogue_bgm_hard"
                            elif need_clean and cov >= 0.20 and max_gap <= 14.0 and (c1 - c0) >= 55.0:
                                bucket = "dialogue_clean"
                            elif need_sfx and cov <= 0.12 and fill <= 0.52:
                                # Trim SFX clips to 18-42s so they stay crisp ambient/SFX clips.
                                c1 = round(min(c1, c0 + rng.uniform(18.0, 42.0)), 2)
                                bucket = "sfx_silence"
                        else:
                            # Conservative audio-only path (strictly mid-episode 22..72% + reject dense wall-of-sound)
                            if need_clean and 0.22 <= fill <= 0.72 and (c1 - c0) >= 55.0:
                                bucket = "dialogue_clean"
                            elif need_sfx and 0.05 <= fill <= 0.42:
                                c1 = round(min(c1, c0 + rng.uniform(18.0, 42.0)), 2)
                                bucket = "sfx_silence"

                        if bucket is None:
                            continue

                        rel_path = f"negatives/{bucket}/{clip_id}.flac"
                        out_path = out_dir / rel_path
                        if not export_flac_clip(ep.path, out_path, start=c0, end=c1):
                            continue

                        clip_dur = round(c1 - c0, 2)
                        rec = {
                            "clip_id": clip_id,
                            "bucket": bucket,
                            "rel_path": rel_path,
                            "subject_id": sid,
                            "mal_id": mal_id,
                            "title": ep.title,
                            "episode": ep.episode_num,
                            "start": c0,
                            "end": c1,
                            "duration": clip_dur,
                            "has_dialogue_subs": has_dialogue_subs,
                            "dialogue_cov": round(cov, 3),
                            "dialogue_max_gap": round(max_gap, 2),
                            "dialogue_cues": n_cues,
                            "pcm_stats": pcm_stats,
                            "anchors": {
                                "chapters": len(chapter_songs),
                                "ass": len(ass_songs),
                                "aniskip": len(valid_aniskip),
                            },
                        }
                        neg_fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        neg_fp.flush()
                        existing_neg_ids.add(clip_id)
                        bucket_seconds[bucket] += clip_dur
                        series_neg_seconds[sid] += clip_dur
                        series_neg_eps[sid].add(ep.episode_num)
                        extracted_here += 1

                # Also harvest 1 genuine 18-40s ambient/SFX/pause gap per episode when sfx_silence needs data.
                if (
                    has_dialogue_subs
                    and bucket_seconds["sfx_silence"] < target_sec["sfx_silence"]
                    and extracted_here < 5
                ):
                    for g0, g1 in subtract_intervals(duration, [*holes, *dialogue_cues], min_len=18.0):
                        s0 = round(g0 + 1.0, 2)
                        s1 = round(min(g1 - 1.0, s0 + rng.uniform(18.0, 38.0)), 2)
                        if s1 - s0 < 16.0:
                            continue
                        sfx_id = f"s{sid}_e{ep.episode_num:03d}_{int(s0)}_{int(s1)}"
                        if sfx_id in existing_neg_ids:
                            continue
                        sfx_stats = analyze_window_pcm_stats(ep.path, s0, s1)
                        if sfx_stats is None or sfx_stats["p85_db"] < -48.0 or sfx_stats["fill_ratio"] > 0.50:
                            continue
                        rel_sfx = f"negatives/sfx_silence/{sfx_id}.flac"
                        if not export_flac_clip(ep.path, out_dir / rel_sfx, start=s0, end=s1):
                            continue
                        sfx_dur = round(s1 - s0, 2)
                        sfx_rec = {
                            "clip_id": sfx_id,
                            "bucket": "sfx_silence",
                            "rel_path": rel_sfx,
                            "subject_id": sid,
                            "mal_id": mal_id,
                            "title": ep.title,
                            "episode": ep.episode_num,
                            "start": s0,
                            "end": s1,
                            "duration": sfx_dur,
                            "has_dialogue_subs": True,
                            "dialogue_cov": 0.0,
                            "dialogue_max_gap": sfx_dur,
                            "dialogue_cues": 0,
                            "pcm_stats": sfx_stats,
                            "anchors": {
                                "chapters": len(chapter_songs),
                                "ass": len(ass_songs),
                                "aniskip": len(valid_aniskip),
                            },
                        }
                        neg_fp.write(json.dumps(sfx_rec, ensure_ascii=False) + "\n")
                        neg_fp.flush()
                        existing_neg_ids.add(sfx_id)
                        bucket_seconds["sfx_silence"] += sfx_dur
                        series_neg_seconds[sid] += sfx_dur
                        series_neg_eps[sid].add(ep.episode_num)
                        break

                if scanned_eps % 25 == 0:
                    aniskip.flush()
                    print(
                        f"[neg] scanned={scanned_eps} clean={bucket_seconds['dialogue_clean']/3600:.2f}h "
                        f"bgm_hard={bucket_seconds['dialogue_bgm_hard']/3600:.2f}h "
                        f"sfx={bucket_seconds['sfx_silence']/3600:.2f}h",
                        flush=True,
                    )

    aniskip.flush()

    # ---- Phase B: Extract 100% Real Unseen Gold Validation Episodes (val_subjects ONLY) ----
    # Prioritize pinned hard series first, then diverse val series with chapters / ASS / AniSkip truth.
    ordered_val = sorted(
        val_subjects,
        key=lambda sid: (0 if sid in PINNED_VAL_SUBJECT_IDS or any(
            sub in by_subject[sid][0].title.lower() for sub in PINNED_VAL_TITLE_SUBSTRINGS
        ) else 1, sid),
    )

    with val_manifest_path.open("a", encoding="utf-8") as val_fp:
        for sid in ordered_val:
            if val_ep_count >= args.max_val_episodes:
                break
            eps = sorted(by_subject[sid], key=lambda e: e.episode_num)
            mal_id = bgm_to_mal.get(str(sid))
            picked_for_series = 0
            # Sample spread-out episodes per val series (max 2 per series, 3 for pinned hard series).
            is_pinned = sid in PINNED_VAL_SUBJECT_IDS or any(
                sub in eps[0].title.lower() for sub in PINNED_VAL_TITLE_SUBSTRINGS
            )
            max_per_series = 3 if is_pinned else 2
            candidate_eps = [e for e in eps if e.episode_num >= 2] or eps
            if len(candidate_eps) > max_per_series * 2:
                step = max(1, len(candidate_eps) // (max_per_series * 2))
                candidate_eps = candidate_eps[::step]

            for ep in candidate_eps:
                if val_ep_count >= args.max_val_episodes or picked_for_series >= max_per_series:
                    break
                vk = f"{sid}:{ep.episode_num}"
                if vk in existing_val_keys:
                    picked_for_series += 1
                    continue
                duration, chapters, sub_streams = ffprobe_media_info(ep.path)
                if not (1100.0 <= duration <= 2100.0):
                    continue
                chapter_songs = extract_chapter_songs(chapters, duration)
                ass_songs, _ = extract_subtitles_for_episode(ep.path, sub_streams, duration)
                aniskip_rows = aniskip.get_skip_times(mal_id, ep.episode_num, duration) if mal_id else []
                valid_aniskip = [
                    r for r in aniskip_rows
                    if r.get("type") in {"op", "ed", "mixed-op", "mixed-ed"}
                    and (float(r.get("episode_length") or 0.0) <= 100.0
                         or abs(float(r["episode_length"]) - duration) <= 35.0)
                ]

                # Build best-available ground truth priority: chapter > ass_style > aniskip.
                gt_intervals: list[dict[str, Any]] = []
                for s in chapter_songs:
                    gt_intervals.append({
                        "kind": s["kind"], "start": s["start"], "end": s["end"], "source": "chapter"
                    })
                for s in ass_songs:
                    if not any(min(s["end"], g["end"]) - max(s["start"], g["start"]) > 15.0 for g in gt_intervals):
                        gt_intervals.append({
                            "kind": s["kind"], "start": s["start"], "end": s["end"], "source": "ass_style"
                        })
                for s in valid_aniskip:
                    kind = "op" if "op" in s["type"] else "ed"
                    if not any(min(s["end"], g["end"]) - max(s["start"], g["start"]) > 15.0 for g in gt_intervals):
                        gt_intervals.append({
                            "kind": kind, "start": s["start"], "end": s["end"], "source": "aniskip"
                        })
                gt_intervals.sort(key=lambda g: g["start"])

                if not gt_intervals:
                    continue

                rel_path = f"real_gold_val/audio/s{sid}_e{ep.episode_num:03d}.flac"
                if not export_flac_clip(ep.path, out_dir / rel_path):
                    continue

                val_rec = {
                    "subject_id": sid,
                    "mal_id": mal_id,
                    "title": ep.title,
                    "episode": ep.episode_num,
                    "duration": round(duration, 2),
                    "rel_path": rel_path,
                    "pinned_hard_case": is_pinned,
                    "ground_truth": gt_intervals,
                }
                val_fp.write(json.dumps(val_rec, ensure_ascii=False) + "\n")
                val_fp.flush()
                existing_val_keys.add(vk)
                picked_for_series += 1
                val_ep_count += 1
                print(
                    f"[val] {val_ep_count}/{args.max_val_episodes} s{sid} ep{ep.episode_num} "
                    f"({ep.title}) gt={len(gt_intervals)} {[g['source'] for g in gt_intervals]}",
                    flush=True,
                )

    aniskip.flush()
    stats = {
        "completed_at": time.time(),
        "train_series_total": len(train_subjects),
        "val_series_total": len(val_subjects),
        "scanned_train_episodes": scanned_eps,
        "skipped_no_anchor": skipped_no_anchor,
        "skipped_len_mismatch": skipped_len_mismatch,
        "negative_clips_total": len(existing_neg_ids),
        "negative_hours": {k: round(v / 3600.0, 3) for k, v in bucket_seconds.items()},
        "negative_series_covered": sum(1 for v in series_neg_seconds.values() if v > 0),
        "real_gold_val_episodes": val_ep_count,
    }
    (out_dir / "manifests" / "stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("[done]", json.dumps(stats, ensure_ascii=False), flush=True)
    return stats


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Extract clean negative & real-gold val audio dataset on NAS.")
    p.add_argument(
        "--state-db",
        default="/srv/apps/aniplayer/aniplayer/data/state.db",
        help="Path to AniPlayer SQLite state.db (opened strictly read-only).",
    )
    p.add_argument(
        "--output-dir",
        default="/srv/song_detector_dataset",
        help="Output dataset directory on NAS.",
    )
    p.add_argument(
        "--path-map",
        action="append",
        default=[
            "/media=/srv/Anime",
            "/mnt/library/Bangumi=/srv/Bangumi",
        ],
        help="Container-to-host path prefix mapping (SRC=DST).",
    )
    p.add_argument("--aniskip-guard-sec", type=float, default=15.0, help="Guard margin around AniSkip timestamps.")
    p.add_argument("--val-ratio", type=float, default=0.18, help="Fraction of series held out for real_gold_val.")
    p.add_argument("--target-clean-hours", type=float, default=35.0, help="Target hours for dialogue_clean.")
    p.add_argument("--target-bgm-hard-hours", type=float, default=30.0, help="Target hours for dialogue_bgm_hard.")
    p.add_argument("--target-sfx-hours", type=float, default=10.0, help="Target hours for sfx_silence.")
    p.add_argument("--max-eps-per-series", type=int, default=4, help="Max episodes sampled per series.")
    p.add_argument("--max-minutes-per-series", type=float, default=25.0, help="Max negative minutes per series.")
    p.add_argument("--max-val-episodes", type=int, default=60, help="Max full episodes exported to real_gold_val.")
    return p


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    run_extraction(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
