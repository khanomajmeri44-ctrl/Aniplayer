"""Ownership of the mutable disk file backing a resumable upload session."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

PART_IDENTITY = "_part_identity"


@dataclass(frozen=True)
class UploadSessionPart:
    path: Path
    identity: tuple[int, int]

    def _matches(self, observed: os.stat_result) -> bool:
        return stat.S_ISREG(observed.st_mode) and (observed.st_dev, observed.st_ino) == self.identity

    def stat(self) -> os.stat_result:
        observed = self.path.lstat()
        if self.path.parent.resolve() != self.path.parent or not self._matches(observed):
            raise ValueError("上传暂存文件已改变，请重新上传")
        return observed

    def is_file(self) -> bool:
        try:
            self.stat()
        except FileNotFoundError:
            return False
        return True

    def open(self, mode: Literal["rb", "r+b"]) -> BinaryIO:
        self.stat()
        access = os.O_RDONLY if mode == "rb" else os.O_RDWR
        descriptor = os.open(self.path, access | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            if not self._matches(os.fstat(descriptor)):
                raise ValueError("上传暂存文件已改变，请重新上传")
            return os.fdopen(descriptor, mode)
        except BaseException:
            os.close(descriptor)
            raise

    def discard(self) -> bool:
        try:
            self.stat()
            self.path.unlink()
        except (FileNotFoundError, ValueError):
            return False
        return True
