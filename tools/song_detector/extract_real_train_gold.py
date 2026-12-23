#!/usr/bin/env python3
"""Extract real MKV-chapter-verified full anime episodes (strictly from train_subject_ids) for Hybrid Model v2.

Guarantees zero leakage against real_gold_val:
- Reads manifests/split.json and ONLY scans train_subject_ids (excluding val_subject_ids and optional CLI holdouts).
- Selects full TV episodes (1100-2100s) that have BOTH an exact OP chapter AND an exact ED chapter
  (up to --max-eps-per-series per show for broad series diversity).
- Also parses human ASS song tracks (skipping [aniplayer生成]) so any mid-episode insert song
  is either included or masked out cleanly rather than mislabeled as negative!
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent.parent
for _p in (str(_THIS_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from extract_nas_dataset import (  # noqa: E402
    extract_chapter_songs,
    extract_subtitles_for_episode,
    ffprobe_media_info,
    load_episodes_and_db_songs,
)

try:
    from backend.ab_monitor.acoustic.backbone_features import (
        YAMNET_HOP_SEC,
        decode_audio_16k_mono,
        extract_yamnet_sequence,
        load_yamnet_session,
    )
except ImportError:
    from backbone_features import (  # type: ignore[no-redef]
        YAMNET_HOP_SEC,
        decode_audio_16k_mono,
        extract_yamnet_sequence,
        load_yamnet_session,
    )

_W_SESS: Any = None


def _init_worker(model_path: str, intra_threads: int) -> None:
    global _W_SESS
    _W_SESS = load_yamnet_session(model_path, intra_threads=intra_threads)


def _extract_one(task: dict[str, Any]) -> dict[str, Any] | None:
    global _W_SESS
    out_dir = Path(task["out_dir"])
    ep_id = str(task["id"])
    npy_path = out_dir / f"{ep_id}.npy"
    meta_path = out_dir / f"{ep_id}.json"
    if npy_path.is_file() and meta_path.is_file():
        return json.loads(meta_path.read_text(encoding="utf-8"))

    video_path = Path(task["path"])
    try:
        wav, dur = decode_audio_16k_mono("ffmpeg", video_path, low_priority=True, timeout=120.0)
        if dur < 1000.0:
            return None
        feats = extract_yamnet_sequence(_W_SESS, wav)
        np.save(npy_path, feats.astype(np.float16))
        meta = {
            "id": ep_id,
            "subject_id": task["subject_id"],
            "title": task["title"],
            "episode": task["episode"],
            "npy_rel": f"features_yamnet/train_real/{ep_id}.npy",
            "duration": round(dur, 2),
            "n_frames": int(feats.shape[0]),
            "hop_sec": YAMNET_HOP_SEC,
            "songs": task["songs"],
            "ignore_spans": task["ignore_spans"],
            "is_real_episode": True,
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return meta
    except Exception:
        return None


def main() -> int:
    p = argparse.ArgumentParser(description="Extract real chapter-verified full train episodes on NAS.")
    p.add_argument("--state-db", default="/srv/apps/aniplayer/aniplayer/data/state.db")
    p.add_argument("--dataset-dir", default="/srv/song_detector_dataset")
    p.add_argument("--yamnet-onnx", default="/srv/song_detector_dataset/models/yamnet.onnx")
    p.add_argument(
        "--path-map",
        action="append",
        default=[
            "/media=/srv/Anime",
            "/mnt/library/Bangumi=/srv/Bangumi",
        ],
    )
    p.add_argument("--max-episodes", type=int, default=160)
    p.add_argument("--max-per-series", type=int, default=4)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--intra-threads", type=int, default=2)
    p.add_argument("--exclude-title-keyword", action="append", default=[])
    args = p.parse_args()

    root = Path(args.dataset_dir)
    split = json.loads((root / "manifests" / "split.json").read_text(encoding="utf-8"))
    train_sids = set(int(x) for x in split["train_subject_ids"])
    val_sids = set(int(x) for x in split["val_subject_ids"])
    assert not (train_sids & val_sids), "split leak detected!"

    path_maps = [tuple(item.split("=", 1)) for item in args.path_map if "=" in item]
    by_subject, _ = load_episodes_and_db_songs(Path(args.state_db), path_maps)

    rng = random.Random(20261205)
    out_dir = root / "features_yamnet" / "train_real"
    out_dir.mkdir(parents=True, exist_ok=True)

    tasks: list[dict[str, Any]] = []
    series_covered = 0
    cand_sids = sorted(sid for sid in by_subject if sid in train_sids)
    rng.shuffle(cand_sids)

    print(f"[scan] scanning {len(cand_sids)} train series for MKV chapters...", flush=True)
    for sid in cand_sids:
        if len(tasks) >= args.max_episodes:
            break
        eps = sorted(by_subject[sid], key=lambda e: e.episode_num)
        if not eps:
            continue
        tl = eps[0].title.lower()
        exclude_keywords = [kw.lower() for kw in args.exclude_title_keyword if kw]
        if exclude_keywords and any(tok in tl for tok in exclude_keywords):
            continue
        # Only MKV/MP4 files can carry embedded chapters; prioritize MKV
        mkv_eps = [e for e in eps if e.path.suffix.lower() == ".mkv" and e.episode_num >= 2]
        if not mkv_eps:
            continue
        # Quick probe on first MKV episode to see if this series has OP+ED chapters
        d0, ch0, _ = ffprobe_media_info(mkv_eps[0].path)
        if not (1100.0 <= d0 <= 2100.0):
            continue
        ch_songs0 = extract_chapter_songs(ch0, d0)
        kinds0 = {s["kind"] for s in ch_songs0}
        if not ({"op", "ed"} <= kinds0):
            continue

        rng.shuffle(mkv_eps)
        picked_here = 0
        for ep in mkv_eps:
            if picked_here >= args.max_per_series or len(tasks) >= args.max_episodes:
                break
            dur, chapters, sub_streams = ffprobe_media_info(ep.path)
            if not (1100.0 <= dur <= 2100.0):
                continue
            ch_songs = extract_chapter_songs(chapters, dur)
            kinds = {s["kind"] for s in ch_songs}
            if not ({"op", "ed"} <= kinds):
                continue
            # Also inspect ASS song tracks: any non-overlapping ASS insert song becomes an ignore_span
            # (so we never falsely penalize real unchaptered insert songs as negatives!).
            ass_songs, _ = extract_subtitles_for_episode(ep.path, sub_streams, dur)
            ignore_spans: list[dict[str, float]] = []
            for a in ass_songs:
                if not any(min(a["end"], c["end"]) - max(a["start"], c["start"]) > 15.0 for c in ch_songs):
                    ignore_spans.append({
                        "start": max(0.0, round(a["start"] - 10.0, 2)),
                        "end": min(dur, round(a["end"] + 10.0, 2)),
                    })
            songs = [{"start": s["start"], "end": s["end"], "kind": s["kind"]} for s in ch_songs]
            tasks.append({
                "id": f"real_s{sid}_e{ep.episode_num:03d}",
                "subject_id": sid,
                "title": ep.title,
                "episode": ep.episode_num,
                "path": str(ep.path),
                "out_dir": str(out_dir),
                "songs": songs,
                "ignore_spans": ignore_spans,
            })
            picked_here += 1
        if picked_here > 0:
            series_covered += 1

    print(f"[scan] selected {len(tasks)} exact-chapter train episodes across {series_covered} series", flush=True)
    if not tasks:
        return 0

    t0 = time.monotonic()
    metas: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=args.workers,
        initializer=_init_worker,
        initargs=(args.yamnet_onnx, args.intra_threads),
    ) as pool:
        futs = [pool.submit(_extract_one, t) for t in tasks]
        for done, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            if rec is not None:
                metas.append(rec)
            if done % 20 == 0 or done == len(tasks):
                print(f"[real-train] {done}/{len(tasks)} ok={len(metas)} elapsed={time.monotonic()-t0:.1f}s", flush=True)

    metas.sort(key=lambda m: m["id"])
    out_m = root / "manifests" / "train_real_features_manifest.jsonl"
    out_m.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in metas) + "\n", encoding="utf-8")
    print(f"[done] real_train_episodes={len(metas)} series={series_covered} elapsed={time.monotonic()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
