"""Restore a private backup into brand-new, isolated volumes, before the service starts."""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path


def destination(name: str, root: Path, static: Path) -> Path:
    parts = name.split("/")
    if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
        raise ValueError("Unsafe archive path")
    if name == "state.db" or name.startswith("secrets/"):
        base = root
    elif name.startswith(("static/media-covers/", "static/fonts/ui/")):
        base = static
        parts = parts[1:]
    else:
        raise ValueError("Unknown backup component")
    path = base
    for part in parts:
        path /= part
        if path.is_symlink():
            raise ValueError("Unsafe target link")
    return path


def fresh_volume(root: Path) -> bool:
    # Docker creates parent directories inside a fresh volume for nested
    # mounts. Only accept directory scaffolding. Never follow a link.
    pending = [root]
    while pending:
        directory = pending.pop()
        if directory.is_symlink() or not directory.is_dir():
            return False
        pending.extend(directory.iterdir())
    return True


def restore(source: Path, root: Path, static: Path) -> None:
    if not fresh_volume(root) or static.is_symlink():
        raise ValueError("A new data volume is required")
    with zipfile.ZipFile(source) as z, tempfile.TemporaryDirectory() as tmp:
        entries = {}
        for item in z.infolist():
            path = destination(item.filename, root, static)
            if item.is_dir() or stat.S_ISLNK(item.external_attr >> 16) or path in entries:
                raise ValueError("Invalid backup entry")
            # A new Docker volume can already contain bundled UI fonts.
            if path.exists() and not item.filename.startswith("static/fonts/ui/"):
                raise ValueError("Destination is not empty")
            entries[path] = item
        if root / "state.db" not in entries or z.testzip() is not None:
            raise ValueError("Missing database or corrupted archive")
        copy = Path(tmp) / "state.db"
        with z.open("state.db") as src, copy.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        with closing(sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Database failed quick_check")
            db.execute("SELECT 1 FROM users LIMIT 1")
        for path, item in entries.items():
            if item.filename == "state.db":
                continue
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with z.open(item) as data, path.open("wb") as out:
                shutil.copyfileobj(data, out)
        # Publish the validated database last.
        with copy.open("rb") as data, (root / "state.db").open("xb") as out:
            shutil.copyfileobj(data, out)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "source.zip"
        with archive.open("xb") as f:
            shutil.copyfileobj(sys.stdin.buffer, f)
        restore(archive, Path(os.environ["AB_MONITOR_ROOT"]), Path(os.environ["AB_MONITOR_STATIC"]))
