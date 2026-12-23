#!/usr/bin/env python3
"""Create only missing synthetic fixtures inside this checkout's recovery runtime."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MEDIA = REPO / ".weaknet" / "recovery" / "media" / "Weaknet Test (2026)"


def main() -> None:
    ffmpeg = os.getenv("WEAKNET_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("set WEAKNET_FFMPEG to a macOS ffmpeg with libx264 and libx265")
    MEDIA.mkdir(parents=True, exist_ok=True)
    if MEDIA.resolve() != MEDIA:
        raise SystemExit("synthetic fixture directory must not contain symlinks")
    # EP1: direct H264. EP2/3/4: HEVC compatibility path. EP4 lasts 15min.
    for episode, duration, codec in [(1, 90, "libx264"), (2, 90, "libx265"), (3, 240, "libx265"), (4, 900, "libx265")]:
        target = MEDIA / f"Weaknet Test - {episode:02d}.mp4"
        provenance = target.with_suffix(".fixture.json")
        if target.exists():
            if provenance.is_file():
                with target.open("rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                saved = json.loads(provenance.read_text())
                if saved == {"sha256": digest, "episode": episode, "duration": duration, "codec": codec}:
                    continue
            raise SystemExit(f"existing fixture lacks matching provenance; preserved: {target}")
        command = [ffmpeg, "-n", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", str(duration), "-c:v", codec, "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-b:v", "5M", "-maxrate", "6M", "-bufsize", "10M", "-threads", "2", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart"]
        if codec == "libx265":
            command += ["-x265-params", "pools=2:frame-threads=1:log-level=error"]
        subprocess.run([*command, str(target)], check=True)
        with target.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        provenance.write_text(json.dumps({"sha256": digest, "episode": episode, "duration": duration, "codec": codec}))
        target.with_suffix(".vtt").write_text("WEBVTT\n\n00:00:00.000 --> 00:00:05.000\n第一条字幕\n\n00:00:05.000 --> 00:00:09.000\n第二条字幕\n", encoding="utf-8")
    (MEDIA.parent / "fixtures.json").write_text(json.dumps({"synthetic": True, "repo": str(REPO), "durations": [90, 90, 240, 900]}, indent=2))


if __name__ == "__main__":
    main()
