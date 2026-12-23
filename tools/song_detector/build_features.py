#!/usr/bin/env python3
"""Synthesize domain-aligned anime timelines & pre-extract YAMNet 1044-d features on NAS.

Eliminates all major synthetic-to-real domain gaps:
1. LRC-anchored song slicing (TV-size 72-102s, insert 35-72s, extended 102-145s) preserving
   realistic 0.5-11s musical intros while avoiding 40s pure-instrumental full-size tails.
2. Per-episode loudness matching (no loudness-jump shortcut between studio FLAC & TV anime).
3. Realistic overlays (35% songs with dialogue/SFX mixed on top; hard-cut / fade / crossfade /
   pre-song room-tone silence).
4. Pure-instrumental OST hard negatives (both mixed under dialogue AND standalone loud BGM).
5. Whole-timeline lossy codec pass (70% AAC 96-192k, 20% Opus 64-128k, 10% lossless BD) so the
   model cannot cheat by detecting splice seams or codec bandwidth differences.
6. Extracts 56 real unseen validation episodes through the EXACT SAME backbone_features module.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

# Allow running both from repo root and standalone on NAS (scripts/ alongside backbone_features.py)
_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parent.parent
for _p in (str(_THIS_DIR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from backend.ab_monitor.acoustic.backbone_features import (
        YAMNET_HOP_SEC,
        YAMNET_SAMPLE_RATE,
        extract_yamnet_sequence,
        load_yamnet_session,
    )
except ImportError:
    from backbone_features import (  # type: ignore[no-redef]
        YAMNET_HOP_SEC,
        YAMNET_SAMPLE_RATE,
        extract_yamnet_sequence,
        load_yamnet_session,
    )

SR = YAMNET_SAMPLE_RATE  # 16000

# Process-local worker state
_W_SESSION: Any = None
_W_ROOT: Path | None = None
_W_POSITIVES: list[dict[str, Any]] = []
_W_OSTS: list[dict[str, Any]] = []
_W_NEG_CLEAN: list[dict[str, Any]] = []
_W_NEG_BGM: list[dict[str, Any]] = []
_W_NEG_SFX: list[dict[str, Any]] = []


def _init_worker(dataset_dir: str, model_path: str, intra_threads: int) -> None:
    global _W_SESSION, _W_ROOT, _W_POSITIVES, _W_OSTS, _W_NEG_CLEAN, _W_NEG_BGM, _W_NEG_SFX
    _W_ROOT = Path(dataset_dir)
    _W_SESSION = load_yamnet_session(model_path, intra_threads=intra_threads)

    def _load_jsonl(rel: str) -> list[dict[str, Any]]:
        p = _W_ROOT / rel
        if not p.is_file():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    _W_POSITIVES = _load_jsonl("manifests/positives_clean_manifest.jsonl")
    _W_OSTS = _load_jsonl("manifests/hard_neg_ost_manifest.jsonl")
    negs = _load_jsonl("manifests/negatives_manifest.jsonl")
    _W_NEG_CLEAN = [r for r in negs if r.get("bucket") == "dialogue_clean"]
    _W_NEG_BGM = [r for r in negs if r.get("bucket") == "dialogue_bgm_hard"]
    _W_NEG_SFX = [r for r in negs if r.get("bucket") == "sfx_silence"]


def _active_rms_db(wav: np.ndarray) -> float:
    if len(wav) < 1600:
        return -40.0
    hop = 1600
    n = len(wav) // hop
    chunks = wav[: n * hop].reshape((n, hop))
    rms = np.sqrt(np.mean(chunks * chunks, axis=1, dtype=np.float64) + 1e-12)
    dbs = 20.0 * np.log10(np.maximum(rms, 1e-6))
    active = dbs[dbs > -50.0]
    if len(active) == 0:
        return float(np.percentile(dbs, 75))
    return float(np.percentile(active, 70))


def _scale_to_db(wav: np.ndarray, target_db: float) -> np.ndarray:
    cur_db = _active_rms_db(wav)
    gain_db = max(-24.0, min(24.0, target_db - cur_db))
    return (wav * float(10.0 ** (gain_db / 20.0))).astype(np.float32)


def _read_flac_slice(path: Path, start_sec: float, dur_sec: float) -> np.ndarray:
    try:
        info = sf.info(str(path))
        total_frames = info.frames
        s_frame = max(0, min(max(0, total_frames - 1), int(start_sec * info.samplerate)))
        n_frames = max(1, min(max(1, total_frames - s_frame), int(dur_sec * info.samplerate)))
        try:
            data, sr = sf.read(str(path), start=s_frame, frames=n_frames, dtype="float32", always_2d=False)
        except Exception:
            full, sr = sf.read(str(path), dtype="float32", always_2d=False)
            data = full[s_frame : s_frame + n_frames]
    except Exception:
        return np.zeros(0, dtype=np.float32)
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.float32)
    if sr != SR and len(data) > 0:
        # Linear fallback resample (all prepared clips are already 16kHz)
        x_old = np.linspace(0.0, 1.0, len(data), dtype=np.float64)
        n_new = max(1, round(len(data) * SR / sr))
        x_new = np.linspace(0.0, 1.0, n_new, dtype=np.float64)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return data


def _apply_fades(wav: np.ndarray, fade_in_s: float, fade_out_s: float) -> np.ndarray:
    out = wav.copy()
    fi = min(len(out) // 3, int(fade_in_s * SR))
    fo = min(len(out) // 3, int(fade_out_s * SR))
    if fi > 1:
        out[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    if fo > 1:
        out[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    return out


def _choose_song_crop(song: dict[str, Any], rng: random.Random) -> tuple[float, float]:
    """LRC-anchored crop simulating TV-size OP/ED (60%), insert songs (25%), extended (15%)."""
    dur = float(song["duration"])
    ts: list[float] = song.get("lyric_timestamps") or []
    t_first = song.get("t_first_lyric")
    t_last = song.get("t_last_lyric")

    roll = rng.random()
    if roll < 0.60:
        target_len = rng.uniform(72.0, 102.0)
    elif roll < 0.85:
        target_len = rng.uniform(36.0, 72.0)
    else:
        target_len = rng.uniform(102.0, 145.0)
    target_len = min(target_len, max(28.0, dur - 1.0))

    if t_first is not None and t_last is not None and (t_last - t_first) >= 25.0:
        # 55% anchor near song start (preserving 0.5-11s realistic OP/ED musical intro),
        # 45% anchor on a chorus / mid-song lyric line (with 1-6s lead-in).
        if rng.random() < 0.55:
            lead = rng.uniform(0.5, min(11.0, max(1.0, float(t_first))))
            start = max(0.0, float(t_first) - lead)
        else:
            valid_anchors = [t for t in ts if t <= max(float(t_first), float(t_last) - target_len * 0.65)]
            anchor = rng.choice(valid_anchors) if valid_anchors else float(t_first)
            start = max(0.0, anchor - rng.uniform(1.0, 6.0))
        # Avoid trailing >12s pure-instrumental tail past the last lyric.
        max_end = min(dur, float(t_last) + rng.uniform(2.0, 10.0))
        if start + target_len > max_end:
            start = max(0.0, max_end - target_len)
        end = min(dur, start + target_len)
        if end - start >= 28.0:
            return start, end - start

    max_start = max(0.0, dur - target_len)
    start = rng.uniform(0.0, max_start) if max_start > 0 else 0.0
    return start, min(target_len, dur - start)


def _apply_codec_degradation(wav: np.ndarray, rng: random.Random) -> np.ndarray:
    """Run entire timeline through one lossy codec pass (70% AAC, 20% Opus, 10% clean BD)."""
    roll = rng.random()
    if roll >= 0.90:
        return wav
    pcm_bytes = np.clip(wav, -1.0, 1.0).astype(np.float32).tobytes()
    if roll < 0.70:
        bitrate = rng.choice(["96k", "128k", "160k", "192k"])
        enc_cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
            "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
            "-c:a", "aac", "-b:a", bitrate, "-f", "adts", "pipe:1",
        ]
        dec_fmt = "aac"
    else:
        bitrate = rng.choice(["64k", "96k", "128k"])
        enc_cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
            "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
            "-c:a", "libopus", "-b:a", bitrate, "-f", "ogg", "pipe:1",
        ]
        dec_fmt = "ogg"

    dec_cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1",
        "-f", dec_fmt, "-i", "pipe:0",
        "-ac", "1", "-ar", str(SR), "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
    ]
    try:
        enc = subprocess.run(enc_cmd, input=pcm_bytes, capture_output=True, timeout=45, check=False)
        if enc.returncode != 0 or not enc.stdout:
            return wav
        dec = subprocess.run(dec_cmd, input=enc.stdout, capture_output=True, timeout=45, check=False)
        if dec.returncode != 0 or not dec.stdout:
            return wav
        usable = (len(dec.stdout) // 4) * 4
        out = np.frombuffer(dec.stdout[:usable], dtype=np.float32).copy()
        # Keep exact sample length so timestamps never drift even by 1 codec priming frame.
        if len(out) >= len(wav):
            return out[: len(wav)]
        return np.pad(out, (0, len(wav) - len(out)), mode="constant")
    except Exception:
        return wav


def _build_base_bed(total_samples: int, ep_ref_db: float, rng: random.Random) -> np.ndarray:
    """Assemble realistic anime dialogue + BGM + SFX + room-tone silence timeline bed."""
    assert _W_ROOT is not None
    bed = np.zeros(total_samples, dtype=np.float32)
    pos = 0
    while pos < total_samples:
        r = rng.random()
        if r < 0.08:
            # Programmatic low-level room tone / scene-cut silence (0.8 - 8.0 s)
            seg_len = min(total_samples - pos, int(rng.uniform(0.8, 8.0) * SR))
            noise_db = rng.uniform(-64.0, -46.0)
            amp = float(10.0 ** (noise_db / 20.0))
            chunk = (rng.gauss(0, 1) * 0.0 + np.random.default_rng(rng.randint(0, 2**31 - 1)).standard_normal(seg_len).astype(np.float32) * amp)
        else:
            if r < 0.56 and _W_NEG_CLEAN:
                src = rng.choice(_W_NEG_CLEAN)
            elif r < 0.90 and _W_NEG_BGM:
                src = rng.choice(_W_NEG_BGM)
            elif _W_NEG_SFX:
                src = rng.choice(_W_NEG_SFX)
            else:
                src = rng.choice(_W_NEG_CLEAN)
            dur = float(src["duration"])
            take = min(dur, rng.uniform(25.0, min(140.0, max(26.0, dur))))
            off = rng.uniform(0.0, max(0.0, dur - take))
            chunk = _read_flac_slice(_W_ROOT / src["rel_path"], off, take)
            if len(chunk) < 1600:
                continue
            target_db = ep_ref_db + rng.uniform(-3.0, 2.0)
            chunk = _scale_to_db(chunk, target_db)
            chunk = _apply_fades(chunk, rng.uniform(0.05, 0.35), rng.uniform(0.05, 0.35))

        take_n = min(len(chunk), total_samples - pos)
        bed[pos : pos + take_n] += chunk[:take_n]
        # Slight overlap crossfade at bed joins
        xfade = min(take_n // 4, int(rng.uniform(0.05, 0.35) * SR))
        pos += max(1, take_n - xfade)
    return bed


def _generate_one_timeline(task: tuple[int, int, str]) -> dict[str, Any]:
    idx, seed, out_dir_str = task
    assert _W_ROOT is not None and _W_SESSION is not None
    out_dir = Path(out_dir_str)
    npy_path = out_dir / f"syn_{idx:04d}.npy"
    meta_path = out_dir / f"syn_{idx:04d}.json"
    if npy_path.is_file() and meta_path.is_file():
        return json.loads(meta_path.read_text(encoding="utf-8"))

    rng = random.Random(seed)
    timeline_sec = rng.uniform(720.0, 1080.0)  # 12 - 18 min
    total_samples = round(timeline_sec * SR)
    ep_ref_db = rng.uniform(-25.5, -18.5)

    wav = _build_base_bed(total_samples, ep_ref_db, rng)

    # ---- Step A: Choose non-overlapping song placements (0 to 3 songs, position-independent!) ----
    r_count = rng.random()
    if r_count < 0.12:
        n_songs = 0
    elif r_count < 0.32:
        n_songs = 1
    elif r_count < 0.80:
        n_songs = 2
    else:
        n_songs = 3

    placed_songs: list[dict[str, Any]] = []
    occupied: list[tuple[float, float]] = []

    for _ in range(n_songs):
        song = rng.choice(_W_POSITIVES)
        crop_off, crop_dur = _choose_song_crop(song, rng)
        if crop_dur >= timeline_sec - 40.0:
            continue
        # Try up to 25 random positions across the ENTIRE timeline (no positional bias!)
        chosen_start: float | None = None
        for _try in range(25):
            cand_s = rng.uniform(4.0, timeline_sec - crop_dur - 4.0)
            cand_e = cand_s + crop_dur
            if all((cand_e + 40.0 <= os0 or cand_s >= oe0 + 40.0) for os0, oe0 in occupied):
                chosen_start = cand_s
                break
        if chosen_start is None:
            continue

        song_wav = _read_flac_slice(_W_ROOT / song["rel_path"], crop_off, crop_dur)
        if len(song_wav) < int(25.0 * SR):
            continue
        actual_dur = len(song_wav) / float(SR)
        s0 = chosen_start
        s1 = s0 + actual_dur
        i0 = round(s0 * SR)
        i1 = i0 + len(song_wav)
        if i1 > total_samples:
            song_wav = song_wav[: total_samples - i0]
            actual_dur = len(song_wav) / float(SR)
            s1 = s0 + actual_dur
            i1 = total_samples

        song_db = ep_ref_db + rng.uniform(-2.5, 4.5)
        song_wav = _scale_to_db(song_wav, song_db)

        # Optional 0.5-3.5s pre-song room-tone pause (teaches exact onset after cold-open silence!)
        if rng.random() < 0.30 and i0 > int(4.0 * SR):
            sil_n = int(rng.uniform(0.6, 3.2) * SR)
            sil_start = i0 - sil_n
            wav[sil_start:i0] *= 0.05

        # Transition style: 35% hard cut, 40% fade, 25% crossfade
        tr_roll = rng.random()
        if tr_roll < 0.35:
            fi, fo = rng.uniform(0.03, 0.15), rng.uniform(0.05, 0.25)
        elif tr_roll < 0.75:
            fi, fo = rng.uniform(0.5, 2.8), rng.uniform(0.6, 3.0)
        else:
            fi, fo = rng.uniform(1.0, 3.5), rng.uniform(1.0, 3.5)
        song_wav = _apply_fades(song_wav, fi, fo)

        # 35% keep dialogue/SFX overlay on top of song; 65% replace/heavily duck bed
        has_overlay = rng.random() < 0.35
        if has_overlay:
            # Duck bed relative to song by 4 - 15 dB so song remains foreground with real voiceover
            duck_db = rng.uniform(-15.0, -4.0)
            duck_gain = float(10.0 ** ((song_db + duck_db - ep_ref_db) / 20.0))
            duck_gain = min(0.85, max(0.08, duck_gain))
            wav[i0:i1] = wav[i0:i1] * duck_gain + song_wav
        else:
            # Clean ducking envelope at boundaries
            fi_n = min(len(song_wav) // 4, int(fi * SR))
            fo_n = min(len(song_wav) // 4, int(fo * SR))
            bed_env = np.zeros(len(song_wav), dtype=np.float32)
            if fi_n > 1:
                bed_env[:fi_n] = np.linspace(1.0, 0.0, fi_n, dtype=np.float32)
            if fo_n > 1:
                bed_env[-fo_n:] = np.linspace(0.0, 1.0, fo_n, dtype=np.float32)
            wav[i0:i1] = wav[i0:i1] * bed_env + song_wav

        occupied.append((s0, s1))
        placed_songs.append({
            "start": round(s0, 2),
            "end": round(s1, 2),
            "track_id": song["track_id"],
            "has_overlay": has_overlay,
        })

    # ---- Step B: Inject Pure-Instrumental OST Hard Negatives (label = 0!) ----
    ost_injected = 0
    if _W_OSTS and rng.random() < 0.80:
        n_ost = rng.randint(1, 3)
        for _ in range(n_ost):
            ost = rng.choice(_W_OSTS)
            odur = float(ost["duration"])
            take = min(odur - 1.0, rng.uniform(30.0, min(115.0, max(32.0, odur - 1.0))))
            if take < 25.0:
                continue
            chosen_os: float | None = None
            for _try in range(20):
                cs = rng.uniform(4.0, timeline_sec - take - 4.0)
                ce = cs + take
                if all((ce + 10.0 <= os0 or cs >= oe0 + 10.0) for os0, oe0 in occupied):
                    chosen_os = cs
                    break
            if chosen_os is None:
                continue
            off = rng.uniform(0.0, max(0.0, odur - take))
            ost_wav = _read_flac_slice(_W_ROOT / ost["rel_path"], off, take)
            if len(ost_wav) < int(20.0 * SR):
                continue
            oi0 = round(chosen_os * SR)
            oi1 = min(total_samples, oi0 + len(ost_wav))
            ost_wav = ost_wav[: oi1 - oi0]
            ost_wav = _apply_fades(ost_wav, rng.uniform(0.5, 2.5), rng.uniform(0.5, 2.5))

            # 65% BGM under dialogue, 35% loud standalone orchestral/piano BGM without dialogue!
            if rng.random() < 0.65:
                ost_db = ep_ref_db + rng.uniform(-10.0, 2.5)
                wav[oi0:oi1] += _scale_to_db(ost_wav, ost_db)
            else:
                ost_db = ep_ref_db + rng.uniform(-3.0, 4.0)
                wav[oi0:oi1] = wav[oi0:oi1] * 0.10 + _scale_to_db(ost_wav, ost_db)
            occupied.append((chosen_os, chosen_os + len(ost_wav) / float(SR)))
            ost_injected += 1

    # Soft limiter to avoid clipping distortion before codec pass
    peak = float(np.max(np.abs(wav)))
    if peak > 0.96:
        wav = (wav * (0.95 / peak)).astype(np.float32)

    # Whole-timeline codec degradation (destroys splice & Hi-Res FLAC shortcuts!)
    wav = _apply_codec_degradation(wav, rng)

    feats = extract_yamnet_sequence(_W_SESSION, wav)
    np.save(npy_path, feats.astype(np.float16))

    placed_songs.sort(key=lambda item: item["start"])
    meta = {
        "id": f"syn_{idx:04d}",
        "npy_rel": f"features_yamnet/train/syn_{idx:04d}.npy",
        "duration": round(len(wav) / float(SR), 2),
        "n_frames": int(feats.shape[0]),
        "hop_sec": YAMNET_HOP_SEC,
        "songs": placed_songs,
        "ost_hard_negs": ost_injected,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def _extract_val_episodes(dataset_dir: Path, model_path: Path) -> list[dict[str, Any]]:
    val_manifest = dataset_dir / "manifests" / "real_gold_val_manifest.jsonl"
    recs = [json.loads(ln) for ln in val_manifest.read_text(encoding="utf-8").splitlines() if ln.strip()]
    out_dir = dataset_dir / "features_yamnet" / "val"
    out_dir.mkdir(parents=True, exist_ok=True)
    sess = load_yamnet_session(model_path, intra_threads=4)
    val_items: list[dict[str, Any]] = []
    t0 = time.monotonic()
    for i, rec in enumerate(recs, 1):
        ep_id = Path(rec["rel_path"]).stem
        npy_path = out_dir / f"{ep_id}.npy"
        if npy_path.is_file():
            arr = np.load(npy_path, mmap_mode="r")
            n_frames = int(arr.shape[0])
        else:
            wav, sr = sf.read(str(dataset_dir / rec["rel_path"]), dtype="float32", always_2d=False)
            if wav.ndim > 1:
                wav = wav.mean(axis=1).astype(np.float32)
            assert sr == SR, f"unexpected sr={sr}"
            feats = extract_yamnet_sequence(sess, wav)
            n_frames = int(feats.shape[0])
            np.save(npy_path, feats.astype(np.float16))
        val_items.append({
            **rec,
            "id": ep_id,
            "npy_rel": f"features_yamnet/val/{ep_id}.npy",
            "n_frames": n_frames,
            "hop_sec": YAMNET_HOP_SEC,
        })
        if i % 10 == 0 or i == len(recs):
            print(f"[val-feat] {i}/{len(recs)} elapsed={time.monotonic()-t0:.1f}s", flush=True)
    out_m = dataset_dir / "manifests" / "val_features_manifest.jsonl"
    out_m.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in val_items) + "\n", encoding="utf-8")
    return val_items


def main() -> int:
    p = argparse.ArgumentParser(description="Build domain-aligned synthetic train + real val YAMNet features.")
    p.add_argument("--dataset-dir", default="/srv/song_detector_dataset")
    p.add_argument("--yamnet-onnx", default="/srv/song_detector_dataset/models/yamnet.onnx")
    p.add_argument("--num-timelines", type=int, default=800)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--intra-threads", type=int, default=2)
    p.add_argument("--seed", type=int, default=20261205)
    args = p.parse_args()

    dataset_dir = Path(args.dataset_dir)
    model_path = Path(args.yamnet_onnx)
    train_out = dataset_dir / "features_yamnet" / "train"
    train_out.mkdir(parents=True, exist_ok=True)

    print("[step] extracting 56 real_gold_val episodes...", flush=True)
    val_items = _extract_val_episodes(dataset_dir, model_path)
    print(f"[step] val ready: {len(val_items)} episodes", flush=True)

    print(f"[step] synthesizing {args.num_timelines} domain-aligned timelines with {args.workers} workers...", flush=True)
    tasks = [(i, args.seed + i * 7919, str(train_out)) for i in range(args.num_timelines)]
    t0 = time.monotonic()
    metas: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=args.workers,
        initializer=_init_worker,
        initargs=(str(dataset_dir), str(model_path), args.intra_threads),
    ) as pool:
        futs = [pool.submit(_generate_one_timeline, t) for t in tasks]
        for done, fut in enumerate(as_completed(futs), 1):
            metas.append(fut.result())
            if done % 50 == 0 or done == len(tasks):
                n_songs = sum(len(m["songs"]) for m in metas)
                n_osts = sum(int(m["ost_hard_negs"]) for m in metas)
                print(
                    f"[train-feat] {done}/{len(tasks)} elapsed={time.monotonic()-t0:.1f}s "
                    f"songs={n_songs} ost_hard_negs={n_osts}",
                    flush=True,
                )

    metas.sort(key=lambda m: m["id"])
    out_m = dataset_dir / "manifests" / "train_features_manifest.jsonl"
    out_m.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in metas) + "\n", encoding="utf-8")
    print(
        f"[done] train={len(metas)} timelines, total_songs={sum(len(m['songs']) for m in metas)}, "
        f"val={len(val_items)} episodes, elapsed={time.monotonic()-t0:.1f}s",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
