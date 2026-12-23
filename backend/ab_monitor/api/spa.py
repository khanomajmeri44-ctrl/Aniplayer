"""Static SPA assets and history navigation, after the API and legacy routes."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from starlette.datastructures import Headers

from ..services.watch_preload import watch_preload_tags
from .content_coding import preferred_codings

SPA_ROUTES = {"", "library", "discover", "agent", "tasks", "account", "settings", "users", "watch", "people", "qr-login", "detail", "va-graph"}
_EXTENSIONS = {"br": ".br", "gzip": ".gz"}


def spa_file(dist: Path, path: str, accepted: Headers) -> FileResponse | None:
    candidate = (dist / path).resolve()
    try:
        relative = candidate.relative_to(dist)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    media_type = "application/wasm" if candidate.suffix == ".wasm" else mimetypes.guess_type(candidate.name)[0]
    if not relative.parts or relative.parts[0] != "assets":
        return FileResponse(candidate, media_type=media_type)

    # The same URL can serve different bytes, including on a raw cache hit.
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "Vary": "Accept-Encoding"}
    for encoding in preferred_codings(accepted, *_EXTENSIONS):
        if encoding == "identity":
            return FileResponse(candidate, media_type=media_type, headers=headers)
        variant = candidate.with_name(candidate.name + _EXTENSIONS[encoding])
        if not variant.is_symlink() and variant.is_file():
            headers["Content-Encoding"] = encoding
            return FileResponse(variant, media_type=media_type, headers=headers)
    raise HTTPException(status_code=406, headers={"Vary": "Accept-Encoding"})


def build_spa_router(dist: Path) -> APIRouter:
    router = APIRouter()

    @router.get("/{path:path}")
    async def spa(path: str, request: Request) -> Response:
        asset = spa_file(dist, path, request.headers)
        if asset:
            return asset
        first = path.split("/", 1)[0]
        index = dist / "index.html"
        if first in SPA_ROUTES and index.exists():
            if path == "watch":
                tags = watch_preload_tags(dist)
                if tags:
                    html = index.read_text(encoding="utf-8").replace("</head>", tags + "</head>", 1)
                    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
            return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})
        raise HTTPException(status_code=404, detail="not found")

    return router
