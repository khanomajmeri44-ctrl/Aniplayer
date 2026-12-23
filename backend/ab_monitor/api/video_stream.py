"""Original-video HTTP responses backed by one verified open file."""
from __future__ import annotations

import logging
import mimetypes
import os
import urllib.parse
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any, BinaryIO

from ..matroska_text import media_container_is_truncated
from ..media_storage import MEDIA_STORAGE_GUARD
from ..playback.files import PlaybackSourceChanged, media_file_version, media_version_token, parse_media_source_version
from ..playback.request_timing import playback_headers_ready, playback_stage
from ..rules.media_formats import video_extension
from .http_rules import parse_http_byte_range

if TYPE_CHECKING:
    from .compatibility_handler import CompatibilityHandler

LOG = logging.getLogger("uvicorn.error.video_stream")


def _open_regular(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def query_source_version(parsed: urllib.parse.ParseResult) -> str | None:
    values = urllib.parse.parse_qs(parsed.query, keep_blank_values=True).get("source_version")
    if values is None:
        return None
    if len(values) != 1:
        raise ValueError("片源版本参数无效")
    return parse_media_source_version(values[0])


def serve_video(handler: CompatibilityHandler, parsed: urllib.parse.ParseResult, include_body: bool) -> None:
    from .compatibility_handler import json_response, text_response

    try:
        with playback_stage("auth"):
            user = handler.current_user() or {}
        bangumi_id, episode, file_index, episode_kind = handler.video_query_payload(parsed)
        try:
            version = query_source_version(parsed)
        except ValueError as exc:
            text_response(handler, str(exc), "text/plain; charset=utf-8", status=400)
            return
        selection = {"source_version": version} if version is not None else {}
        with playback_stage("selection"):
            file = handler.services.sources.video_payload(bangumi_id, episode, file_index, episode_kind, **selection)["file"]
        path = Path(file["path"])
        if MEDIA_STORAGE_GUARD.check_blocked(path):
            json_response(handler, {"error": "媒体文件暂时无法读取（存储无响应），请稍后重试"}, status=400)
            return
        resolved = MEDIA_STORAGE_GUARD.resolve_path(path, strict=True)
        with open(resolved, "rb", opener=_open_regular) as source:
            observed = os.fstat(source.fileno())
            if not S_ISREG(observed.st_mode) or observed.st_size <= 0:
                raise FileNotFoundError("找不到可播放的视频文件")
            observed_version = media_file_version(observed)
            if file.get("_stream_version") not in (None, observed_version):
                raise PlaybackSourceChanged()
            if media_container_is_truncated(source, path.suffix):
                raise ValueError("源文件不完整，请重新取回完整的媒体文件")
            source.seek(0)
            etag = '"' + media_version_token(observed_version) + '"'
            _respond(handler, source, path, user, episode, observed, etag, include_body)
    except PlaybackSourceChanged as exc:
        text_response(
            handler, str(exc), "text/plain; charset=utf-8", status=409,
            headers={"X-AB-Error": "source-changed"}, include_body=include_body,
        )
    except FileNotFoundError:
        text_response(handler, "找不到可播放的视频文件", "text/plain; charset=utf-8", status=404)
    except OSError:
        text_response(handler, "媒体文件暂时无法读取，请稍后重试", "text/plain; charset=utf-8", status=400)
    except Exception as exc:
        text_response(handler, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8", status=400)


def _respond(
    handler: CompatibilityHandler, source: BinaryIO, path: Path, user: dict[str, Any],
    episode: int | float, observed: os.stat_result, etag: str, include_body: bool,
) -> None:
    from .compatibility_handler import text_response

    size = observed.st_size
    range_header = handler.headers.get("Range")
    validator = handler.headers.get("If-Range")
    # We advertise a strong ETag only. Dates and weak validators cannot
    # establish that two responses may safely be combined.
    if validator is not None and validator.strip() != etag:
        range_header = None
    try:
        byte_range = parse_http_byte_range(range_header, size)
    except ValueError:
        handler.send_response(416)
        handler.send_header("Content-Range", f"bytes */{size}")
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("ETag", etag)
        handler.send_header("Content-Length", "0")
        playback_headers_ready(416)
        handler.end_headers()
        return
    start, end = byte_range if byte_range else (0, size - 1)
    with playback_stage("quota"):
        remaining_quota = handler.services.traffic.remaining(user)
    if remaining_quota is not None:
        if remaining_quota <= 0 or (byte_range is None and remaining_quota < size):
            text_response(
                handler, "[AB-ERROR:quota-exhausted] 今日流量额度已用完，请联系管理员调整额度",
                "text/plain; charset=utf-8", status=429, headers={"X-AB-Error": "quota-exhausted"},
            )
            return
        if byte_range:
            end = min(end, start + remaining_quota - 1)
    length = end - start + 1
    extension = video_extension(path)
    filename = path.name if handler.web_auth.is_admin(user) else f"episode-{episode}{extension}"
    status = 206 if byte_range else 200
    if include_body:
        source.seek(start)
    handler.send_response(status)
    handler.send_header("Content-Type", mimetypes.guess_type(f"video{extension}")[0] or "application/octet-stream")
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Cache-Control", "private, max-age=0")
    handler.send_header("ETag", etag)
    handler.send_header("Content-Length", str(length))
    handler.send_header("Content-Disposition", "inline; filename*=UTF-8''" + urllib.parse.quote(filename))
    if byte_range:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    playback_headers_ready(status)
    try:
        handler.end_headers()
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
        return
    if include_body:
        _transfer(handler, source, user, length, observed)


def _transfer(
    handler: CompatibilityHandler, source: BinaryIO, user: dict[str, Any], length: int, observed: os.stat_result,
) -> None:
    transferred = 0
    version = media_file_version(observed)
    linked = observed.st_nlink != 0
    try:
        descriptor = source.fileno()
        with handler.services.sources.streaming_activity():
            while transferred < length:
                current = os.fstat(descriptor)
                current_version = media_file_version(current)
                if current_version != version:
                    # Replacing the pathname can unlink the old inode and
                    # change its ctime without changing the open file's bytes.
                    # Only accept this transition at a chunk boundary.
                    if not linked or current.st_nlink != 0 or current_version[:-1] != version[:-1]:
                        break
                    version = current_version
                    linked = False
                chunk = source.read(min(1024 * 1024, length - transferred))
                if not chunk or media_file_version(os.fstat(descriptor)) != version:
                    break
                handler.wfile.write(chunk)
                transferred += len(chunk)
            if transferred < length:
                handler.close_connection = True
                LOG.info("Original video response stopped after %d of %d bytes", transferred, length)
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
    except Exception as exc:
        handler.close_connection = True
        LOG.warning("Video response interrupted after headers (%s)", type(exc).__name__)
    finally:
        try:
            handler.services.traffic.record(user, transferred)
        except Exception as exc:
            LOG.warning("Video traffic accounting failed after response (%s)", type(exc).__name__)
