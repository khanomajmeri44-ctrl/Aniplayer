"""Start a playback transcode through the compatibility HTTP route."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..playback.files import PlaybackSourceChanged
from ..playback.request_timing import playback_stage, playback_trace

if TYPE_CHECKING:
    from .compatibility_handler import CompatibilityHandler


def start_transcode(handler: CompatibilityHandler) -> None:
    from .compatibility_handler import json_response

    with playback_trace(handler.headers.get("X-Request-ID", "")):
        with playback_stage("auth"):
            allowed = handler.require_watch_access()
        if not allowed:
            return
        try:
            body = handler.read_json_body(max_bytes=4096)
            body.pop("_viewer_subtitle_style", None)
            viewer_style = handler._viewer_subtitle_style()
            if viewer_style:
                body["_viewer_subtitle_style"] = viewer_style
            with playback_stage("transcode_start"):
                payload = handler.services.transcodes.start_transcode_payload(body)
            preparing = payload.get("status") in {"running", "queued"} and not payload.get("ready")
            json_response(handler, payload, status=202 if preparing else 200)
        except PlaybackSourceChanged as exc:
            json_response(handler, {"ok": False, "error": str(exc)}, status=409)
        except Exception as exc:
            json_response(handler, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
