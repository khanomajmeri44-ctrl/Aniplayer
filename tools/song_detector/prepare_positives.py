#!/usr/bin/env python3
"""Clean, deduplicate, classify by .lrc, and transcode 163songs into 16kHz mono FLAC on NAS.

Splits deduplicated tracks strictly by .lrc + curated vocal-exception quarantine:
- positives_16k/    : Verified vocal songs with lyrics (+ parsed LRC lyric timestamps for TV-size cropping)
- hard_neg_ost/     : Verified pure instrumental / OST / solo-instrument tracks (zero vocal exceptions)
- negatives/sfx_silence/ : Pure nature rain sound if present
- manifests/quarantine_manifest.jsonl : Ambiguous / empty-LRC / vocal-chorus OST tracks excluded from both
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

AUDIO_EXTS = frozenset({".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac"})

# Supports both [mm:ss.ff] and colon-formatted [mm:ss:ff] LRC timestamps!
LRC_TS_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
PURE_MUSIC_LRC_RE = re.compile(r"(?:纯音乐|純音楽|请欣赏|instrumental|no\s*lyrics?)", re.IGNORECASE)
META_LINE_RE = re.compile(
    r"^(?:作词|作詞|作曲|编曲|編曲|制作人?|製作人?|演唱|歌手|词|曲|混音|母带|录音|吉他|贝斯|鼓|弦乐|"
    r"和声|出品|发行|by\s*:|ti:|ar:|al:|offset:|lyricist|composer|arranger)",
    re.IGNORECASE,
)
DUP_SUFFIX_RE = re.compile(r"\s*\(\d+\)\s*$")
KARAOKE_NAME_RE = re.compile(
    r"(?:off[\s_-]*vocal|instrumental|(?<![a-z])inst\.?(?![a-z])|karaoke|カラオケ|伴奏)",
    re.IGNORECASE,
)

# Curated exceptions from manual audit of pure-music-flagged tracks that actually contain
# singing/Vocaloid/humming/choir/anime-OP/club vocal chops — must NEVER enter hard_neg_ost!
PURE_MUSIC_VOCAL_EXCEPTIONS = (
    "nyan cat",
    "フンフンフン",
    "jazztronik - samurai",
    "梶浦由記 - m01",
    "梶浦由記 - m12+13",
    "川井憲次 - 七剑战歌",
    "高梨康治 - 動天",
    "brynhildr in the darkness",
    "monjoe - body",
    "shinichi osawa - trashure",
    "shinichi osawa - wandaland",
    "uru - break down",
)

NATURE_AMBIENT_EXCEPTIONS = (
    "rain, totoro forest",
)

# Verified vocal songs in 163songs whose .lrc file happened to be missing on disk.
KNOWN_VOCAL_MISSING_LRC = (
    "脳漿炸裂ガール",
    "つむじ風のサンタクロース",
)


def normalize_track_key(stem: str) -> str:
    cleaned = stem.replace("\xa0", " ")
    cleaned = DUP_SUFFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def parse_lrc_file(lrc_path: Path) -> dict[str, Any]:
    """Parse LRC text into structured vocal/pure-music signals and lyric timestamps."""
    if not lrc_path.is_file():
        return {"exists": False, "is_pure_music": False, "text_lines": 0, "timestamps": []}
    raw = lrc_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return {"exists": True, "is_pure_music": False, "text_lines": 0, "timestamps": []}

    is_pure = bool(PURE_MUSIC_LRC_RE.search(raw))
    timestamps: list[float] = []
    text_lines = 0

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        # NetEase JSON credit header lines like {"t":0,"c":[{"tx":"作曲: "}...]}
        if s.startswith("{") and s.endswith("}"):
            continue
        ts_matches = list(LRC_TS_RE.finditer(s))
        txt = LRC_TS_RE.sub("", s).strip()
        if not txt or PURE_MUSIC_LRC_RE.search(txt):
            continue
        if META_LINE_RE.match(txt) or (":" in txt[:5] or "：" in txt[:5]):
            continue
        text_lines += 1
        for m in ts_matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = int((m.group(3) or "0").ljust(3, "0")[:3]) / 1000.0
            timestamps.append(round(mins * 60.0 + secs + frac, 2))

    timestamps.sort()
    return {
        "exists": True,
        "is_pure_music": is_pure and text_lines < 4,
        "text_lines": text_lines,
        "timestamps": timestamps,
    }


def probe_duration(path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=12, check=False)
        if res.returncode == 0 and res.stdout:
            return float(res.stdout.decode("utf-8", "replace").strip())
    except Exception:
        pass
    return 0.0


def transcode_16k_flac(src: Path, dst: Path) -> tuple[bool, float]:
    if dst.is_file() and dst.stat().st_size > 4096:
        dur = probe_duration(dst)
        if dur > 10.0:
            return True, dur
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.flac")
    cmd = [
        "nice", "-n", "15",
        "ffmpeg", "-nostdin", "-y", "-v", "error", "-threads", "1",
        "-i", str(src),
        "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", "16000",
        "-c:a", "flac", "-compression_level", "5",
        str(tmp),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        tmp.unlink(missing_ok=True)
        return False, 0.0
    if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 4096:
        tmp.unlink(missing_ok=True)
        return False, 0.0
    tmp.replace(dst)
    return True, probe_duration(dst)


def dedupe_tracks(songs_dir: Path) -> tuple[list[Path], int]:
    """Deduplicate copy-numbered or cross-folder duplicate tracks, preferring clean FLACs."""
    groups: dict[str, list[Path]] = defaultdict(list)
    total = 0
    for p in sorted(songs_dir.rglob("*")):
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
            total += 1
            groups[normalize_track_key(p.stem)].append(p)

    def rank(p: Path) -> tuple[int, int, int, int]:
        has_dup_num = 1 if DUP_SUFFIX_RE.search(p.stem) else 0
        has_lrc = 0 if p.with_suffix(".lrc").is_file() else 1
        ext_prio = 0 if p.suffix.lower() == ".flac" else 1
        try:
            neg_sz = -p.stat().st_size
        except OSError:
            neg_sz = 0
        return (has_dup_num, has_lrc, ext_prio, neg_sz)

    chosen: list[Path] = []
    for key in sorted(groups):
        candidates = sorted(groups[key], key=rank)
        chosen.append(candidates[0])
    return chosen, total - len(chosen)


def classify_track(path: Path, lrc_info: dict[str, Any]) -> tuple[str, str]:
    """Return (bucket, reason) in {'positive', 'hard_neg_ost', 'sfx_silence', 'quarantine'}."""
    name_l = path.name.replace("\xa0", " ").lower()
    if any(exc in name_l for exc in NATURE_AMBIENT_EXCEPTIONS):
        return "sfx_silence", "nature_ambient_rain"

    if KARAOKE_NAME_RE.search(name_l):
        return "quarantine", "karaoke_or_inst_filename"

    if lrc_info["is_pure_music"]:
        if any(exc in name_l for exc in PURE_MUSIC_VOCAL_EXCEPTIONS):
            return "quarantine", "pure_lrc_but_known_vocal_or_choir_or_op"
        return "hard_neg_ost", "lrc_pure_music"

    if lrc_info["text_lines"] >= 4 and len(lrc_info["timestamps"]) >= 4:
        return "positive", "lrc_timestamped_lyrics"

    if lrc_info["text_lines"] >= 10:
        return "positive", "lrc_untimed_lyrics"

    if not lrc_info["exists"] and any(tok in name_l for tok in KNOWN_VOCAL_MISSING_LRC):
        return "positive", "known_vocal_missing_lrc"

    return "quarantine", f"insufficient_lrc(exists={lrc_info['exists']},lines={lrc_info['text_lines']})"


def run(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.dataset_dir)
    songs_dir = root / args.source_subdir
    pos_out = root / "positives_16k"
    ost_out = root / "hard_neg_ost"
    sfx_out = root / "negatives" / "sfx_silence"
    manifests = root / "manifests"
    for d in (pos_out, ost_out, sfx_out, manifests):
        d.mkdir(parents=True, exist_ok=True)

    unique_tracks, n_dups = dedupe_tracks(songs_dir)
    print(f"[clean] unique_tracks={len(unique_tracks)} dropped_duplicates={n_dups}", flush=True)

    plan: list[tuple[Path, str, str, dict[str, Any], str]] = []
    quarantined: list[dict[str, Any]] = []

    for p in unique_tracks:
        lrc_info = parse_lrc_file(p.with_suffix(".lrc"))
        bucket, reason = classify_track(p, lrc_info)
        track_id = hashlib.sha1(str(p.relative_to(songs_dir)).encode("utf-8", "replace")).hexdigest()[:12]
        if bucket == "quarantine":
            quarantined.append({
                "track_id": track_id,
                "rel_source": str(p.relative_to(songs_dir)),
                "reason": reason,
            })
        else:
            plan.append((p, bucket, reason, lrc_info, track_id))

    counts_planned: dict[str, int] = defaultdict(int)
    for _, b, _, _, _ in plan:
        counts_planned[b] += 1
    print(
        f"[clean] planned: positive={counts_planned['positive']} "
        f"hard_neg_ost={counts_planned['hard_neg_ost']} "
        f"sfx_silence={counts_planned['sfx_silence']} "
        f"quarantine={len(quarantined)}",
        flush=True,
    )

    def _worker(item: tuple[Path, str, str, dict[str, Any], str]) -> dict[str, Any] | None:
        src, bucket, reason, lrc_info, tid = item
        if bucket == "positive":
            rel_dst = f"positives_16k/{tid}.flac"
        elif bucket == "hard_neg_ost":
            rel_dst = f"hard_neg_ost/{tid}.flac"
        else:
            rel_dst = f"negatives/sfx_silence/ext_{tid}.flac"
        ok, dur = transcode_16k_flac(src, root / rel_dst)
        if not ok or dur < 20.0:
            return None
        ts = [t for t in lrc_info["timestamps"] if 0.0 <= t <= dur]
        return {
            "track_id": tid,
            "bucket": bucket,
            "reason": reason,
            "name": src.name,
            "rel_source": str(src.relative_to(songs_dir)),
            "rel_path": rel_dst,
            "duration": round(dur, 2),
            "n_lyric_lines": lrc_info["text_lines"],
            "t_first_lyric": round(ts[0], 2) if ts else None,
            "t_last_lyric": round(ts[-1], 2) if ts else None,
            "lyric_timestamps": ts,
        }

    pos_records: list[dict[str, Any]] = []
    ost_records: list[dict[str, Any]] = []
    sfx_records: list[dict[str, Any]] = []
    failed = 0

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(_worker, item) for item in plan]
        for done, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            if rec is None:
                failed += 1
            elif rec["bucket"] == "positive":
                pos_records.append(rec)
            elif rec["bucket"] == "hard_neg_ost":
                ost_records.append(rec)
            else:
                sfx_records.append(rec)
            if done % 100 == 0 or done == len(plan):
                print(
                    f"[transcode] {done}/{len(plan)} elapsed={time.monotonic()-t0:.1f}s "
                    f"pos={len(pos_records)} ost={len(ost_records)} failed={failed}",
                    flush=True,
                )

    pos_records.sort(key=lambda r: r["track_id"])
    ost_records.sort(key=lambda r: r["track_id"])

    (manifests / "positives_clean_manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in pos_records) + ("\n" if pos_records else ""),
        encoding="utf-8",
    )
    (manifests / "hard_neg_ost_manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in ost_records) + ("\n" if ost_records else ""),
        encoding="utf-8",
    )
    (manifests / "quarantine_manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in quarantined) + ("\n" if quarantined else ""),
        encoding="utf-8",
    )
    if sfx_records:
        with (manifests / "negatives_manifest.jsonl").open("a", encoding="utf-8") as fp:
            for r in sfx_records:
                fp.write(
                    json.dumps(
                        {
                            "clip_id": f"ext_{r['track_id']}",
                            "bucket": "sfx_silence",
                            "rel_path": r["rel_path"],
                            "subject_id": 0,
                            "title": r["name"],
                            "episode": 0,
                            "start": 0.0,
                            "end": r["duration"],
                            "duration": r["duration"],
                            "has_dialogue_subs": False,
                            "anchors": {"source": "163songs_nature_rain"},
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    summary = {
        "unique_tracks_scanned": len(unique_tracks),
        "duplicates_dropped": n_dups,
        "positives_ready": len(pos_records),
        "positives_with_lrc_ts": sum(1 for r in pos_records if r["t_first_lyric"] is not None),
        "positives_total_hours": round(sum(r["duration"] for r in pos_records) / 3600.0, 2),
        "hard_neg_ost_ready": len(ost_records),
        "hard_neg_ost_total_hours": round(sum(r["duration"] for r in ost_records) / 3600.0, 2),
        "sfx_added": len(sfx_records),
        "quarantined": len(quarantined),
        "failed": failed,
        "elapsed_sec": round(time.monotonic() - t0, 1),
    }
    (manifests / "positives_clean_stats.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("[done]", json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def main() -> int:
    p = argparse.ArgumentParser(description="Clean & transcode 163songs by .lrc on NAS.")
    p.add_argument("--dataset-dir", default="/srv/song_detector_dataset")
    p.add_argument("--source-subdir", default="163songs")
    p.add_argument("--workers", type=int, default=6)
    run(p.parse_args())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
