#!/usr/bin/env python3
"""Train 1D Dual-Head Temporal Song Interval Detector (v2 Hybrid Real+Synthetic + EMA) on GPU.

Architecture (~3.3 MB ONNX, ~27 ms CPU inference per 24-min episode):
- Input: (B, T, 1044) YAMNet embeddings + AudioSet priors + relative loudness @ 0.48s hop
- Backbone: Linear(1044 -> 192) + 6-block Dilated Gated Depthwise-Separable TCN (d=1..32, RF ~121s)
            + 1-layer BiGRU(96*2) with residual skip
- Dual Heads: (B, T, 3) logits -> [song_prob, onset_prob, offset_prob]

v2 upgrades over v1:
1. Hybrid training: 800 domain-aligned synthetic timelines + real MKV-chapter-verified episodes
   (upsampled --real-repeat times) with per-frame ignore masks on unchaptered ASS inserts.
2. Exponential Moving Average (EMA, decay=0.985) weights for tighter boundary calibration.
3. Sharper Gaussian boundary supervision (sigma=1.2s) + cosine warmup.
4. Valid-episode real-gold model selection prioritizing chapter exact IoU@0.75, boundary MAE,
   and full-set recall (filtering truncated/corrupt <50s val audio automatically).
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import DataLoader, Dataset

HOP_SEC = 0.48


class DilatedGatedTCNBlock(nn.Module):
    def __init__(self, channels: int, dilation: int, kernel_size: int = 5, dropout: float = 0.2) -> None:
        super().__init__()
        pad = (kernel_size - 1) * dilation // 2
        self.dw = nn.Conv1d(
            channels,
            channels,
            kernel_size=kernel_size,
            padding=pad,
            dilation=dilation,
            groups=channels,
        )
        self.pw = nn.Conv1d(channels, channels * 2, kernel_size=1)
        self.drop = nn.Dropout(dropout)
        self.norm = nn.LayerNorm(channels)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.dw(x)
        h = self.pw(h)
        a, b = h.chunk(2, dim=1)
        h = a * torch.sigmoid(b)
        h = self.drop(h)
        out = x + h
        return self.norm(out.transpose(1, 2)).transpose(1, 2)


class SongIntervalDetectorNet(nn.Module):
    def __init__(self, in_dim: int = 1044, hidden: int = 192, dropout: float = 0.25) -> None:
        super().__init__()
        self.in_proj = nn.Sequential(
            nn.Linear(in_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
            nn.Dropout(dropout),
        )
        self.tcn = nn.ModuleList([
            DilatedGatedTCNBlock(hidden, dilation=d, kernel_size=5, dropout=0.20)
            for d in (1, 2, 4, 8, 16, 32)
        ])
        self.gru = nn.GRU(
            input_size=hidden,
            hidden_size=hidden // 2,
            num_layers=1,
            batch_first=True,
            bidirectional=True,
        )
        self.gru_norm = nn.LayerNorm(hidden)
        self.head = nn.Sequential(
            nn.Dropout(0.20),
            nn.Linear(hidden, 64),
            nn.GELU(),
            nn.Linear(64, 3),  # [song_logit, onset_logit, offset_logit]
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.in_proj(x)
        hc = h.transpose(1, 2)
        for blk in self.tcn:
            hc = blk(hc)
        ht = hc.transpose(1, 2)
        gru_out, _ = self.gru(ht)
        ht = self.gru_norm(ht + gru_out)
        return self.head(ht)


def make_frame_targets(
    n_frames: int,
    intervals: list[dict[str, Any]],
    ignore_spans: list[dict[str, Any]] | None = None,
    *,
    boundary_sigma_sec: float = 1.2,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build frame-level binary song mask, Gaussian soft onset/offset targets, and valid loss mask."""
    centers = (np.arange(n_frames, dtype=np.float32) + 1.0) * HOP_SEC
    y_song = np.zeros(n_frames, dtype=np.float32)
    y_onset = np.zeros(n_frames, dtype=np.float32)
    y_offset = np.zeros(n_frames, dtype=np.float32)
    valid_mask = np.ones(n_frames, dtype=np.float32)
    inv_2s2 = 1.0 / (2.0 * boundary_sigma_sec * boundary_sigma_sec)

    for iv in intervals:
        s = float(iv["start"])
        e = float(iv["end"])
        if e <= s:
            continue
        y_song[(centers >= s) & (centers <= e)] = 1.0
        y_onset = np.maximum(y_onset, np.exp(-((centers - s) ** 2) * inv_2s2))
        y_offset = np.maximum(y_offset, np.exp(-((centers - e) ** 2) * inv_2s2))

    for ig in ignore_spans or []:
        s = float(ig["start"])
        e = float(ig["end"])
        if e > s:
            valid_mask[(centers >= s) & (centers <= e)] = 0.0

    return y_song, y_onset, y_offset, valid_mask


