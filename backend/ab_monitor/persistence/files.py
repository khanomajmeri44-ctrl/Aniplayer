from __future__ import annotations

import contextlib
import errno
import json
import os
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .exclusive import rename_exclusive


def unique_temp_path(path: Path, suffix: str = ".tmp") -> Path:
    token = secrets.token_hex(6)
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{token}{suffix}")


def fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        try:
            os.fsync(descriptor)
        except OSError as exc:
            if exc.errno not in {errno.EINVAL, errno.ENOTSUP, errno.EROFS}:
                raise
    finally:
        os.close(descriptor)


def fsync_file(path: Path) -> None:
    with path.open("r+b") as handle:
        os.fsync(handle.fileno())


def atomic_write_json(path: Path, value: Any, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = unique_temp_path(path)
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            with contextlib.suppress(Exception):
                os.chmod(tmp, mode)
        tmp.replace(path)
        fsync_directory(path.parent)
        if mode is not None:
            with contextlib.suppress(Exception):
                os.chmod(path, mode)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def atomic_write_bytes(
    path: Path,
    content: bytes,
    *,
    replace_existing: bool = True,
    before_publish: Callable[[], None] | None = None,
    prepare_publication: Callable[[Path], None] | None = None,
) -> None:
    """Stage and sync content before preparing publication and rechecking its destination."""
    temporary = unique_temp_path(path)
    handle = temporary.open("xb")
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if prepare_publication is not None:
            prepare_publication(temporary)
        if before_publish is not None:
            before_publish()
        if replace_existing:
            temporary.replace(path)
        else:
            rename_exclusive(temporary, path, allow_link=True)
        fsync_directory(path.parent)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
