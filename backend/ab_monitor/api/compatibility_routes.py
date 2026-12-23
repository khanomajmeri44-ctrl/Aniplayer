"""Finite compatibility route registry; unknown paths never reach an executor."""

from __future__ import annotations

import re

# These are the surviving standalone HTTP contracts, after native Web routes.
# Methods that were unsupported still receive the historical method error.
COMPATIBILITY_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")

EXACT_PATHS = (
    "/api/ab/subscribe",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/setup",
    "/api/auth/state",
    "/api/bulk-upload-plan",
    "/api/jobs",
    "/api/mikan/calendar",
    "/api/mikan/refresh",
    "/api/mikan/search",
    "/api/replacement/download",
    "/api/replacement/options",
    "/api/retry-download",
    "/api/settings",
    "/api/settings/subtitle-fonts/upload",
    "/api/settings/test-ai",
    "/api/settings/test-opensubtitles",
    "/api/status",
    "/api/subtitle-fonts/system",
    "/api/subtitles",
    "/api/subtitles/delete",
    "/api/subtitles/opensubtitles",
    "/api/subtitles/upload",
    "/api/subtitles/vtt",
    "/api/transcode/active",
    "/api/transcode/heartbeat",
    "/api/transcode/start",
    "/api/transcode/status",
    "/api/transcode/stop",
    "/api/upload",
    "/api/upload-episode",
    "/api/upload-filename-check",
    "/api/upload-preflight",
    "/api/upload-source",
    "/api/user-follow",
    "/api/users",
    "/api/users/update",
    "/api/video",
    "/api/video/meta",
)

PATTERN_PATHS = (
    "/api/mikan/bangumi/{bangumi_id}",
    "/api/transcode/hls/{asset:path}",
    "/static/{asset:path}",
)


def is_declared_path(path: str) -> bool:
    return (
        path in EXACT_PATHS
        or path.startswith(("/api/transcode/hls/", "/static/"))
        or re.fullmatch(r"/api/mikan/bangumi/\d+", path) is not None
    )
