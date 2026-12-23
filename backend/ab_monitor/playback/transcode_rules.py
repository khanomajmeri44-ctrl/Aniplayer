"""Pure encode, seek and public HLS-name policies; no process or filesystem I/O."""
from __future__ import annotations

import math
import re
import urllib.parse
from pathlib import Path
from typing import Any

TRANSCODE_ENCODE_POLICY_VERSION = "v2"


TRANSCODE_PROFILES: dict[str, dict[str, Any]] = {
    "p360": {
        "id": "p360",
        "height": 360,
        "video_kbps": 450,
        "maxrate_kbps": 600,
        "bufsize_kbits": 1200,
        "audio_kbps": 64,
        "label": "360P",
    },
    "p480": {
        "id": "p480",
        "height": 480,
        "video_kbps": 800,
        "maxrate_kbps": 1000,
        "bufsize_kbits": 2000,
        "audio_kbps": 96,
        "label": "480P",
    },
    "p720": {
        "id": "p720",
        "height": 720,
        "video_kbps": 1500,
        "maxrate_kbps": 1900,
        "bufsize_kbits": 3800,
        "audio_kbps": 96,
        "label": "720P",
    },
    "p1080": {
        "id": "p1080",
        "height": 1080,
        "video_kbps": 3000,
        "maxrate_kbps": 3800,
        "bufsize_kbits": 7600,
        "audio_kbps": 128,
        "label": "1080P",
    },
}


TRANSCODE_PROFILE_ORDER = ["p360", "p480", "p720", "p1080"]


def source_height_variant_tiers(source_height: int | None) -> list[dict[str, Any]]:
    """Bounded two-tier HLS ladder from the probed source height."""
    height = int(source_height or 0)
    if not 2 <= height <= 2160:
        return []
    height = height // 2 * 2
    template = next(TRANSCODE_PROFILES[key] for key in TRANSCODE_PROFILE_ORDER
                    if TRANSCODE_PROFILES[key]["height"] >= min(height, 1080))
    scale = max(1.0, (height / 1080) ** 2)
    upper = {**template, "height": height, "label": f"{height}P"}
    for key in ("video_kbps", "maxrate_kbps", "bufsize_kbits"):
        upper[key] = round(template[key] * scale)
    if height > 1080:
        lower = TRANSCODE_PROFILES["p1080"]
    elif height > 720:
        lower = TRANSCODE_PROFILES["p720"]
    elif height == 720:
        lower = TRANSCODE_PROFILES["p480"]
    else:
        lower = {**upper, "id": "source-low"}
        for key in ("video_kbps", "maxrate_kbps", "bufsize_kbits"):
            lower[key] = round(upper[key] * 0.55)
    return [upper, lower]


