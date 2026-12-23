from __future__ import annotations

import hashlib
import os
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ab_monitor.main as main
from ab_monitor.media_storage import MediaStorageBusy, MediaStorageHang
from fastapi.testclient import TestClient
from test_metadata_callers import config_for


def new_permit_context(client, gate):
    return mock.patch.object(client.app.state.runtime.thumbnails, "permits", gate)


def observations(base, app_factory=None, permit_context=None):
    current_runtime = app_factory is None
    app_factory = app_factory or main.create_app
    permit_context = permit_context or new_permit_context
    result = {}
    cases = [
        ("denied", 640, "denied"),
        ("untrusted", 640, "untrusted"),
        ("missing", 640, "missing"),
        ("read-hang", 640, "read-hang"),
        ("read-busy", 640, "read-busy"),
        ("queue-full", 640, "queue-full"),
    ]
    cases += [(f"cold-{width}", width, "cold") for width in [160, 288, 480, 640, 123]]
    cases += [(f"warm-{width}", width, "warm") for width in [160, 288, 480, 640]]
    cases += [(f"scale-{width}", width, "scale") for width in [160, 288, 480]]
    cases += [
        ("scale-failed", 288, "scale-failed"),
        ("scale-timeout", 288, "scale-timeout"),
        ("first-failed", 640, "first-failed"),
        ("first-timeout", 640, "first-timeout"),
        ("both-failed", 640, "both-failed"),
        ("both-timeout", 640, "both-timeout"),
        ("both-oserror", 640, "both-oserror"),
    ]
    for name, width, mode in cases:
        root = (base / name).resolve()
        root.mkdir(parents=True)
        media = root / "video.mkv"
        media.write_bytes(b"controlled-video")
        os.utime(media, (1000, 1000))
        trace = []
        with TestClient(app_factory(config_for(root)), raise_server_exceptions=False) as client:
            if mode != "denied":
                assert (
                    client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code
                    == 200
                )
            rt = client.app.state.runtime

            def video(*args, media=media, mode=mode, trace=trace):
                # modern 的 video 解析新增尾随 episode_kind(缺省 tv): 对拍归一化掉。
                trace.append(["video", *args[:3]])
                if mode == "missing":
                    raise FileNotFoundError("controlled missing")
                return {"file": {"path": media}}

            def trusted(path, *, mode=mode, trace=trace):
                trace.append(["trusted", str(path)])
                return mode != "untrusted"

            def readable(path, *, mode=mode, trace=trace, **kwargs):
                trace.append(["readable", str(path)])
                if mode == "read-hang":
                    raise MediaStorageHang("deadline")
                if mode == "read-busy":
                    raise MediaStorageBusy("busy")

            rt.web_playback = replace(
                rt.web_playback,
                video=video,
                trusted_path=trusted,
                storage=SimpleNamespace(
                    probe_readable=readable,
                    stat_path=lambda p, **kw: Path(p).stat(),
                    resolve_path=lambda p, **kw: Path(p).resolve(**kw),
                    run_thumbnail=lambda cmd, path, timeout, temporary: subprocess.run(
                        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout, check=False
                    ),
                ),
                ffmpeg_path=lambda: "controlled-ffmpeg",
            )
            stat = media.stat()
            stamp = f"{media}:{stat.st_size}:{stat.st_mtime_ns}"
            if current_runtime:
                from ab_monitor.playback.rules import media_cache_key

                digest = media_cache_key(media, stat)[:32]
            else:
                digest = hashlib.sha256(stamp.encode()).hexdigest()[:32]
            cache = root / "static/episode-thumbnails"
            cache.mkdir(parents=True, exist_ok=True)
            actualwidth = width if width in [160, 288, 480, 640] else 640
            target = cache / (f"{digest}.jpg" if actualwidth == 640 else f"{digest}.w{actualwidth}.jpg")
            if mode == "warm":
                target.write_bytes(b"historical-jpeg")
                os.utime(target, (1000, 1000))
            if mode.startswith("scale"):
                (cache / (digest + ".jpg")).write_bytes(b"historical-master")
            calls = []

            def run(command, *, calls=calls, mode=mode, trace=trace, **kwargs):
                calls.append(command)
                trace.append(
                    [
                        "process",
                        command,
                        {k: v if isinstance(v, (int, float, bool, str)) else str(v) for k, v in kwargs.items()},
                    ]
                )
                index = len(calls)
                if mode in ["both-timeout"] or (mode in ["scale-timeout", "first-timeout"] and index == 1):
                    raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                if mode == "both-oserror":
                    raise OSError("controlled process failure")
                if mode == "both-failed" or (mode in ["first-failed", "scale-failed"] and index == 1):
                    return subprocess.CompletedProcess(command, 1, b"", b"controlled failure")
                Path(command[-1]).write_bytes(b"generated-jpeg")
                os.utime(command[-1], (1000, 1000))
                return subprocess.CompletedProcess(command, 0, b"", b"")

            gate = threading.BoundedSemaphore(2)
            if mode == "queue-full":
                gate.acquire()
                gate.acquire()
            with (
                permit_context(client, gate),
                mock.patch.object(subprocess, "run", run),
                mock.patch.object(main.secrets, "token_hex", lambda n: "captured-token"),
            ):
                response = client.get(f"/api/v1/library/7/episodes/11.5/thumbnail?file=2&width={width}")
            row = {
                "status": response.status_code,
                "body": response.content.hex(),
                "headers": {k: v for k, v in response.headers.items() if k in ["cache-control", "content-type"]},
                "trace": trace,
                "cache_files": {p.name: p.read_bytes().hex() for p in sorted(cache.iterdir()) if p.is_file()},
                "legacy_key_input": stamp,
            }

            def normalize(value, *, digest=digest, root=root):
                if isinstance(value, dict):
                    return {normalize(k): normalize(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [normalize(v) for v in value]
                if isinstance(value, str):
                    return (
                        value.replace(digest, "$LEGACY_DIGEST")
                        .replace(str(root), "$ROOT")
                        .replace("." + str(os.getpid()) + ".", ".$PID.")
                    )
                return value

            result[name] = normalize(row)
    return result
