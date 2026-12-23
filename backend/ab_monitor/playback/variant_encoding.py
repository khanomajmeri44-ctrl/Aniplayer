"""FFmpeg output options for bounded, unmeasured adaptive HLS ladders."""

from __future__ import annotations

from typing import Any

# Each output previously applied some options to absolute stream numbers.
# Keep existing sessions readable, but don't resume that packet layout.
VARIANT_LAYOUT = "aligned-av-v1"


def variant_encoding_options(
    index: int, tier: dict[str, Any], *, audio: bool, preset: str, threads: int,
    segment_seconds: int, source_height_adaptive: bool,
) -> list[str]:
    """Address streams by type even when video and audio maps alternate."""
    gop = str(max(24, segment_seconds * 24))
    video = {
        "c": "libx264", "preset": preset, "tune": "zerolatency",
        "b": f"{tier['video_kbps']}k", "maxrate": f"{tier['maxrate_kbps']}k",
        "bufsize": f"{tier['bufsize_kbits']}k", "pix_fmt": "yuv420p", "profile": "main",
        "g": gop, "keyint_min": gop, "sc_threshold": "0",
        "force_key_frames": f"expr:gte(t,n_forced*{segment_seconds})",
        "x264-params": f"threads={threads}",
    }
    if not source_height_adaptive:
        video["level"] = "4.1"
    options = [arg for name, value in video.items() for arg in (f"-{name}:v:{index}", value)]
    if audio:
        sound = {
            "c": "aac", "b": f"{tier['audio_kbps']}k", "ac": "2", "ar": "48000",
            "filter": "aresample=async=1:first_pts=0",
        }
        options.extend(arg for name, value in sound.items() for arg in (f"-{name}:a:{index}", value))
    return options