class CachedFeatureDataset(Dataset):
    def __init__(
        self,
        dataset_dir: Path,
        manifest_paths: list[tuple[Path, int]],
        *,
        crop_frames: int = 1536,
        boundary_sigma_sec: float = 1.2,
        augment: bool = True,
    ) -> None:
        self.root = dataset_dir
        self.crop_frames = crop_frames
        self.augment = augment
        self.feats: list[np.ndarray] = []
        self.targets: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        self.indices: list[int] = []

        for mpath, repeat in manifest_paths:
            if not mpath.is_file() or repeat <= 0:
                continue
            for ln in mpath.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                npy_p = self.root / rec["npy_rel"]
                if not npy_p.is_file():
                    continue
                arr = np.load(npy_p)
                base_idx = len(self.feats)
                self.feats.append(arr)
                self.targets.append(
                    make_frame_targets(
                        int(arr.shape[0]),
                        rec.get("songs") or [],
                        rec.get("ignore_spans") or [],
                        boundary_sigma_sec=boundary_sigma_sec,
                    )
                )
                for _ in range(repeat):
                    self.indices.append(base_idx)

    def __len__(self) -> int:
        return len(self.indices)

    def __getitem__(
        self, idx: int
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        real_idx = self.indices[idx]
        x = self.feats[real_idx].astype(np.float32, copy=True)
        ys, yon, yoff, vmask = self.targets[real_idx]
        t_len = x.shape[0]
        c = self.crop_frames

        if t_len > c:
            start = random.randint(0, t_len - c)
            x = x[start : start + c]
            ys = ys[start : start + c]
            yon = yon[start : start + c]
            yoff = yoff[start : start + c]
            vmask = vmask[start : start + c]
        elif t_len < c:
            pad = c - t_len
            x = np.pad(x, ((0, pad), (0, 0)), mode="constant")
            ys = np.pad(ys, (0, pad), mode="constant")
            yon = np.pad(yon, (0, pad), mode="constant")
            yoff = np.pad(yoff, (0, pad), mode="constant")
            vmask = np.pad(vmask, (0, pad), mode="constant")

        if self.augment:
            x += np.random.normal(0.0, 0.025, size=x.shape).astype(np.float32)
            x[:, -2] += random.uniform(-0.18, 0.18)
            x[:, -1] *= random.uniform(0.8, 1.2)
            if random.random() < 0.5:
                ch_mask = (np.random.random(x.shape[1]) > 0.06).astype(np.float32)
                x *= ch_mask[None, :]
            for _ in range(random.randint(1, 4)):
                w = random.randint(2, 8)
                t0 = random.randint(0, max(0, c - w - 1))
                x[t0 : t0 + w] = 0.0

        return (
            torch.from_numpy(x),
            torch.from_numpy(ys.copy()),
            torch.from_numpy(yon.copy()),
            torch.from_numpy(yoff.copy()),
            torch.from_numpy(vmask.copy()),
        )


def compute_loss(
    logits: torch.Tensor,
    y_song: torch.Tensor,
    y_onset: torch.Tensor,
    y_offset: torch.Tensor,
    valid_mask: torch.Tensor,
) -> torch.Tensor:
    song_logit = logits[:, :, 0]
    onset_logit = logits[:, :, 1]
    offset_logit = logits[:, :, 2]
    denom_mask = valid_mask.sum().clamp_min(1.0)

    bce = F.binary_cross_entropy_with_logits(song_logit, y_song, reduction="none")
    p = torch.sigmoid(song_logit)
    pt = p * y_song + (1.0 - p) * (1.0 - y_song)
    focal = ((((1.0 - pt) ** 1.5) * bce) * valid_mask).sum() / denom_mask

    pm = p * valid_mask
    ym = y_song * valid_mask
    inter = (pm * ym).sum(dim=1)
    denom = pm.sum(dim=1) + ym.sum(dim=1) + 1.0
    dice = (1.0 - (2.0 * inter + 1.0) / denom).mean()

    w_on = (1.0 + 18.0 * y_onset) * valid_mask
    w_off = (1.0 + 18.0 * y_offset) * valid_mask
    l_on = (F.binary_cross_entropy_with_logits(onset_logit, y_onset, reduction="none") * w_on).sum() / denom_mask
    l_off = (F.binary_cross_entropy_with_logits(offset_logit, y_offset, reduction="none") * w_off).sum() / denom_mask

    tv = torch.abs(p[:, 1:] - p[:, :-1])
    non_boundary = (1.0 - torch.clamp(y_onset[:, 1:] + y_offset[:, 1:], 0.0, 1.0)) * valid_mask[:, 1:]
    l_tv = (tv * non_boundary).sum() / denom_mask

    return focal + 0.70 * dice + 0.55 * (l_on + l_off) + 0.03 * l_tv


def decode_song_intervals(
    probs: np.ndarray,
    duration: float,
    *,
    th_high: float = 0.50,
    th_low: float = 0.30,
    th_mean: float = 0.55,
    min_dur: float = 28.0,
    max_dur: float = 220.0,
    bridge_sec: float = 12.0,
    boundary_snap_sec: float = 5.0,
    boundary_min_prob: float = 0.25,
) -> list[dict[str, float]]:
    if probs.shape[0] < 10:
        return []
    p_song = probs[:, 0].astype(np.float32)
    p_on = probs[:, 1].astype(np.float32)
    p_off = probs[:, 2].astype(np.float32)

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

    max_gap_frames = round(bridge_sec / HOP_SEC)
    merged: list[list[int]] = []
    for run in raw_runs:
        if merged and (run[0] - merged[-1][1]) <= max_gap_frames:
            cand_s, cand_e = merged[-1][0], run[1]
            if (cand_e - cand_s) * HOP_SEC <= max_dur and float(np.mean(p_smooth[cand_s:cand_e])) >= th_low:
                merged[-1][1] = cand_e
                continue
        merged.append(run)

    snap_rad = round(boundary_snap_sec / HOP_SEC)
    segments: list[dict[str, float]] = []
    for r0, r1 in merged:
        lo0, hi0 = max(0, r0 - snap_rad), min(n, r0 + snap_rad + 1)
        if hi0 > lo0:
            pk0 = lo0 + int(np.argmax(p_on[lo0:hi0]))
            if float(p_on[pk0]) >= boundary_min_prob:
                r0 = pk0
        lo1, hi1 = max(0, r1 - 1 - snap_rad), min(n, r1 - 1 + snap_rad + 1)
        if hi1 > lo1:
            pk1 = lo1 + int(np.argmax(p_off[lo1:hi1]))
            if float(p_off[pk1]) >= boundary_min_prob:
                r1 = pk1 + 1

        if r1 <= r0:
            continue
        start_s = max(0.0, (r0 + 0.5) * HOP_SEC)
        end_s = min(duration, (r1 + 0.5) * HOP_SEC)
        span = end_s - start_s
        if not (min_dur <= span <= max_dur):
            continue
        conf = float(np.mean(p_smooth[r0:r1]))
        if conf < th_mean:
            continue
        segments.append({
            "start": round(start_s, 2),
            "end": round(end_s, 2),
            "confidence": round(conf, 3),
        })
    return segments


def interval_iou(a0: float, a1: float, b0: float, b1: float) -> float:
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    union = max(1e-6, (a1 - a0) + (b1 - b0) - inter)
    return inter / union


def evaluate_predictions(
    val_records: list[dict[str, Any]],
    preds_by_id: dict[str, list[dict[str, float]]],
    *,
    iou_thresh: float = 0.50,
    source_filter: str | None = None,
) -> dict[str, Any]:
    tp = 0
    fp = 0
    fn = 0
    start_errs: list[float] = []
    end_errs: list[float] = []
    ious: list[float] = []
    zero_fp_eps = 0

    for rec in val_records:
        all_gts = list(rec.get("ground_truth") or [])
        gts = [g for g in all_gts if source_filter is None or g.get("source") == source_filter]
        preds = list(preds_by_id.get(rec["id"], []))

        matched_gt: set[int] = set()
        matched_pred: set[int] = set()
        pairs: list[tuple[float, int, int]] = []
        for pi, pr in enumerate(preds):
            for gi, gt in enumerate(gts):
                ov = interval_iou(pr["start"], pr["end"], float(gt["start"]), float(gt["end"]))
                if ov >= iou_thresh:
                    pairs.append((ov, pi, gi))
        pairs.sort(reverse=True)
        for ov, pi, gi in pairs:
            if pi in matched_pred or gi in matched_gt:
                continue
            matched_pred.add(pi)
            matched_gt.add(gi)
            tp += 1
            ious.append(ov)
            start_errs.append(abs(preds[pi]["start"] - float(gts[gi]["start"])))
            end_errs.append(abs(preds[pi]["end"] - float(gts[gi]["end"])))

        fn += len(gts) - len(matched_gt)
        if source_filter is None:
            ep_fp = len(preds) - len(matched_pred)
            fp += ep_fp
            if ep_fp == 0:
                zero_fp_eps += 1
        else:
            other_gts = [g for g in all_gts if g.get("source") != source_filter]
            ep_fp = 0
            for pi, pr in enumerate(preds):
                if pi in matched_pred:
                    continue
                if any(interval_iou(pr["start"], pr["end"], float(g["start"]), float(g["end"])) >= 0.30 for g in other_gts):
                    continue
                ep_fp += 1
            fp += ep_fp

    prec = tp / max(1, tp + fp)
    rec_v = tp / max(1, tp + fn)
    f1 = 2 * prec * rec_v / max(1e-9, prec + rec_v)
    med_s = float(np.median(start_errs)) if start_errs else 0.0
    med_e = float(np.median(end_errs)) if end_errs else 0.0
    mae_b = float(np.mean(start_errs + end_errs)) if start_errs else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec_v, 4),
        "f1": round(f1, 4),
        "fp_per_ep": round(fp / max(1, len(val_records)), 3),
        "zero_fp_eps": zero_fp_eps,
        "mean_iou": round(float(np.mean(ious)) if ious else 0.0, 4),
        "median_start_err_s": round(med_s, 2),
        "median_end_err_s": round(med_e, 2),
        "boundary_mae_s": round(mae_b, 2),
    }


