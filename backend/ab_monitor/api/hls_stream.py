"""Serve a stable snapshot of one published HLS artifact."""
from __future__ import annotations

import os
import re
import urllib.parse
from stat import S_ISREG
from typing import TYPE_CHECKING

from ..playback.request_timing import playback_headers_ready
from ..playback.rules import media_cache_key
from ..playback.transcode_input import (
    TranscodeInputChanged,
    TranscodeInputUnavailable,
    checked_transcode_input,
)
from ..playback.transcode_rules import safe_hls_name
from .video_stream import _open_regular

if TYPE_CHECKING:
    from .compatibility_handler import CompatibilityHandler

_PREFIX = "/api/transcode/hls/"
_PLAYLIST = ".m3u8"
_MEDIA_TYPES = {
    _PLAYLIST: "application/vnd.apple.mpegurl",
    ".ts": "video/mp2t",
    ".m4s": "video/iso.segment",
    ".mp4": "video/mp4",
}
_GENERATION = re.compile(r"[0-9a-f]{32}")
_URI_ATTRIBUTE = re.compile(r'(?P<prefix>[:,])URI="(?P<uri>[^"\r\n]+)"')


class _ArtifactChanged(OSError):
    pass


class _GenerationChanged(Exception):
    pass


def _bind_playlist(data: bytes, generation: str) -> bytes:
    def bind(uri: str) -> str:
        return f"{safe_hls_name(uri)}?generation={generation}"

    lines = []
    for line in data.decode("utf-8").splitlines(keepends=True):
        uri = line.strip()
        if uri.startswith("#EXT-"):
            line = _URI_ATTRIBUTE.sub(lambda match: f'{match["prefix"]}URI="{bind(match["uri"])}"', line)
        elif uri and not uri.startswith("#"):
            line = line.replace(uri, bind(uri), 1)
        lines.append(line)
    return "".join(lines).encode("utf-8")


def _check_snapshot(before: os.stat_result, after: os.stat_result) -> None:
    # Atomic replacement can unlink the opened file while its bytes remain
    # available through the descriptor. FFmpeg does not rewrite published HLS
    # artifacts in place. Size or timestamp drift indicates an unsafe read.
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
        before.st_nlink == after.st_nlink and before.st_ctime_ns != after.st_ctime_ns
    ):
        raise _ArtifactChanged


def serve_hls_artifact(handler: CompatibilityHandler, path: str, include_body: bool, *, query: str = "") -> None:
    from .compatibility_handler import text_response

    try:
        key, raw_name = path[len(_PREFIX):].strip("/").split("/", 1)
        name = safe_hls_name(raw_name)
        requested = urllib.parse.parse_qs(query, keep_blank_values=True).get("generation")
        if requested is not None and (len(requested) != 1 or not _GENERATION.fullmatch(requested[0])):
            raise ValueError("HLS 会话版本无效")
        store = handler.services.transcode_store
        directory, _, _, _ = store.transcode_paths(key)
        initial_status = store.read_persisted_status(key)
        if initial_status.get("status") == "unknown":
            raise TranscodeInputUnavailable
        generation = initial_status.get("_hls_generation")
        if generation is not None and (not isinstance(generation, str) or not _GENERATION.fullmatch(generation)):
            raise TranscodeInputUnavailable
        if requested is not None and requested[0] != generation:
            raise _GenerationChanged
        handler.services.transcodes.touch_transcode_activity(key)
        target = (directory / name).resolve()
        try:
            target.relative_to(directory.resolve())
        except ValueError as exc:
            raise ValueError("HLS 路径越界") from exc
        suffix = target.suffix
        playlist = suffix == _PLAYLIST
        cache_control = "private, no-store" if playlist else "private, no-cache"
        with open(target, "rb", opener=_open_regular) as artifact:
            observed = os.fstat(artifact.fileno())
            if not S_ISREG(observed.st_mode):
                raise FileNotFoundError
            size = observed.st_size
            user = handler.current_user() or {}
            remaining = handler.services.traffic.remaining(user)
            if not playlist and remaining is not None and remaining < size:
                text_response(
                    handler, "[AB-ERROR:quota-exhausted] 今日流量额度已用完，请联系管理员调整额度",
                    "text/plain; charset=utf-8", status=429, headers={"X-AB-Error": "quota-exhausted"}, include_body=include_body,
                )
                return
            etag = None if playlist else f'"{media_cache_key(target, observed, generation)}"'
            validators = handler.headers.get("If-None-Match", "").split(",")
            not_modified = etag is not None and any(
                item.strip().removeprefix("W/") in {etag, "*"} for item in validators
            )
            encode_playlist = playlist and generation is not None
            data = artifact.read(size) if encode_playlist or (include_body and not not_modified) else None
            if data is not None and len(data) != size:
                raise _ArtifactChanged
            _check_snapshot(observed, os.fstat(artifact.fileno()))
            source_status = store.read_persisted_status(key)
            if source_status.get("status") == "unknown":
                raise TranscodeInputUnavailable
            if source_status.get("_hls_generation") != generation:
                raise _GenerationChanged
            checked_transcode_input(source_status)
            store.check_hls_mount(source_status)
            if data is not None and playlist and generation is not None:
                data = _bind_playlist(data, generation)
                size = len(data)
    except _GenerationChanged:
        text_response(handler, "兼容播放会话已重建，请重新打开播放", "text/plain; charset=utf-8", status=409,
                      headers={"X-AB-Error": "source-changed"}, include_body=include_body)
        return
    except TranscodeInputChanged as exc:
        text_response(handler, str(exc), "text/plain; charset=utf-8", status=409,
                      headers={"X-AB-Error": "source-changed"}, include_body=include_body)
        return
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        text_response(handler, "not found", "text/plain; charset=utf-8", status=404, include_body=include_body)
        return
    except (OSError, TranscodeInputUnavailable):
        text_response(handler, "HLS 播放数据暂时无法读取，请重试", "text/plain; charset=utf-8", status=503,
                      headers={"Retry-After": "1"}, include_body=include_body)
        return
    except Exception as exc:
        text_response(handler, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8", status=400, include_body=include_body)
        return

    status = 304 if not_modified else 200
    handler.send_response(status)
    handler.send_header("Cache-Control", cache_control)
    if etag is not None:
        handler.send_header("ETag", etag)
    if not not_modified:
        handler.send_header("Content-Type", _MEDIA_TYPES.get(suffix, "application/octet-stream"))
        handler.send_header("Content-Length", str(size))
    playback_headers_ready(status)
    handler.end_headers()
    if include_body and data is not None:
        try:
            handler.wfile.write(data)
            if not playlist:
                handler.services.traffic.record(user, len(data))
        except (BrokenPipeError, ConnectionResetError):
            pass
