"""Shared, media-free XPSNR capability check and metric evidence parser."""
from __future__ import annotations

import math
import re


def parse_xpsnr(log: bytes) -> float:
    rows = re.findall(rb'XPSNR\s+y:\s*([^\s]+)', log)
    if len(rows) != 1:
        raise ValueError('missing or ambiguous XPSNR evidence')
    try:
        value = float(rows[0])
    except ValueError as error:
        raise ValueError('malformed XPSNR evidence') from error
    if not math.isfinite(value) or value <= 0:
        raise ValueError('nonfinite or invalid XPSNR evidence')
    return value


def probe_command(ffmpeg: str) -> list[str]:
    # Tiny frames can trigger SIGFPE in the 7.1.5 XPSNR block grid. Identical
    # inputs also give infinite scores and cannot prove finite measurements.
    # One pattern, split into two aligned clips, with a small luma perturbation.
    return [
        ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-v", "info",
        "-filter_complex_threads", "1",
        "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=0.3",
        "-lavfi", "[0:v]split=2[ref][target];[target]lutyuv=y=val+2[dist];[dist][ref]xpsnr=shortest=1",
        "-an", "-f", "null", "-",
    ]


def probe_passed(returncode: int, log: bytes) -> bool:
    if returncode != 0 or any(marker in log.lower() for marker in (
        b"unknown filter", b"no such filter", b"error opening filters", b"failed to configure",
    )):
        return False
    try:
        parse_xpsnr(log)
    except ValueError:
        return False
    return True
