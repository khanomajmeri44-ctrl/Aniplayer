"""Publish the final rendered subtitle as a privately revalidated response."""
from __future__ import annotations

import hashlib
import math
from typing import TYPE_CHECKING

from ..playback.request_timing import playback_headers_ready
from ..playback.subtitle_rules import adjust_vtt_for_player, subtitle_player_timeline_offset

if TYPE_CHECKING:
    from .compatibility_handler import CompatibilityHandler


def send_subtitle_vtt(
    handler: CompatibilityHandler, body: str, query: dict[str, list[str]], *, include_body: bool,
) -> None:
    def clamped_float(param: str, default: float, low: float, high: float) -> float:
        try:
            value = float(query.get(param, [str(default)])[0] or default)
        except (TypeError, ValueError):
            return default
        return max(low, min(high, value)) if math.isfinite(value) else default

    def optional_clamped_float(param: str, low: float, high: float) -> float | None:
        raw_list = query.get(param)
        if not raw_list or not str(raw_list[0] or "").strip():
            return None
        try:
            value = float(raw_list[0])
        except (TypeError, ValueError):
            return None
        return max(low, min(high, value)) if math.isfinite(value) else None

    offset = clamped_float("offset", 0.0, -5.0, 5.0)
    source_start = clamped_float("source_start", 0.0, 0.0, 86_400.0)
    data = adjust_vtt_for_player(
        body,
        offset=subtitle_player_timeline_offset(offset, source_start),
        line=optional_clamped_float("line", 5.0, 95.0),
        size=optional_clamped_float("size", 55.0, 180.0),
        offset_x=optional_clamped_float("offset_x", -40.0, 40.0),
    ).encode("utf-8")
    etag = f'"{hashlib.sha256(data).hexdigest()}"'
    validators = handler.headers.get("If-None-Match", "").split(",")
    unchanged = any(item.strip().removeprefix("W/") in {etag, "*"} for item in validators)
    status = 304 if unchanged else 200
    handler.send_response(status)
    handler.send_header("Cache-Control", "private, no-cache")
    handler.send_header("ETag", etag)
    if not unchanged:
        handler.send_header("Content-Type", "text/vtt; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
    playback_headers_ready(status)
    handler.end_headers()
    if include_body and not unchanged:
        handler.wfile.write(data)
