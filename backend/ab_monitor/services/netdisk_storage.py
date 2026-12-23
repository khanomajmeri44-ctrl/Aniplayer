"""Logical netdisk paths and their optionally pinned backing directories."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ..capabilities.netdisk import NetdiskDirectoryAccess


@contextmanager
def netdisk_directory(
    path: Path, directory: NetdiskDirectoryAccess | None, *, create: bool = False, mode: int = 0o755,
) -> Iterator[Path]:
    if path.is_symlink():
        raise ValueError("网盘取回目录不能是符号链接")
    if directory is None:
        if create:
            path.mkdir(mode=mode, parents=True, exist_ok=True)
        yield path
    else:
        with directory(path, create, mode) as pinned:
            yield pinned


@contextmanager
def netdisk_path(
    path: Path, directory: NetdiskDirectoryAccess | None, *, create_parent: bool = False, mode: int = 0o755,
) -> Iterator[Path]:
    with netdisk_directory(path.parent, directory, create=create_parent, mode=mode) as pinned:
        yield pinned / path.name
