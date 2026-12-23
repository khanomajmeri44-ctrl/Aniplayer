"""Encode a synthetic sample and inspect its streams without accessing the media library."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path


def run(program: str, *args: str) -> bytes:
    command = [os.environ.get(f"AB_MONITOR_{program.upper()}", program), "-v", "error", *args]
    try:
        return subprocess.run(command, capture_output=True, timeout=25, check=True).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"{program} check failed ({type(exc).__name__}). Check your FFmpeg installation.") from None


def verify() -> None:
    with tempfile.TemporaryDirectory(prefix="media-check-") as folder:
        sample = str(Path(folder) / "first episode.mp4")
        run("ffmpeg", "-nostdin", "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=1:r=12",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264",
            "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", sample)
        info = json.loads(run("ffprobe", "-show_entries", "stream=codec_name:format=duration",
                              "-of", "json", sample))
        codecs = {s.get("codec_name") for s in info.get("streams", [])}
        if codecs != {"h264", "aac"} or float(info["format"]["duration"]) < 0.9:
            raise SystemExit("ffprobe could not verify both sample streams and duration.")
        print("FFmpeg and ffprobe passed: h264 + aac")


if __name__ == "__main__":
    verify()
