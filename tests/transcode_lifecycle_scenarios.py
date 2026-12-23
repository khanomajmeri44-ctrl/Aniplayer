"""Controlled native side effects for actual original/new lifecycle observations."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

ORIGINAL_CORE_SHA256 = "ac8ee0f875d3a426890cfe1d7955e1267a0496a2a8fbd57c0007d9fe49fa2a77"

CASES = [
    ("legacy_default", {}),
    ("legacy_360", {"quality_height": 360}),
    ("legacy_720", {"quality_height": 720}),
    ("profile_360", {"profile_id": "p360"}),
    ("profile_480", {"profile_id": "p480"}),
    ("profile_720", {"profile_id": "p720"}),
    ("profile_1080", {"profile_id": "p1080"}),
    ("unknown_profile", {"profile_id": "untrusted-custom"}),
    ("auto_single", {"profile_id": "auto"}),
    ("auto_multi", {"profile_id": "auto", "_multi": True}),
    ("auto_short_source", {"profile_id": "auto", "_multi": True, "_height": 360}),
    ("seek_small", {"start_time": 0.2}),
    ("seek_bucket", {"start_time": 21.75}),
    ("seek_end", {"seek_time": 99999}),
    ("readrate", {"_readrate": 1.5, "offset": 60}),
    ("external_ass", {"subtitle_id": "external-ass"}),
    ("external_srt", {"subtitle_id": "external-srt"}),
    ("embedded_ass", {"subtitle_id": "embedded-ass"}),
    ("image_subtitle", {"subtitle_id": "image", "subtitle_stream": 2}),
    ("text_stream_rejected", {"subtitle_stream": 3}),
    ("invalid_stream", {"subtitle_stream": "oops"}),
    ("slot_full", {"_busy": True}),
    ("ready_cache", {"_second": "ready"}),
    ("cover_seek", {"_second": "seek"}),
    ("stop_owned", {"_second": "stop"}),
    ("stop_ready", {"_second": "ready-stop"}),
    ("invalid_key", {"_invalid_key": True}),
]


def observe(root: Path, *, original: bool) -> dict[str, Any]:
    from ab_monitor.playback import transcode_store
    from ab_monitor.playback import transcoding as modern
    from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle

    base = root.resolve()
    base.mkdir(parents=True, exist_ok=True)
    core = None
    if original:
        source = Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py"
        assert hashlib.sha256(source.read_bytes()).hexdigest() == ORIGINAL_CORE_SHA256
        spec = importlib.util.spec_from_file_location("transcode_original_observation", source)
        core = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = core
        spec.loader.exec_module(core)
        assert Path(core.__file__).resolve() == source
    observations = {}
    native_start = threading.Thread.start

    def no_watcher(thread):
        if not thread.name.startswith("ab-hls-"):
            return native_start(thread)

    threading.Thread.start = no_watcher
    original_popen = modern.subprocess.Popen
    original_now = modern.now_iso
    original_getpgid, original_killpg, original_kill = os.getpgid, os.killpg, os.kill
    original_priority = getattr(os, "setpriority", None)
    try:
        for case, raw in CASES:
            observations[case] = _observe_case(
                base, case, raw, core, modern, transcode_store, TranscodeProcessHandle, original, original_priority
            )
    finally:
        threading.Thread.start = native_start
        modern.subprocess.Popen = original_popen
        modern.now_iso = original_now
        os.getpgid, os.killpg, os.kill = original_getpgid, original_killpg, original_kill
        if original_priority is not None:
            os.setpriority = original_priority
    return observations


def _observe_case(base, case, raw, core, modern, transcode_store, TranscodeProcessHandle, original, original_priority):
    work = base / case
    work.mkdir()
    media = work / "Demo.mkv"
    media.write_bytes(b"preserved input bytes")
    os.utime(media, ns=(1700000000000000000, 1700000000000000000))
    subtitle_ass, subtitle_srt = work / "subtitle.ass", work / "subtitle.srt"
    for subtitle in (subtitle_ass, subtitle_srt):
        subtitle.write_bytes(b"controlled subtitle")
        os.utime(subtitle, ns=(1700000000000000000, 1700000000000000000))
    settings = modern.TranscodeConfiguration(
        transcode_dir=work / "cache",
        static_dir=work / "static",
        ffmpeg_path="/usr/bin/ffmpeg",
        transcode_max_active=1,
        transcode_segment_seconds=4,
        transcode_preset="veryfast",
        transcode_threads=2,
        transcode_readrate=float(raw.get("_readrate") or 0),
        transcode_multi_variant=bool(raw.get("_multi")),
    )
    events, commands, writes, requested = [], [], [], []
    holder = []

    class Process:
        pid = 424242

        def __init__(self, command, **kwargs):
            commands.append(list(command))
            self.done = False
            holder.append(self)
            directory = Path(command[-1]).parent
            directory.mkdir(parents=True, exist_ok=True)
            if "%v" in command[-1]:
                names = re.findall(r"name:(\w+)", command[command.index("-var_stream_map") + 1])
                master = ["#EXTM3U"]
                for name in names:
                    segment = f"seg_{name}_00000.ts"
                    (directory / segment).write_bytes(b"synthetic segment observation")
                    (directory / f"stream_{name}.m3u8").write_text(
                        f"#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:12.000,\n{segment}\n#EXT-X-ENDLIST\n"
                    )
                    master.extend(["#EXT-X-STREAM-INF:BANDWIDTH=1000", f"stream_{name}.m3u8"])
                (directory / "index.m3u8").write_text("\n".join(master) + "\n")
            else:
                (directory / "seg_00000.ts").write_bytes(b"synthetic segment observation")
                Path(command[-1]).write_text(
                    "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:12.000,\nseg_00000.ts\n#EXT-X-ENDLIST\n"
                )
            (directory / "ffmpeg.log").touch()

        def poll(self):
            return 0 if self.done else None

        def wait(self, timeout=None):
            events.append(["wait", timeout])
            self.done = True
            return 0

        def terminate(self):
            events.append("TERM")
            self.done = True

        def kill(self):
            events.append("KILL")
            self.done = True

    def getpgid(pid):
        assert pid == 424242
        return pid

    def killpg(pid, sig):
        assert pid == 424242
        holder[-1].terminate()

    def kill(pid, sig):
        assert pid == 424242 and sig == 0
        if holder[-1].done:
            raise ProcessLookupError("controlled completed child")

    def priority(kind, pid, value):
        assert pid == 424242

    os.getpgid, os.killpg = getpgid, killpg
    os.kill = kill
    if original_priority is not None:
        os.setpriority = priority
    modern.subprocess.Popen = Process
    modern.now_iso = lambda: "2026-10-07T00:00:00+00:00"

    def video(*args):
        # modern 解析器新增尾随 episode_kind 参数(缺省 tv): 与旧核心对拍时
        # 归一化掉, 不参与命令/副作用形状比较。
        requested.append(list(args[:3]))
        return {"file": {"path": media, "name": media.name, "size": media.stat().st_size}}

    def subtitle(*args):
        # resolve_subtitle 签名 (b, e, f, identifier, episode_kind): identifier 按位取,
        # 不受 modern 新增尾随 kind 影响(旧核心 4 参调用同样落在 args[3])。
        identifier = args[3]
        if identifier == "embedded-ass":
            return "stream", 2, "ass"
        if identifier == "image":
            return "stream", 2, "hdmv_pgs_subtitle"
        return (
            "file",
            subtitle_ass if identifier == "external-ass" else subtitle_srt,
            "ass" if identifier == "external-ass" else "srt",
        )

    def streams(path):
        return [
            {"stream_index": 2, "codec": "hdmv_pgs_subtitle"},
            {"stream_index": 3, "codec": "srt"},
        ]

    def metadata(path):
        return {"width": 1920, "height": int(raw.get("_height") or 1080)}

    if original:
        core.now_iso = modern.now_iso
        service = core.Monitor.__new__(core.Monitor)
        service.settings = settings
        service.transcode_lock = threading.RLock()
        service.transcode_processes = {}
        service.transcode_sessions = transcode_store.TranscodeSessionStore(
            directory=lambda: settings.transcode_dir,
            records=service.transcode_processes,
            lock=service.transcode_lock,
        )
        service.video_payload = video
        service.video_metadata = metadata
        service.video_duration_seconds = lambda path: 1440.0
        service.resolve_subtitle_for_transcode = subtitle
        service.embedded_subtitle_streams = streams
        service.ensure_subtitle_font_bundle = lambda path: work / "bundle"
        if raw.get("_busy"):
            service.collect_active_transcode_keys_locked = lambda: {"busy"}
    else:

        class Control:
            def __init__(self):
                self.handles = {}

            def spawn(self, key, command, **kwargs):
                p = Process(command)
                h = TranscodeProcessHandle(key, "test-generation", p.pid)
                self.handles[id(h)] = (h, p)
                return h

            def poll(self, h):
                return self.handles[id(h)][1].poll()

            def wait(self, h, *, timeout):
                return self.handles[id(h)][1].wait(timeout)

            def stop(self, h, **kwargs):
                p = self.handles[id(h)][1]
                if p.poll() is not None:
                    return False
                p.terminate()
                p.wait(3)
                return True

            def active_handles(self):
                return tuple(h for h, p in self.handles.values() if p.poll() is None)

        inputs = modern.TranscodeInputs(
            video=video,
            metadata=metadata,
            duration=lambda path: 1440.0,
            resolve_subtitle=subtitle,
            subtitle_streams=streams,
            font_bundle=lambda path: work / "bundle",
        )
        service = modern.TranscodeService(configuration=lambda: settings, inputs=inputs, processes=Control())
        if raw.get("_busy"):
            service.sessions.active_keys = lambda: {"busy"}
    write = service.write_transcode_status

    def record(key, value):
        writes.append(copy.deepcopy(value))
        return write(key, value)

    service.write_transcode_status = record
    payload = {
        "bangumi_id": 7,
        "episode": 1,
        "file": 0,
        **{k: v for k, v in raw.items() if not k.startswith("_")},
    }
    error = None
    result = None
    initial = None
    try:
        if raw.get("_invalid_key"):
            result = service.stop_transcode_payload({"key": "../invalid"})
        else:
            result = service.start_transcode_payload(payload)
            if raw.get("_second"):
                initial = copy.deepcopy(result)
                key = result["key"]
                if raw["_second"] in {"ready", "ready-stop"}:
                    holder[-1].done = True
                if raw["_second"] == "ready":
                    result = service.start_transcode_payload(payload)
                elif raw["_second"] == "seek":
                    result = service.start_transcode_payload({**payload, "start_time": 5.0})
                else:
                    result = service.stop_transcode_payload({"key": key, "stop_reason": "controlled close"})
    except Exception as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
    keys = list(dict.fromkeys(str(value["key"]) for value in writes if value.get("key")))
    if result and result.get("key") and result["key"] not in keys:
        keys.append(result["key"])
    generations = list(dict.fromkeys(value["_hls_generation"] for value in writes if "_hls_generation" in value))

    def normalize(value):
        if isinstance(value, Path):
            value = str(value)
        if isinstance(value, str):
            value = value.replace(str(base), "ROOT")
            for index, key in enumerate(keys):
                value = value.replace(key, "KEY" if index == 0 else f"KEY{index + 1}")
            for index, generation in enumerate(generations, 1):
                value = value.replace(generation, f"$HLS_GENERATION_{index}")
            return value
        if isinstance(value, dict):
            result = {k: normalize(v) for k, v in value.items()}
            for item in result.get("_input_subtitles", []):
                assert len(item["version"]) == 5
                item["version"] = "$SUBTITLE_FILE_VERSION"
            return result
        if isinstance(value, (list, tuple)):
            return [normalize(v) for v in value]
        return value

    files = {}
    if settings.transcode_dir.exists():
        for path in sorted(settings.transcode_dir.rglob("*")):
            if path.is_file() and not path.name.startswith("."):
                content = path.read_text(errors="replace")
                if path.name == "status.json":
                    status = json.loads(content)
                    if "_input_subtitles" in status:
                        content = json.dumps(normalize(status), ensure_ascii=False, indent=2)
                files[normalize(str(path.relative_to(settings.transcode_dir)))] = normalize(content)
    return normalize(
        {
            "requested": requested,
            "commands": commands,
            "writes": writes,
            "initial": initial,
            "result": result,
            "error": error,
            "events": events,
            "files": files,
            "source_sha256": hashlib.sha256(media.read_bytes()).hexdigest(),
        }
    )
