"""Open one expected media version for read-only processing."""
from __future__ import annotations

import errno
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .file_identity import FileVersion, media_file_version


class MediaInputChanged(OSError):
    """The opened file or its directory entry no longer matches the requested version."""

    def __init__(self, message: str = "播放源文件已变化，请重新打开播放") -> None:
        super().__init__(message)


def _require_version(descriptor: int, path: Path, version: FileVersion) -> None:
    try:
        named = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        raise MediaInputChanged from None
    if any(not stat.S_ISREG(info.st_mode) or media_file_version(info) != version
           for info in (named, os.fstat(descriptor))):
        raise MediaInputChanged


@contextmanager
def open_media_input(path: Path, version: FileVersion) -> Iterator[int]:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as error:
        if error.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
            raise MediaInputChanged from None
        raise
    try:
        _require_version(descriptor, path, version)
        yield descriptor
        _require_version(descriptor, path, version)
    finally:
        os.close(descriptor)


def _inherited_media_input(descriptor: int) -> str | None:
    if sys.platform == "linux":
        return f"/proc/self/fd/{descriptor}"
    if sys.platform == "darwin":
        return f"/dev/fd/{descriptor}"
    return None


@contextmanager
def bind_media_command(
    command: list[str], path: Path, input_index: int, version: FileVersion | None,
) -> Iterator[tuple[list[str], tuple[int, ...]]]:
    if version is None:
        yield command, ()
        return
    if command[input_index] != str(path):
        raise ValueError("unexpected media command input")
    with open_media_input(path, version) as descriptor:
        inherited = _inherited_media_input(descriptor)
        if inherited is None:
            yield command, ()
        else:
            bound = command.copy()
            bound[input_index] = inherited
            yield bound, (descriptor,)
