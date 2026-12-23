#!/usr/bin/env python3
# ruff: noqa: RUF002, RUF003
"""弱网档位码率测量：四档 profile + 多档 master，逐分片统计。

输出 .weaknet/results/segment-bitrate.json：
- 每档：视频流平均码率（ffprobe）、音频流平均码率、容器总码率、
  分片级容器峰值（网络视角）、统计窗口（分片数/时长）。
- 诚实容差：x264 VBV 约束的是视频流峰值（maxrate），TS 容器另有
  ~5-8% 开销（含音频与 PSI/PAT/PMT），容器峰值 > 视频 maxrate 属预期，
  报告中分别列出并用各自标准评估，不混为一谈。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FFPROBE = Path(os.getenv("WEAKNET_FFPROBE") or shutil.which("ffprobe") or str(REPO / ".local-artifacts/ffmpeg/bin/ffprobe"))
FFMPEG = Path(os.getenv("WEAKNET_FFMPEG") or shutil.which("ffmpeg") or str(REPO / ".local-artifacts/ffmpeg/bin/ffmpeg"))
SESSION = json.loads((REPO / ".weaknet/recovery/session.json").read_text())
BASE, COOKIE = SESSION["base"], SESSION["cookie"]
OWNER = json.loads((REPO / ".weaknet/recovery/owner.json").read_text())
if OWNER.get("repo") != str(REPO) or f"http://127.0.0.1:{OWNER['port']}" != BASE:
    raise RuntimeError("bitrate probe requires the owned localhost runtime")
BANGUMI = SESSION["items"][0]["id"]


def http(method: str, path: str, body: dict | None = None, timeout: int = 120) -> dict:
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Cookie": f"ab_monitor_session={COOKIE}"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


def wait_complete(key: str, client: str, deadline_s: float = 420) -> dict:
    """等到整段编码完成（status=ready 且非 running/queued）。"""
    deadline = time.time() + deadline_s
    last = {}
    while time.time() < deadline:
        last = http("POST", "/api/transcode/heartbeat", {"key": key, "client_id": client})
        if last.get("status") == "ready" and last.get("ready"):
            return last
        time.sleep(2.0)
    raise TimeoutError(f"transcode {key[:8]} not complete: status={last.get('status')}")


def elementary_stream_bytes(segment: Path, stream: str) -> int:
    """用 `ffmpeg -c copy -f data` 精确取视频/音频 ES 字节数。"""
    result = subprocess.run(
        [str(FFMPEG), "-v", "error", "-i", str(segment), "-map", f"0:{stream}", "-c", "copy", "-f", "data", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=False,
    )
    return len(result.stdout)


def measure_segment_es(segment: Path, duration_s: float) -> dict:
    video_bytes = elementary_stream_bytes(segment, "v:0")
    audio_bytes = elementary_stream_bytes(segment, "a:0")
    total = segment.stat().st_size
    seconds = max(duration_s, 0.001)
    return {
        "container_kbps": round(total * 8 / seconds / 1000),
        "video_es_kbps": round(video_bytes * 8 / seconds / 1000),
        "audio_es_kbps": round(audio_bytes * 8 / seconds / 1000),
        "mux_overhead_kbps": round(max(0, total - video_bytes - audio_bytes) * 8 / seconds / 1000),
    }


def measure_variant(directory: Path, variant_playlist: str, seg_glob: str) -> dict:
    playlist_text = (directory / variant_playlist).read_text(errors="replace")
    durations = [float(m.group(1)) for m in re.finditer(r"#EXTINF:([0-9.]+)", playlist_text)]
    segments = sorted(directory.glob(seg_glob))
    if not segments or not durations:
        return {}
    seg_durations = durations[: len(segments)]
    per_segment = [measure_segment_es(seg, d) for seg, d in zip(segments, seg_durations, strict=False)]
    container_rates = [row["container_kbps"] for row in per_segment]
    video_rates = [row["video_es_kbps"] for row in per_segment]
    audio_rates = [row["audio_es_kbps"] for row in per_segment]
    overhead_rates = [row["mux_overhead_kbps"] for row in per_segment]
    return {
        "segments": len(segments),
        "window_seconds": round(sum(seg_durations), 1),
        "container_avg_kbps": round(sum(container_rates) / len(container_rates)),
        "container_peak_kbps": round(max(container_rates)),
        "video_es_avg_kbps": round(sum(video_rates) / len(video_rates)),
        "video_es_peak_kbps": round(max(video_rates)),
        "audio_es_avg_kbps": round(sum(audio_rates) / len(audio_rates)),
        "mux_overhead_avg_kbps": round(sum(overhead_rates) / len(overhead_rates)),
    }


def main() -> int:
    profiles = ["p360", "p480", "p720", "p1080"]
    results = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "source": {"bangumi": BANGUMI}, "variants": [], "notes": [
        "video VBV 约束视频流峰值(maxrate)；TS 容器含音频+PAT/PMT 开销(~5-8%)，容器峰值可高于视频 maxrate，属预期",
        "container_* 为分片字节/时长（网络传输视角）；video/audio stream 为 ffprobe 流级平均",
    ]}
    clients = []
    for profile in profiles:
        client = f"measure-{profile}-0001"
        encode_start = time.time()
        started = http("POST", "/api/transcode/start", {
            "bangumi_id": BANGUMI, "episode": 1, "file": 0,
            "profile_id": profile, "start_time": 0, "client_id": client,
        })
        cache_hit = started.get("status") == "ready"
        status = wait_complete(started["key"], client)
        encode_wall_s = round(time.time() - encode_start, 1)
        clients.append((started["key"], client))
        directory = REPO / ".weaknet/recovery/root/transcode-cache" / started["key"]
        time.sleep(1.0)
        measured = measure_variant(directory, "index.m3u8", "seg_*.ts")
        declared = (status.get("quality") or {}).get("profile") or {}
        results["variants"].append({
            "profile": profile,
            "declared": {k: declared.get(k) for k in ("video_kbps", "maxrate_kbps", "bufsize_kbits", "audio_kbps")},
            "cache_hit": cache_hit,
            "encode_wall_seconds": encode_wall_s,
            "encode_speed_x": None if cache_hit else round(90.0 / max(encode_wall_s, 0.1), 1),
            **measured,
        })
        print(f"{profile}: {measured}")
    # 多档 master（ep3）。
    client = "measure-auto-0001"
    started = http("POST", "/api/transcode/start", {
        "bangumi_id": BANGUMI, "episode": 3, "file": 0,
        "profile_id": "auto", "start_time": 0, "client_id": client,
    })
    status = wait_complete(started["key"], client, deadline_s=600)
    clients.append((started["key"], client))
    directory = REPO / ".weaknet/recovery/root/transcode-cache" / started["key"]
    for tier, seg_glob in (("p720", "seg_720p_*.ts"), ("p360", "seg_360p_*.ts")):
        measured = measure_variant(directory, f"stream_{tier[1:]}p.m3u8", seg_glob)
        results["variants"].append({"profile": f"auto/{tier}", "declared": None, **measured})
        print(f"auto/{tier}: {measured}")
    for key, client in clients:
        with contextlib.suppress(Exception):
            http("POST", "/api/transcode/stop", {"key": key, "client_id": client})
    results["encode_speed"] = measure_encode_speed()
    out = REPO / f".weaknet/recovery/runs/bitrate-{time.time_ns()}/segment-bitrate.json"
    out.parent.mkdir(parents=True, exist_ok=False)
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"wrote {out}")
    return 0




def measure_encode_speed() -> list[dict]:
    """用新起点（s4 量化键）强制全新编码，测各档编码速度。"""
    speeds = []
    for profile in ["p360", "p480", "p720", "p1080", "auto"]:
        client = f"speed-{profile}-0001"
        t0 = time.time()
        started = http("POST", "/api/transcode/start", {
            "bangumi_id": BANGUMI, "episode": 1 if profile != "auto" else 3, "file": 0,
            "profile_id": profile, "start_time": 4, "client_id": client,
        })
        if started.get("status") == "ready":
            continue  # 已有缓存，跳过（速度另测）。
        duration = 86.0 if profile != "auto" else 236.0
        wait_complete(started["key"], client, deadline_s=900)
        wall = time.time() - t0
        speeds.append({
            "profile": profile,
            "content_seconds": duration,
            "encode_wall_seconds": round(wall, 1),
            "encode_speed_x": round(duration / max(wall, 0.1), 1),
        })
        print(f"speed {profile}: {speeds[-1]}")
        with contextlib.suppress(Exception):
            http("POST", "/api/transcode/stop", {"key": started["key"], "client_id": client})
    return speeds


if __name__ == "__main__":
    lock_path = REPO / ".weaknet/recovery/harness.lock"
    with lock_path.open("x") as lock:
        lock.write(json.dumps({"pid": os.getpid(), "kind": "bitrate", "startedAt": time.time()}))
        lock.flush()
        try:
            sys.exit(main())
        finally:
            lock_path.unlink(missing_ok=True)