def probed_source_height_tiers(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    # An empty codec can also come from an old cache backfill after a failed
    # probe. Only create video-only variants for a positively identified silent source.
    if not metadata.get("width") or not (metadata.get("audio_codec") or metadata.get("has_audio") is False):
        return []
    return source_height_variant_tiers(int(metadata.get("height") or 0))


def transcode_profile_ladder(source_height: int | None = None) -> list[dict[str, Any]]:
    """Public description of the ladder, optionally capped at the source."""
    ladder: list[dict[str, Any]] = []
    for profile_id in TRANSCODE_PROFILE_ORDER:
        profile = TRANSCODE_PROFILES[profile_id]
        if source_height and source_height > 0 and profile["height"] > source_height:
            continue
        ladder.append(
            {
                "id": profile["id"],
                "height": profile["height"],
                "label": profile["label"],
                "video_kbps": profile["video_kbps"],
                "audio_kbps": profile["audio_kbps"],
            }
        )
    return ladder


def resolve_transcode_profile(
    profile_value: Any,
    source_height: int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Whitelist-resolve a requested profile id.

    Returns ``(profile, kind)`` where ``kind`` is ``"profile"`` for a known
    id, ``"auto"`` for the adaptive ladder request, or ``"legacy"`` when the
    caller only supplied a raw quality height (unchanged behavior).
    Unknown ids fall back to the legacy path instead of trusting arbitrary
    FFmpeg parameters from clients.
    """
    raw = str(profile_value or "").strip().lower()
    if raw == "auto":
        return None, "auto"
    if raw in TRANSCODE_PROFILES:
        return TRANSCODE_PROFILES[raw], "profile"
    return None, "legacy"


def profile_for_height(height: int | None) -> dict[str, Any] | None:
    """Closest ladder tier at or below ``height`` (no upscaling promises)."""
    target = int(height or 0)
    if target <= 0:
        return None
    for profile_id in reversed(TRANSCODE_PROFILE_ORDER):
        profile = TRANSCODE_PROFILES[profile_id]
        if profile["height"] <= target:
            return profile
    return TRANSCODE_PROFILES[TRANSCODE_PROFILE_ORDER[0]]


def transcode_multi_variant_tiers(source_height: int | None) -> list[dict[str, Any]]:
    """Two aligned tiers for the multi-variant ABR pilot, or [] to opt out.

    Only sources tall enough for a meaningful ladder get one; the pilot keeps
    to two encodes (including 360p for sub-megabit links) because the default server capacity is two realtime
    transcode slots, and one ffmpeg process here counts as one of them.
    """
    height = int(source_height or 0)
    if height >= 720:
        return [TRANSCODE_PROFILES["p720"], TRANSCODE_PROFILES["p360"]]
    if height >= 480:
        return [TRANSCODE_PROFILES["p480"], TRANSCODE_PROFILES["p360"]]
    return []


def transcode_variant_prefix(
    target_height: int,
    profile: dict[str, Any] | None,
    profile_kind: str,
    multi_variant_tiers: list[dict[str, Any]],
) -> list[str]:
    """Cache-key prefix naming the encode tier.

    Constrained-tier requests embed the profile id plus the encode policy
    version so a policy bump never reuses stale high-bitrate cache. The
    legacy CRF path keeps its original naming, preserving existing caches.
    """
    parts: list[str] = []
    if multi_variant_tiers:
        parts.append("auto")
        parts.extend(f"t{tier['height']}" for tier in multi_variant_tiers)
        parts.append(f"enc{TRANSCODE_ENCODE_POLICY_VERSION}")
        return parts
    parts.append(f"h{target_height}")
    if profile is not None and profile_kind != "legacy":
        parts.append(f"prof{profile['id']}")
        parts.append(f"enc{TRANSCODE_ENCODE_POLICY_VERSION}")
    return parts


INCOMPATIBLE_AUDIO_CODECS = {
    "ac3",
    "ac-3",
    "eac3",
    "e-ac-3",
    "dts",
    "dca",
    "dtshd",
    "truehd",
    "mlp",
    "pcm_bluray",
    "pcm_dvd",
}


def video_requires_compat_transcode(codec_name: Any, pixel_format: Any, audio_codec: Any = None) -> bool:
    codec = str(codec_name or "").strip().lower()
    pix_fmt = str(pixel_format or "").strip().lower()
    if codec in {"hevc", "h265"}:
        return True
    if codec in {"h264", "avc", "avc1"} and any(token in pix_fmt for token in ("10le", "12le", "p10", "p12")):
        return True
    audio = str(audio_codec or "").strip().lower()
    return bool(audio) and audio in INCOMPATIBLE_AUDIO_CODECS


def normalize_transcode_height(value: Any, source_height: int | None = None) -> int:
    raw = str(value or "").strip().lower()
    if raw in {"", "auto", "default"}:
        fallback = min(int(source_height or 720), 720) if source_height else 720
        return max(1, fallback)
    if raw in {"source", "origin", "original"}:
        return max(1, int(source_height or 720))
    if raw == "4k":
        target = 2160
    elif raw == "2k":
        target = 1440
    else:
        match = re.search(r"\d+", raw)
        target = 720 if not match else int(match.group(0))
    if source_height and source_height > 0:
        target = min(target, int(source_height))
    return max(1, min(target, 2160))


def normalize_transcode_start(value: Any, duration: float | None = None) -> float:
    try:
        start = float(value or 0)
    except (TypeError, ValueError):
        start = 0.0
    if not math.isfinite(start) or start < 0:
        start = 0.0
    if duration and duration > 0:
        start = min(start, max(0.0, float(duration) - 4.0))
    return round(start, 3)


def quantize_transcode_start(start_time: float, segment_seconds: int) -> float:
    if start_time <= 0.5:
        return 0.0
    segment = max(1, int(segment_seconds or 1))
    # Nearby seek and watch-room recovery requests should reuse the same HLS
    # variant instead of creating one ffmpeg process for every fractional time.
    return round(math.floor(start_time / segment) * segment, 3)


def safe_hls_name(name: str) -> str:
    decoded = urllib.parse.unquote(name or "")
    if "/" in decoded or "\\" in decoded or "\x00" in decoded:
        raise ValueError("HLS 文件名无效")
    value = Path(decoded).name
    if value != decoded:
        raise ValueError("HLS 文件名无效")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("HLS 文件名无效")
    # status.json/ffmpeg.log 只在服务端使用(会回显源文件绝对路径), 不对
    # HTTP 暴露 (VULN-034); 客户端只需要播放列表与分片。
    if not value.endswith((".m3u8", ".ts", ".m4s", ".mp4")):
        raise ValueError("HLS 文件类型无效")
    return value
