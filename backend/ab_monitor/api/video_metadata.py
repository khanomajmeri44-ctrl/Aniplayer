"""Read the metadata and subtitle catalog for the selected playback source."""
from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..playback.files import PlaybackSourceChanged, checked_media_source_stat
from ..playback.request_timing import playback_stage, playback_trace
from .video_stream import query_source_version

if TYPE_CHECKING:
    from .compatibility_handler import CompatibilityHandler


def read_subtitle_vtt(
    handler: CompatibilityHandler, parsed: urllib.parse.ParseResult,
    identity: tuple[int, int | float, int, str], subtitle_id: str, viewer_style: dict[str, Any] | None,
) -> str:
    bangumi_id, episode, file_index, episode_kind = identity
    arguments = (bangumi_id, episode, file_index, subtitle_id, episode_kind)
    services = handler.services
    version = query_source_version(parsed)
    if version is None:
        try:
            return services.subtitles.subtitle_vtt_payload(*arguments, style_prefs=viewer_style)
        except TypeError:
            return services.subtitles.subtitle_vtt_payload(*arguments)
    selected = services.sources.video_payload(*identity, source_version=version)
    body = services.subtitles.subtitle_vtt_payload(*arguments, style_prefs=viewer_style, selected_video=selected)
    checked_media_source_stat(Path(selected["file"]["path"]), version)
    return body


def serve_metadata(handler: CompatibilityHandler, parsed: urllib.parse.ParseResult, *, subtitles: bool = False) -> None:
    from .compatibility_handler import json_response

    with playback_trace(handler.headers.get("X-Request-ID", "")):
        with playback_stage("auth"):
            user = handler.require_watch_access()
        if not user:
            return
        try:
            identity = handler.video_query_payload(parsed)
            version = query_source_version(parsed)
            services = handler.services
            read = services.subtitles.subtitle_payload if subtitles else services.video_meta
            if version is None:
                payload = read(*identity)
            else:
                with playback_stage("selection"):
                    selected = services.sources.video_payload(*identity, source_version=version)
                payload = read(*identity, selected_video=selected)
                checked_media_source_stat(Path(selected["file"]["path"]), version)
            if not handler.web_auth.is_admin(user):
                if subtitles:
                    payload.pop("video_name", None)
                else:
                    payload["file"] = {
                        key: value for key, value in (payload.get("file") or {}).items()
                        if key not in {"name", "relative"}
                    }
                    payload.pop("files", None)
            json_response(handler, payload)
        except PlaybackSourceChanged as exc:
            json_response(handler, {"ok": False, "error": str(exc)}, status=409)
        except FileNotFoundError as exc:
            json_response(handler, {"ok": False, "error": str(exc)}, status=404)
        except Exception as exc:
            json_response(handler, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