@torch.no_grad()
def predict_val_probs(
    model: nn.Module,
    val_records: list[dict[str, Any]],
    val_feats: dict[str, np.ndarray],
    device: torch.device,
) -> dict[str, np.ndarray]:
    model.eval()
    out: dict[str, np.ndarray] = {}
    for rec in val_records:
        x = torch.from_numpy(val_feats[rec["id"]].astype(np.float32)).unsqueeze(0).to(device)
        logits = model(x)
        probs = torch.sigmoid(logits).squeeze(0).cpu().numpy()
        out[rec["id"]] = probs
    return out


def export_onnx_model(model: nn.Module, out_path: Path, in_dim: int = 1044) -> None:
    model_cpu = model.to("cpu").eval()
    dummy = torch.randn(1, 200, in_dim, dtype=torch.float32)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        model_cpu,
        (dummy,),
        str(out_path),
        input_names=["features"],
        output_names=["logits"],
        dynamic_axes={"features": {0: "batch", 1: "time"}, "logits": {0: "batch", 1: "time"}},
        opset_version=15,
        dynamo=False,
    )


def update_ema(ema_model: nn.Module, model: nn.Module, decay: float) -> None:
    with torch.no_grad():
        for p_ema, p in zip(ema_model.parameters(), model.parameters(), strict=True):
            p_ema.mul_(decay).add_(p, alpha=1.0 - decay)


