"""Authenticated feature-image HTTP mapping; runtime wiring stays in main."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse

from ..images import PUBLIC_CACHE_CONTROL, PUBLIC_NOSNIFF, ImageAssetService, ImageFetchError, ImageParamError
from ..playback.rules import media_cache_key


def episode_thumbnail_response(request: Request, target: Path) -> Response:
    stat = target.stat()
    etag = f'"{media_cache_key(target, stat)}"'
    headers = {"Cache-Control": "private, no-cache", "ETag": etag}
    validators = request.headers.get("if-none-match", "").split(",")
    if any(value.strip().removeprefix("W/") in {etag, "*"} for value in validators):
        return Response(status_code=304, headers=headers)
    return FileResponse(target, media_type="image/jpeg", headers=headers, stat_result=stat)


async def feature_image_response(images: ImageAssetService, url: str, purpose: str, size: int | None) -> Response:
    try:
        image = await asyncio.to_thread(images.feature_image, url, purpose, size=size)
    except (ImageParamError, ImageFetchError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    headers = {"Cache-Control": PUBLIC_CACHE_CONTROL, "X-Content-Type-Options": PUBLIC_NOSNIFF}
    if image.stale:
        headers["X-Image-Cache"] = "stale"
    return Response(content=image.content, media_type=image.content_type, headers=headers)
