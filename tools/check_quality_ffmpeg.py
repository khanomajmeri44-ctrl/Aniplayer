#!/usr/bin/env python3
"""Read-only quality FFmpeg diagnostic for Web and Worker containers.

Usage:
  python tools/check_quality_ffmpeg.py [--ffmpeg PATH] [--ffprobe PATH]

Prints version, binary SHA-256 and the exact XPSNR probe result as JSON.
Exit 0 only when the version is FFmpeg 7.1.5 and the probe succeeds.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__" and (Path(__file__).resolve().parents[1] / "backend/ab_monitor").is_dir():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ab_monitor.playback.quality_probe import probe_command, probe_passed


def _detail(value: bytes) -> str:
    return value.decode('utf-8', errors='replace').strip()[:500]


def probe(ffmpeg: str, ffprobe: str) -> dict[str, object]:
    ffmpeg_path = Path(ffmpeg) if Path(ffmpeg).is_absolute() else Path(shutil.which(ffmpeg) or '')
    ffprobe_path = Path(ffprobe) if Path(ffprobe).is_absolute() else Path(shutil.which(ffprobe) or '')
    version = subprocess.run([str(ffmpeg_path), '-version'], capture_output=True, timeout=20)
    probe_result = subprocess.run(probe_command(str(ffmpeg_path)), capture_output=True, timeout=20)
    ffprobe_version = subprocess.run([str(ffprobe_path), '-version'], capture_output=True, timeout=20)
    stderr = probe_result.stdout + probe_result.stderr
    digest = hashlib.sha256(ffmpeg_path.read_bytes()).hexdigest() if ffmpeg_path.is_file() else ''
    ok = (version.returncode == 0 and version.stdout.startswith(b'ffmpeg version 7.1.5')
          and ffprobe_version.returncode == 0 and ffprobe_version.stdout.startswith(b'ffprobe version 7.1.5')
          and probe_passed(probe_result.returncode, stderr))
    return {
        'ok': ok,
        'ffmpeg': str(ffmpeg_path),
        'ffmpeg_version': _detail(version.stdout),
        'ffmpeg_version_rc': version.returncode,
        'ffmpeg_sha256': digest,
        'ffprobe': str(ffprobe_path),
        'ffprobe_version': _detail(ffprobe_version.stdout),
        'ffprobe_version_rc': ffprobe_version.returncode,
        'xpsnr_rc': probe_result.returncode,
        'xpsnr_output': _detail(stderr[-500:]),
        'xpsnr_stdout': _detail(probe_result.stdout),
        'xpsnr_stderr': _detail(probe_result.stderr),
    }


def main() -> int:
    default_ffmpeg = (os.environ.get('AB_MONITOR_QUALITY_FFMPEG')
                      or os.environ.get('AB_MONITOR_FFMPEG') or 'ffmpeg')
    default_ffprobe = (os.environ.get('AB_MONITOR_QUALITY_FFPROBE')
                       or os.environ.get('AB_MONITOR_FFPROBE') or 'ffprobe')
    parser = argparse.ArgumentParser()
    parser.add_argument('--ffmpeg', default=default_ffmpeg)
    parser.add_argument('--ffprobe', default=default_ffprobe)
    args = parser.parse_args()
    try:
        result = probe(args.ffmpeg, args.ffprobe)
    except (OSError, subprocess.SubprocessError) as error:
        result = {'ok': False, 'error': f'{type(error).__name__}: {error}'}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
