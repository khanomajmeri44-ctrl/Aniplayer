#!/usr/bin/env python3
"""Synthetic local HLS and delayed VTT for real Android regression, never acceptance."""

from __future__ import annotations

import argparse
import json
import math
import select
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


@dataclass
class _Run:
    touched: float
    event_start: float | None = None
    started: int = 0
    closed: int = 0
    completed: int = 0


class ProbeRuns:
    """Bound concurrent synthetic sessions, not the lifetime number of devices."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 max_runs: int = 16, idle_seconds: float = 90.0):
        self._clock = clock
        self._max_runs = max_runs
        self._idle = idle_seconds
        self._runs: dict[str, _Run] = {}
        self._lock = threading.Lock()

    def _lookup(self, name: str, *, create: bool) -> _Run | None:
        # Caller holds _lock. Idle budget exceeds the 40s playback fixture
        # and its subtitle retry cycle. Never evict a live run to admit a new one.
        now = self._clock()
        self._runs = {k: v for k, v in self._runs.items() if now - v.touched < self._idle}
        state = self._runs.get(name)
        if state is not None:
            state.touched = now
        elif create and len(self._runs) < self._max_runs:
            self._runs[name] = state = _Run(now)
        return state

    def event_elapsed(self, name: str) -> float | None:
        with self._lock:
            state = self._lookup(name, create=True)
            if state is None:
                return None
            if state.event_start is None:
                state.event_start = state.touched
            return state.touched - state.event_start

    def subtitle(self, name: str) -> tuple[int, _Run] | None:
        with self._lock:
            state = self._lookup(name, create=True)
            if state is None:
                return None
            state.started += 1
            return state.started - 1, state

    def finished(self, state: _Run, *, closed: bool) -> None:
        # Use the handle returned at admission. A delayed response never
        # updates a later request that happens to use the same name.
        with self._lock:
            state.touched = self._clock()
            if closed:
                state.closed += 1
            else:
                state.completed += 1

    def snapshot(self, name: str) -> dict[str, int]:
        with self._lock:
            state = self._lookup(name, create=False)
            if state is None or not state.started:
                return {}
            return {"started": state.started, "closed": state.closed, "completed": state.completed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--port", type=int, default=17995)
    parser.add_argument("--matroska-text", choices=("srt", "ass"),
                        help="Enable SubtitleService extraction for source=matroska requests only")
    args = parser.parse_args()
    root = args.directory.resolve()
    root.mkdir(parents=True, exist_ok=False)
    subprocess.run([
        args.ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=24:duration=40", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=40", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0",
        "-c:a", "aac", "-f", "hls", "-hls_time", "2", "-hls_playlist_type", "vod",
        "-hls_flags", "independent_segments", "-hls_segment_filename", str(root / "segment_%03d.ts"),
        str(root / "vod.m3u8"),
    ], check=True, timeout=60, capture_output=True)
    playlist = (root / "vod.m3u8").read_text()
    lines = playlist.splitlines()
    segments = [(lines[i], lines[i + 1]) for i, line in enumerate(lines) if line.startswith("#EXTINF:")]
    contents = {name: (root / name).read_bytes() for _, name in segments}
    cues = ["WEBVTT", ""]
    for index in range(20):
        cues.extend((f"00:00:{index * 2:02}.000 --> 00:00:{index * 2 + 2:02}.000 line:65% size:60%",
                     f"probe-{index}", ""))
    subtitle_body = ("\n".join(cues) + "\n").encode()
    (root / "embedded.vtt").write_bytes(subtitle_body)
    subprocess.run([
        args.ffmpeg, "-nostdin", "-v", "error", "-i", str(root / "vod.m3u8"),
        "-i", str(root / "embedded.vtt"), "-c", "copy", "-c:s", "mov_text",
        "-metadata:s:s:0", "language=zho", "-disposition:s:0", "default",
        "-movflags", "+faststart", str(root / "embedded.mp4"),
    ], check=True, timeout=60, capture_output=True)
    embedded_body = (root / "embedded.mp4").read_bytes()
    extraction = None
    if args.matroska_text:
        from types import SimpleNamespace

        from ab_monitor.playback.subtitles import SubtitleService
        # SRT has no VTT layout settings; the matching probe explicitly checks
        # time and text without expecting the original synthetic VTT layout.
        srt = root / "input.srt"
        srt.write_text("\n\n".join(
            f"{i + 1}\n00:00:{i * 2:02},000 --> 00:00:{i * 2 + 2:02},000\nmatroska-probe-{i}"
            for i in range(20)) + "\n", encoding="utf-8")
        source = root / "embedded-text.mkv"
        subprocess.run([args.ffmpeg, "-nostdin", "-v", "error", "-i", str(root / "vod.m3u8"),
                        "-i", str(srt), "-map", "0:v", "-map", "0:a", "-map", "1:s",
                        "-c", "copy", "-c:s", args.matroska_text, str(source)],
                       check=True, timeout=60, capture_output=True)
        extraction_lock = threading.Lock()
        owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path=args.ffmpeg), cache=None,
                                ensure_media_file_path=lambda path: path,
                                extraction_lock=lambda key: extraction_lock, timestamp=lambda: "")
        def extract_complete() -> bytes:
            return owner.embedded_subtitle_vtt(source, {"stream_index": 2, "codec": args.matroska_text}).encode()
        extraction = extract_complete
    guard = threading.Lock()
    runs = ProbeRuns()
    trace = root / "requests.jsonl"

    def record(resource: str, **details: object) -> None:
        with guard, trace.open("a") as output:
            output.write(json.dumps(dict(resource=resource, monotonic=time.monotonic(), **details)) + "\n")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:
            pass

        def handle(self) -> None:
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                # Media3 can cancel a connection between keep-alive requests.
                record("client_closed")

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query, keep_blank_values=True)
            body: bytes
            if url.path == "/vod.m3u8":
                body, mime = playlist.encode(), "application/vnd.apple.mpegurl"
                record("manifest_vod")
            elif url.path == "/probe-state":
                run = query.get("run", [""])[0]
                state = runs.snapshot(run)
                body, mime = json.dumps(state).encode(), "application/json"
            elif url.path == "/embedded.mp4":
                body, mime = embedded_body, "video/mp4"
                record("embedded_mp4")
            elif url.path == "/event.m3u8":
                run = query.get("run", [""])[0]
                if not run or len(run) > 80:
                    self.send_error(400)
                    return
                elapsed = runs.event_elapsed(run)
                if elapsed is None:
                    self.send_error(429)
                    return
                count = min(len(segments), 1 + int(elapsed))
                dynamic = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:2",
                           "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT",
                           "#EXT-X-INDEPENDENT-SEGMENTS"]
                for duration, name in segments[:count]:
                    dynamic.extend((duration, name))
                if count == len(segments):
                    dynamic.append("#EXT-X-ENDLIST")
                body, mime = ("\n".join(dynamic) + "\n").encode(), "application/vnd.apple.mpegurl"
                record("manifest_event", count=count)
            elif url.path.lstrip("/") in contents:
                name = url.path.lstrip("/")
                body, mime = contents[name], "video/mp2t"
                record("segment", index=int(name[8:11]))
            elif url.path == "/subtitles/vtt/delayed.vtt":
                auth = query.get("auth", [""])[0]
                if auth == "deny" or (auth == "required" and "fixture=ok" not in self.headers.get("Cookie", "").split("; ")):
                    record("subtitle_denied")
                    self.send_error(401)
                    return
                sources = query.get("source", ["vtt"])
                if len(sources) != 1 or sources[0] not in {"vtt", "matroska"}:
                    self.send_error(400, "Invalid subtitle source")
                    return
                extract = extraction if sources[0] == "matroska" else None
                if sources[0] == "matroska" and extract is None:
                    self.send_error(503, "Matroska extraction is disabled")
                    return
                try:
                    delay = float(query.get("delay", ["4"])[0])
                    if not math.isfinite(delay) or not 0 <= delay <= 15:
                        raise ValueError("Invalid delay")
                except ValueError:
                    self.send_error(400)
                    return
                run = query.get("run", [""])[0]
                if not run or len(run) > 80:
                    self.send_error(400)
                    return
                admission = runs.subtitle(run)
                if admission is None:
                    self.send_error(429)
                    return
                attempt, handle = admission
                record("subtitle_start", delay=delay, source=sources[0])
                # A 12s first response crosses OkHttp's existing 10s read timeout. A retry
                # responds after 1s, reproducing a cold endpoint that has finished its work.
                deadline = time.monotonic() + (1 if attempt and delay > 10 else delay)
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([self.connection], [], [], max(0, min(0.05, deadline - time.monotonic())))
                    if ready:
                        try:
                            closed = self.connection.recv(1, socket.MSG_PEEK) == b""
                        except ConnectionResetError:
                            closed = True
                        if closed:
                            runs.finished(handle, closed=True)
                            record("subtitle_client_closed")
                            return
                        time.sleep(0.01)
                if extract is not None:
                    began = time.monotonic()
                    try:
                        body = extract()
                    except Exception as error:
                        record("subtitle_extraction_failed", error_type=type(error).__name__)
                        self.send_error(500)
                        return
                    record("subtitle_extracted", codec=args.matroska_text,
                           milliseconds=(time.monotonic() - began) * 1000, bytes=len(body))
                else:
                    body = subtitle_body
                mime = "text/vtt"
                record("subtitle_response", delay=delay)
            else:
                self.send_error(404)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                if url.path == "/subtitles/vtt/delayed.vtt":
                    runs.finished(handle, closed=False)
            except (BrokenPipeError, ConnectionResetError):
                record("client_closed")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Synthetic local probe ready on loopback:{args.port}; never production acceptance", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
