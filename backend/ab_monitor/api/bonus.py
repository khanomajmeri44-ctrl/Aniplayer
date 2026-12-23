"""Read-only, version-bound playback of local bonus material."""

from __future__ import annotations

import mimetypes
import os
import stat
from collections import OrderedDict
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Lock
from typing import Any, BinaryIO

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ..capabilities.web import BonusAccess, WebRuntime
from ..file_identity import media_file_version
from ..matroska_text import media_container_is_truncated
from ..playback.bonus import Bonus
from .http_rules import parse_http_byte_range


class _Stream(StreamingResponse):
    def __init__(self, source: BinaryIO, length: int, access: BonusAccess, user: dict[str, Any], **kwargs: Any):
        self.source = source
        self.access = access
        self.user = user
        self.transferred = 0
        version = media_file_version(os.fstat(source.fileno()))

        def chunks() -> Iterator[bytes]:
            left = length
            while left:
                data = source.read(min(256 * 1024, left))
                if not data or media_file_version(os.fstat(source.fileno())) != version:
                    break
                left -= len(data)
                self.transferred += len(data)
                yield data

        super().__init__(chunks(), **kwargs)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            with self.access.activity():
                await super().__call__(scope, receive, send)
        finally:
            self.source.close()
            await run_in_threadpool(self.access.record, self.user, self.transferred)


def _serve(entry: Bonus, request: Request, access: BonusAccess, user: dict[str, Any]) -> Response:
    def opener(path: str, flags: int) -> int:
        return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    source = open(entry.path, "rb", opener=opener)  # noqa: SIM115 - response owns the verified descriptor
    streaming = False
    try:
        current = os.fstat(source.fileno())
        if not stat.S_ISREG(current.st_mode) or media_file_version(current) != entry.version:
            raise HTTPException(409, "资源已更新，请刷新页面")
        if media_container_is_truncated(source, entry.path.suffix):
            raise HTTPException(409, "文件不完整")
        size = current.st_size
        etag = f'"{entry.key}"'
        headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, no-store",
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        }
        try:
            part = (
                parse_http_byte_range(request.headers.get("range"), size)
                if request.headers.get("if-range", etag) == etag
                else None
            )
        except ValueError:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        start, end = part or (0, size - 1)
        remaining = access.remaining(user)
        if remaining is not None:
            if remaining <= 0 or (not part and remaining < size):
                raise HTTPException(429, "今日流量额度已用完", headers={"X-AB-Error": "quota-exhausted"})
            end = min(end, start + remaining - 1)
        if part:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = end - start + 1
        headers["Content-Length"] = str(length)
        mime = mimetypes.guess_type(entry.path.name)[0] or "application/octet-stream"
        status = 206 if part else 200
        if request.method == "HEAD":
            return Response(status_code=status, media_type=mime, headers=headers)
        source.seek(start)
        response = _Stream(source, length, access, user, media_type=mime, status_code=status, headers=headers)
        streaming = True
        return response
    finally:
        if not streaming:
            source.close()


def build_bonus_router(runtime: Callable[..., WebRuntime], watch_access: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/library/{bangumi_id}/extras", dependencies=[Depends(watch_access)])

    # Bounded path hints only. Revalidate membership, permissions and version on every seek.
    hints: OrderedDict[tuple[int, str], Path] = OrderedDict()
    lock = Lock()

    def entries(rt: WebRuntime, identifier: int, key: str = "") -> list[Bonus]:
        if not rt.web_playback.bonus:
            return []
        try:
            with lock:
                target = hints.get((identifier, key))
            rows = rt.web_playback.bonus.entries(identifier, target)
            if target is None:
                with lock:
                    for row in rows:
                        hint = (identifier, row.key)
                        hints[hint] = row.path
                        hints.move_to_end(hint)
                        if len(hints) > 4096:
                            hints.popitem(last=False)
            return rows
        except (ValueError, OSError):
            raise HTTPException(404, "附加资源不可用") from None

    @router.get("")
    def listing(bangumi_id: int, response: Response, rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": [row.public() for row in entries(rt, bangumi_id)]}

    @router.head("/{key}")
    @router.get("/{key}")
    def play(
        bangumi_id: int,
        key: str,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> Response:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise HTTPException(404)
        for row in entries(rt, bangumi_id, key):
            if row.key == key and rt.web_playback.bonus:
                try:
                    return _serve(row, request, rt.web_playback.bonus, user)
                except (OSError, ValueError):
                    break
        raise HTTPException(404, "资源已变更或暂时不可用")

    return router