def main() -> int:
    p = argparse.ArgumentParser(description="Train 1D Dual-Head Song Interval Detector v2 on NAS GPU.")
    p.add_argument("--dataset-dir", default="/srv/song_detector_dataset")
    p.add_argument("--epochs", type=int, default=40)
    p.add_argument("--batch-size", type=int, default=16)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--hidden", type=int, default=192)
    p.add_argument("--crop-frames", type=int, default=1536)
    p.add_argument("--real-repeat", type=int, default=3)
    p.add_argument("--ema-decay", type=float, default=0.985)
    p.add_argument("--out-stem", default="song_interval_detector_v2")
    p.add_argument("--seed", type=int, default=20261205)
    args = p.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    root = Path(args.dataset_dir)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[train-v2] device={device} hidden={args.hidden} epochs={args.epochs} real_repeat={args.real_repeat}", flush=True)

    train_manifests = [
        (root / "manifests" / "train_features_manifest.jsonl", 1),
        (root / "manifests" / "train_real_features_manifest.jsonl", args.real_repeat),
    ]
    train_ds = CachedFeatureDataset(
        root,
        train_manifests,
        crop_frames=args.crop_frames,
        boundary_sigma_sec=1.2,
        augment=True,
    )
    train_loader = DataLoader(
        train_ds,
        batch_size=args.batch_size,
        shuffle=True,
        num_workers=2,
        pin_memory=(device.type == "cuda"),
        drop_last=True,
    )

    raw_val = [
        json.loads(ln)
        for ln in (root / "manifests" / "val_features_manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    val_records: list[dict[str, Any]] = []
    val_feats: dict[str, np.ndarray] = {}
    for rec in raw_val:
        arr = np.load(root / rec["npy_rel"])
        if int(arr.shape[0]) < 200:
            # Skip truncated/corrupt <96s audio file (e.g. s513878_e010 16s file)
            continue
        val_records.append(rec)
        val_feats[rec["id"]] = arr
    print(
        f"[data] train_items={len(train_ds)} (unique_files={len(train_ds.feats)}) "
        f"valid_real_val={len(val_records)}/{len(raw_val)}",
        flush=True,
    )

    in_dim = int(train_ds.feats[0].shape[1])
    model = SongIntervalDetectorNet(in_dim=in_dim, hidden=args.hidden).to(device)
    ema_model = copy.deepcopy(model).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"[model] in_dim={in_dim} params={n_params:,}", flush=True)

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=2.5e-2)
    warmup_epochs = 3

    def _lr_lambda(ep: int) -> float:
        if ep < warmup_epochs:
            return float(ep + 1) / float(warmup_epochs)
        progress = (ep - warmup_epochs) / max(1, args.epochs - warmup_epochs)
        return 0.02 + 0.98 * 0.5 * (1.0 + float(np.cos(np.pi * progress)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda=_lr_lambda)

    best_score = -1e9
    best_state: dict[str, Any] | None = None
    best_epoch = 0
    t_start = time.monotonic()

    for epoch in range(1, args.epochs + 1):
        model.train()
        total_loss = 0.0
        n_batches = 0
        for x, ys, yon, yoff, vmask in train_loader:
            x = x.to(device, non_blocking=True)
            ys = ys.to(device, non_blocking=True)
            yon = yon.to(device, non_blocking=True)
            yoff = yoff.to(device, non_blocking=True)
            vmask = vmask.to(device, non_blocking=True)

            optimizer.zero_grad(set_to_none=True)
            logits = model(x)
            loss = compute_loss(logits, ys, yon, yoff, vmask)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            optimizer.step()
            update_ema(ema_model, model, args.ema_decay if epoch > 1 else 0.0)
            total_loss += float(loss.item())
            n_batches += 1
        scheduler.step()

        if epoch % 2 == 0 or epoch == args.epochs or epoch == 1:
            eval_net = ema_model if epoch >= 4 else model
            val_probs = predict_val_probs(eval_net, val_records, val_feats, device)
            val_preds = {
                rec["id"]: decode_song_intervals(val_probs[rec["id"]], float(rec["duration"]))
                for rec in val_records
            }
            m_all = evaluate_predictions(val_records, val_preds, iou_thresh=0.50)
            m_ch75 = evaluate_predictions(val_records, val_preds, iou_thresh=0.75, source_filter="chapter")
            # Prioritize chapter exact IoU@0.75 recall & mean_iou & low boundary MAE + full valid recall & mean_iou
            comp = (
                0.35 * m_ch75["recall"]
                + 0.35 * m_ch75["mean_iou"]
                + 0.30 * m_all["recall"]
                + 0.25 * m_all["mean_iou"]
                - 0.04 * m_ch75["boundary_mae_s"]
                - 0.008 * max(0, m_all["fp"] - 19)
            )
            marker = ""
            if comp > best_score:
                best_score = comp
                best_epoch = epoch
                best_state = {k: v.detach().cpu().clone() for k, v in eval_net.state_dict().items()}
                marker = " *BEST*"
            print(
                f"ep={epoch:02d}/{args.epochs} loss={total_loss/max(1,n_batches):.4f} "
                f"ALL@0.5[R={m_all['recall']:.3f} IoU={m_all['mean_iou']:.3f} FP={m_all['fp']}] "
                f"CH@0.75[R={m_ch75['recall']:.3f} IoU={m_ch75['mean_iou']:.3f} MAE={m_ch75['boundary_mae_s']:.2f}s "
                f"med=({m_ch75['median_start_err_s']:.2f},{m_ch75['median_end_err_s']:.2f})s] "
                f"t={time.monotonic()-t_start:.1f}s{marker}",
                flush=True,
            )

    assert best_state is not None
    model.load_state_dict(best_state)
    model.to(device)
    val_probs = predict_val_probs(model, val_records, val_feats, device)

    best_cfg = {"th_high": 0.45, "th_low": 0.25, "th_mean": 0.58}
    best_tune_score = -1e9
    for th_high in (0.45, 0.52, 0.60, 0.68):
        for th_low in (0.25, 0.32, 0.40):
            if th_low >= th_high:
                continue
            for th_mean in (0.50, 0.58, 0.65):
                preds = {
                    rec["id"]: decode_song_intervals(
                        val_probs[rec["id"]],
                        float(rec["duration"]),
                        th_high=th_high,
                        th_low=th_low,
                        th_mean=th_mean,
                    )
                    for rec in val_records
                }
                m50 = evaluate_predictions(val_records, preds, iou_thresh=0.50)
                mch = evaluate_predictions(val_records, preds, iou_thresh=0.75, source_filter="chapter")
                sc = (
                    0.35 * mch["recall"]
                    + 0.35 * mch["mean_iou"]
                    + 0.30 * m50["recall"]
                    + 0.25 * m50["mean_iou"]
                    - 0.04 * mch["boundary_mae_s"]
                    - 0.01 * max(0, m50["fp"] - 19)
                )
                if sc > best_tune_score:
                    best_tune_score = sc
                    best_cfg = {"th_high": th_high, "th_low": th_low, "th_mean": th_mean}

    final_preds = {
        rec["id"]: decode_song_intervals(val_probs[rec["id"]], float(rec["duration"]), **best_cfg)
        for rec in val_records
    }

    report = {
        "model_stem": args.out_stem,
        "best_epoch": best_epoch,
        "best_decoder_cfg": best_cfg,
        "params": n_params,
        "valid_val_episodes": len(val_records),
        "all_valid_iou50": evaluate_predictions(val_records, final_preds, iou_thresh=0.50),
        "chapter_exact_iou75": evaluate_predictions(val_records, final_preds, iou_thresh=0.75, source_filter="chapter"),
        "ass_style_iou50": evaluate_predictions(val_records, final_preds, iou_thresh=0.50, source_filter="ass_style"),
        "aniskip_iou50": evaluate_predictions(val_records, final_preds, iou_thresh=0.50, source_filter="aniskip"),
        "pinned_hard_cases": [
            {
                "id": rec["id"],
                "title": rec["title"],
                "episode": rec["episode"],
                "ground_truth": rec["ground_truth"],
                "predicted": final_preds[rec["id"]],
            }
            for rec in val_records
            if rec.get("pinned_hard_case")
        ],
    }

    models_dir = root / "models"
    torch.save(
        {"state_dict": best_state, "in_dim": in_dim, "hidden": args.hidden, "decoder_cfg": best_cfg},
        models_dir / f"{args.out_stem}.pt",
    )
    onnx_path = models_dir / f"{args.out_stem}.onnx"
    export_onnx_model(model, onnx_path, in_dim=in_dim)
    report["onnx_size_kb"] = round(onnx_path.stat().st_size / 1024.0, 1)

    import onnxruntime as ort

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    sample_id = val_records[0]["id"]
    sample_x = val_feats[sample_id].astype(np.float32)[None, :, :]
    t0 = time.monotonic()
    ort_logits = sess.run(["logits"], {"features": sample_x})[0]
    ort_ms = (time.monotonic() - t0) * 1000.0
    ort_probs = 1.0 / (1.0 + np.exp(-ort_logits[0]))
    report["onnx_cpu_ms_per_episode"] = round(ort_ms, 2)
    report["onnx_vs_torch_max_diff"] = round(float(np.max(np.abs(ort_probs - val_probs[sample_id]))), 6)

    (root / "manifests" / f"eval_report_{args.out_stem}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n=== FINAL MODEL V2 REPORT ===", flush=True)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
