"""Shared process lifetime and bounded pipe reads for streaming acoustic analysis."""
from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO, Literal


def _drain_tail(stream: BinaryIO, tail: bytearray) -> None:
    with contextlib.suppress(OSError, ValueError):
        while chunk := stream.read(8192):
            tail.extend(chunk)
            del tail[:-8192]


@contextlib.contextmanager
def pcm_stream(
    ffmpeg_path: str, path: Path, *, sample_rate: int, pcm_format: Literal["s16le", "f32le"],
    low_priority: bool, timeout: float, stop_event: Any = None,
    clip: tuple[float, int] | None = None,
) -> Iterator[Callable[[int], bytes]]:
    """Yield a reader of whole mono samples. A failed pass cannot publish partial results."""
    width = 2 if pcm_format == "s16le" else 4
    cmd = ["nice", "-n", "15"] if low_priority and os.name == "posix" else []
    cmd.extend([ffmpeg_path, "-nostdin", "-v", "error", "-threads", "1"])
    if clip is not None:
        cmd.extend(["-ss", f"{max(0.0, clip[0]):.3f}", "-t", str(clip[1])])
    cmd.extend([
        "-i", str(path),
        "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(sample_rate),
        "-f", pcm_format, "-acodec", f"pcm_{pcm_format}", "pipe:1",
    ])
    deadline = time.monotonic() + timeout
    finished = threading.Event()
    tail = bytearray()

    def check() -> None:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("acoustic scan canceled")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"ffmpeg audio decode timed out after {timeout:g}s")

    check()
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        output = proc.stdout
        assert output is not None and proc.stderr is not None
        received = False

        def terminate() -> None:
            with contextlib.suppress(OSError):
                proc.kill()

        def watch() -> None:
            # Covers blocked reads and decoders that close stdout but never exit.
            # A buffered read delivers exactly the requested bytes unless at EOF.
            while not finished.wait(max(0.0, min(0.1, deadline - time.monotonic()))):
                try:
                    check()
                except (InterruptedError, TimeoutError):
                    terminate()
                    return

        def read(samples: int) -> bytes:
            nonlocal received
            if samples <= 0:
                raise ValueError("positive sample count required")
            check()
            data = output.read(samples * width)
            check()
            if len(data) % width:
                raise RuntimeError("ffmpeg returned an incomplete PCM sample")
            if data:
                received = True
            return data

        drain = threading.Thread(target=_drain_tail, args=(proc.stderr, tail), name="acoustic-ffmpeg-stderr", daemon=True)
        guard = threading.Thread(target=watch, name="acoustic-ffmpeg-deadline", daemon=True)
        try:
            drain.start()
            guard.start()
            yield read
            status = proc.wait()
            check()
            drain.join()
            if status or not received:
                detail = tail.decode("utf-8", "replace").strip()[:200]
                raise RuntimeError(f"ffmpeg audio decode failed: {detail or status}")
        finally:
            finished.set()
            if proc.poll() is None:
                terminate()
                proc.wait()
            for thread in (guard, drain):
                if thread.ident is not None:
                    thread.join()
