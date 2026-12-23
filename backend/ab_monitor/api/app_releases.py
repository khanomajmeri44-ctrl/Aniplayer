"""Release channel inventory and authenticated distribution of Android APKs."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

_RELEASE = re.compile(r"AniPlayer-([0-9]+\.[0-9]+\.[0-9]+)(-debug)?\.apk")
_NOTES_LIMIT = 4000
_HASH_LOCK = threading.Lock()
_FileIdentity = tuple[int, int, int, int, int]


def _identity(info: os.stat_result) -> _FileIdentity:
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Expected a regular release artifact")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _open(path: Path, identity: _FileIdentity) -> Iterator[BinaryIO]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(os.fstat(stream.fileno())) != identity:
            raise OSError("Release artifact changed before opening")
        yield stream
        if _identity(os.fstat(stream.fileno())) != identity or _identity(path.lstat()) != identity:
            raise OSError("Release artifact changed during read")


@lru_cache(maxsize=512)
def _sha256(path: Path, identity: _FileIdentity) -> str:
    with _open(path, identity) as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def _notes(path: Path) -> str:
    try:
        with _open(path, _identity(path.lstat())) as stream:
            # Limit bytes as well as characters, including a malformed sidecar.
            text = stream.read(4 * (_NOTES_LIMIT + 1)).decode("utf-8", errors="ignore")
            return text.strip()[:_NOTES_LIMIT]
    except OSError:
        return ""


def scan_app_releases(directory: Path) -> list[dict[str, Any]]:
    """Return both channels, sorted newest first. Skip transient/incomplete files."""
    if not directory.is_dir():
        return []
    releases: list[dict[str, Any]] = []
    for path in sorted(directory.iterdir()):
        match = _RELEASE.fullmatch(path.name)
        if not match:
            continue
        try:
            # Cold checks of a historical channel can involve several GiB.
            # Serialize cache fills so concurrent first launches share the work.
            with _HASH_LOCK:
                identity = _identity(path.lstat())
                if identity[2] == 0:
                    continue
                digest = _sha256(path, identity)
            notes = _notes(path.with_suffix(".md"))
            if _identity(path.lstat()) != identity:
                continue
        except OSError:
            continue
        releases.append({
            "file": path.name, "version": match[1], "variant": "debug" if match[2] else "release",
            "size": identity[2], "sha256": digest,
            "download_url": f"/api/v1/app/download/{path.name}", "notes": notes,
        })
    releases.sort(key=lambda row: tuple(map(int, row["version"].split("."))), reverse=True)
    return releases


def build_app_release_router(directory: Path, monitor_view: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/app/latest")
    def app_latest(user: dict[str, Any] = Depends(monitor_view)) -> dict[str, Any]:
        del user
        releases = scan_app_releases(directory)
        latest = next((item for item in releases if item["variant"] == "release"), None)
        return {"ok": True, "releases": releases, "latest": latest}

    @router.get("/api/v1/app/download/{filename}")
    def app_download(filename: str, user: dict[str, Any] = Depends(monitor_view)) -> FileResponse:
        del user
        if not _RELEASE.fullmatch(filename):
            raise HTTPException(status_code=404, detail="安装包不存在")
        target = directory / filename
        try:
            if not _identity(target.lstat())[2]:
                raise OSError("Empty package")
        except OSError as exc:
            raise HTTPException(status_code=404, detail="安装包不存在") from exc
        return FileResponse(target, media_type="application/vnd.android.package-archive", filename=filename)

    return router
