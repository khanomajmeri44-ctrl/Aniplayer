"""HTTP allowlist for passwordless guest sessions.

Guests may browse the library, watch episodes and persist their own
device-scoped watch progress. Everything else — account data, watch rooms,
download actions, danmaku sending and settings writes — is outside their role.
The allowlist is shared by the FastAPI layer and the compatibility playback
server so both transports enforce the same boundary.
"""

from __future__ import annotations

import re

GUEST_FORBIDDEN_DETAIL = "访客仅可浏览片库和观看视频"

_GET_EXACT = frozenset({
    "/api/auth/state",
    "/api/v1/auth/state",
    "/api/v1/auth/guest",
    "/api/v1/catalog",
    "/api/v1/preferences",
    "/api/v1/watch-progress",
    "/api/v1/watch-progress/item",
    "/api/v1/media/image",
    "/api/v1/danmaku",
    "/api/v1/danmaku/fonts",
    "/api/v1/danmaku/danmu/status",
    "/api/v1/acoustic/episode",
    "/api/video",
    "/api/video/meta",
    "/api/subtitles",
    "/api/subtitles/vtt",
    "/api/subtitle-fonts/system",
    "/api/transcode/status",
    "/api/transcode/active",
})

_GET_PATTERNS = (
    re.compile(r"^/api/v1/library/\d+/extras(?:/[a-f0-9]{64})?$"),
    re.compile(r"^/api/v1/library/\d+/episodes$"),
    re.compile(r"^/api/v1/library/\d+/episodes/[^/]+/thumbnail$"),
    re.compile(r"^/api/v1/library/\d+/(?:cast|staff)$"),
    re.compile(r"^/api/v1/people/\d+/works$"),
)

_POST_EXACT = frozenset({
    "/api/auth/logout",
    "/api/transcode/start",
    "/api/transcode/stop",
    "/api/transcode/heartbeat",
})

_PUT_EXACT = frozenset({
    "/api/v1/watch-progress",
})


def guest_request_allowed(method: str, path: str) -> bool:
    normalized = method.upper()
    if normalized == "HEAD":
        normalized = "GET"
    if normalized == "GET":
        if path in _GET_EXACT or path.startswith("/api/transcode/hls/"):
            return True
        return any(pattern.match(path) for pattern in _GET_PATTERNS)
    if normalized == "POST":
        return path in _POST_EXACT
    if normalized == "PUT":
        return path in _PUT_EXACT
    return False
