"""Authenticated static fonts, immutable bundled faces and per-installation UI uploads."""

from __future__ import annotations

import asyncio
import mimetypes
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse

from ..capabilities.web import WebRuntime
from ..persistence.files import atomic_write_bytes
from ..playback.rules import media_cache_key

BUNDLED = Path(__file__).resolve().parents[1] / "bundled_fonts"
_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")
_MAX_BYTES = 40 * 1024 * 1024
_SIGNATURES = {
    ".ttf": (b"\x00\x01\x00\x00", b"true"),
    ".otf": (b"OTTO", b"\x00\x01\x00\x00"),
    ".ttc": (b"ttcf",),
    ".woff": (b"wOFF",),
    ".woff2": (b"wOF2",),
}


def _root(rt: WebRuntime) -> Path:
    return rt.web_playback.static_dir().resolve() / "fonts"


def _unlinked(path: Path) -> bool:
    try:
        return path.resolve() == path
    except (OSError, RuntimeError, ValueError):
        return False


def _target(rt: WebRuntime, name: str) -> Path:
    parts = name.split("/")
    if any(not part or part.startswith(".") or "\\" in part or "\x00" in part for part in parts):
        raise HTTPException(404, "字体不存在")
    path = _root(rt) / name
    if path.suffix.lower() not in _SIGNATURES or not _unlinked(path):
        raise HTTPException(404, "字体不存在")
    if not path.exists() and len(parts) == 2 and parts[0] == "ui" and path.suffix == ".ttf" and _ID.fullmatch(path.stem):
        # NAS static/ is a persistent bind mount. Only fall back to tracked
        # image assets. Never copy them over or enumerate them as uploads.
        path = BUNDLED / path.name
    if not _unlinked(path) or not path.is_file():
        raise HTTPException(404, "字体不存在")
    return path


def _uploads(rt: WebRuntime) -> list[Path]:
    folder = _root(rt) / "ui"
    if not _unlinked(folder):
        return []
    try:
        return sorted(
            path for path in folder.iterdir()
            if path.suffix.lower() in _SIGNATURES and _ID.fullmatch(path.stem)
            and not path.is_symlink() and path.is_file()
        )
    except OSError:
        return []


def _entries(rt: WebRuntime) -> list[dict[str, Any]]:
    result = []
    for path in _uploads(rt):
        try:
            size = path.stat().st_size
        except OSError:
            continue
        result.append({
            "id": path.stem, "family": f"UIFont-{path.stem}", "name": path.stem,
            "format": path.suffix.lower().lstrip("."), "url": f"/static/fonts/ui/{path.name}", "size": size,
        })
    return result


def _publish(rt: WebRuntime, name: str, content: bytes) -> None:
    path = _root(rt) / "ui" / name

    def check() -> None:
        if not _unlinked(path):
            raise HTTPException(422, "字体路径无效")

    try:
        check()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, content, before_publish=check)
    except OSError as exc:
        raise HTTPException(500, "字体文件写入失败") from exc


async def _read_font(request: Request, suffix: str) -> bytes:
    try:
        declared = int(request.headers.get("Content-Length") or 0)
    except ValueError as exc:
        raise HTTPException(400, "上传长度无效") from exc
    if not 0 < declared <= _MAX_BYTES:
        raise HTTPException(413, "字体文件需在 40MB 以内")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > declared:
            raise HTTPException(400, "上传内容与长度不符")
        data.extend(chunk)
    if len(data) != declared:
        raise HTTPException(400, "上传内容不完整")
    if len(data) < 12 or not data.startswith(_SIGNATURES[suffix]):
        raise HTTPException(422, "字体文件格式与扩展名不符")
    return bytes(data)


def build_ui_fonts_router(runtime: Callable[..., WebRuntime], permission: Callable[[str], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/static/fonts/{font_name:path}")
    @router.head("/static/fonts/{font_name:path}", include_in_schema=False)
    def protected_uploaded_font(
        font_name: str, request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("monitor.view")),
    ) -> Response:
        del user
        target = _target(rt, font_name)
        try:
            stat = target.stat()
        except FileNotFoundError as exc:
            raise HTTPException(404, "字体不存在") from exc
        etag = f'"{media_cache_key(target, stat)}"'
        headers = {"Cache-Control": "private, no-cache", "ETag": etag}
        if any(tag.strip().removeprefix("W/") in {"*", etag}
               for tag in request.headers.get("if-none-match", "").split(",")):
            return Response(status_code=304, headers=headers)
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return FileResponse(target, media_type=media_type, headers=headers, stat_result=stat)

    @router.get("/api/v1/ui/fonts")
    def list_ui_fonts(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("monitor.view")),
    ) -> dict[str, Any]:
        del user
        return {"ok": True, "fonts": _entries(rt)}

    @router.post("/api/v1/ui/fonts")
    async def upload_ui_font(
        request: Request, filename: str = "",
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        del user
        name = filename.strip()
        stem, suffix = Path(name).stem, Path(name).suffix.lower()
        if "/" in name or "\\" in name or not _ID.fullmatch(stem):
            raise HTTPException(422, "文件名仅支持字母数字与 - _，长度 1-48")
        if suffix not in _SIGNATURES:
            raise HTTPException(422, "仅支持 TTF、OTF、TTC、WOFF、WOFF2")
        content = await _read_font(request, suffix)
        await asyncio.to_thread(_publish, rt, stem + suffix, content)
        return {"ok": True, "fonts": await asyncio.to_thread(_entries, rt)}

    @router.delete("/api/v1/ui/fonts/{font_id}")
    def delete_ui_font(
        font_id: str,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        del user
        if not _ID.fullmatch(font_id):
            raise HTTPException(422, "字体标识无效")
        removed = False
        for target in _uploads(rt):
            if target.stem != font_id or not _unlinked(target):
                continue
            try:
                target.unlink()
                removed = True
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise HTTPException(500, "字体删除失败") from exc
        if not removed:
            raise HTTPException(404, "字体不存在")
        return {"ok": True, "fonts": _entries(rt)}

    return router
