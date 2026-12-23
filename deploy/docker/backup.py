"""Run in the web container via stdin. Stream a private configuration ZIP to the host."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path


def add_directory(archive: zipfile.ZipFile, path: Path, prefix: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing link in {prefix}")
    if not path.exists():
        return
    if not path.is_dir():
        raise ValueError(f"Invalid {prefix} directory")
    for item in sorted(path.iterdir()):
        if item.is_symlink():
            raise ValueError(f"Refusing link in {prefix}")
        if item.is_dir():
            add_directory(archive, item, f"{prefix}/{item.name}")
        elif item.is_file():
            archive.write(item, f"{prefix}/{item.name}")
        else:
            raise ValueError(f"Unsupported file in {prefix}")


def main() -> None:
    root = Path(os.environ["AB_MONITOR_ROOT"])
    db = Path(os.environ["AB_MONITOR_STATE_DB"])
    static = Path(os.environ["AB_MONITOR_STATIC"])
    if not db.is_file() or db.is_symlink():
        raise ValueError("No regular state database")
    with tempfile.TemporaryDirectory(prefix="aniplayer-snapshot-") as tmp:
        copy = Path(tmp) / "state.db"
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as source, \
             closing(sqlite3.connect(copy)) as target:
            source.backup(target, pages=1024)
            if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite backup failed quick_check")
            target.execute("SELECT 1 FROM users LIMIT 1")
        with zipfile.ZipFile(sys.stdout.buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            archive.write(copy, "state.db")
            add_directory(archive, root / "secrets", "secrets")
            add_directory(archive, static / "media-covers", "static/media-covers")
            add_directory(archive, static / "fonts/ui", "static/fonts/ui")


if __name__ == "__main__":
    main()
