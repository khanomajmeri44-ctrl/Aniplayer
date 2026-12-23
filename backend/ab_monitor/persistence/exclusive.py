"""Filesystem moves that never replace an existing directory entry."""
from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import stat
import sys
from pathlib import Path


def rename_exclusive(
    source: Path, target: Path, *, allow_link: bool = False, directory_fds: tuple[int, int] | None = None,
) -> None:
    """Move without replacing the destination.

    Directory descriptors bind each basename to an already opened directory.
    Same-directory private stages may independently opt into the hard-link fallback.
    """
    if source == target or (allow_link and (source.parent != target.parent or directory_fds is not None)):
        raise ValueError("invalid exclusive rename paths")
    if os.name == "nt":
        if directory_fds is not None:
            raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP), str(target))
        os.rename(source, target)  # Windows refuses an existing destination.
        return
    library = ctypes.CDLL(None, use_errno=True)
    result = -1
    ctypes.set_errno(errno.ENOSYS)
    if sys.platform == "darwin" and directory_fds is None:
        function = getattr(library, "renamex_np", None)
        if function is not None:
            function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            function.restype = ctypes.c_int
            result = function(os.fsencode(source), os.fsencode(target), 4)  # RENAME_EXCL
    elif sys.platform == "darwin" or sys.platform.startswith("linux"):
        darwin = sys.platform == "darwin"
        function = getattr(library, "renameatx_np" if darwin else "renameat2", None)
        if function is not None:
            function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            function.restype = ctypes.c_int
            source_fd, target_fd = directory_fds if directory_fds is not None else (-100, -100)  # Linux AT_FDCWD
            source_name = source.name if directory_fds is not None else source
            target_name = target.name if directory_fds is not None else target
            # Darwin RENAME_EXCL and Linux RENAME_NOREPLACE.
            result = function(source_fd, os.fsencode(source_name), target_fd, os.fsencode(target_name), 4 if darwin else 1)
    if result == 0:
        return
    error = ctypes.get_errno()
    if not allow_link or error not in {errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL}:
        raise OSError(error, os.strerror(error), str(target))
    _move_with_hardlink(source, target)


def _move_with_hardlink(source: Path, target: Path) -> None:
    # Pin the original inode while verifying both names. Reading a new inode at
    # the same source path after link() does not give us ownership of that entry.
    flags = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(source, flags)
    try:
        original = os.fstat(descriptor)
        if not stat.S_ISREG(original.st_mode):
            raise OSError(errno.EINVAL, "hard-link publication requires a regular source file", str(source))
        if not os.path.samestat(original, source.lstat()):
            raise OSError(errno.ESTALE, "hard-link publication source changed", str(source))
        # link() is atomic and refuses every existing destination.
        os.link(source, target, follow_symlinks=False)
        source_matches = False
        with contextlib.suppress(OSError):
            source_matches = os.path.samestat(original, source.lstat())
        try:
            target_matches = os.path.samestat(original, target.lstat())
        except FileNotFoundError:
            target_matches = False
        if not target_matches:
            raise OSError(errno.ESTALE, "hard-link publication target changed", str(target))
        if source_matches:
            # A cleanup error cannot turn a verified publication into a retry.
            with contextlib.suppress(OSError):
                if os.path.samestat(original, source.lstat()):
                    source.unlink()
    finally:
        os.close(descriptor)
