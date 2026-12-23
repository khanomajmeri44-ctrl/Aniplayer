from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from ..file_identity import media_file_version as media_file_version
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard


class PlaybackSourceChanged(RuntimeError):
    def __init__(self) -> None:
        super().__init__("片源已变化，请重新载入播放")


def media_version_token(version: tuple[int, int, int, int, int]) -> str:
    return hashlib.sha256(repr(version).encode("ascii")).hexdigest()


def parse_media_source_version(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("片源版本参数无效")
    return value


def checked_media_source_stat(path: Path, expected: str) -> os.stat_result:
    try:
        observed = MEDIA_STORAGE_GUARD.stat_path(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise PlaybackSourceChanged() from exc
    if not stat.S_ISREG(observed.st_mode) or media_version_token(media_file_version(observed)) != expected:
        raise PlaybackSourceChanged()
    return observed


class GuardedMediaFiles:
    """Filesystem reads share the existing per-file flight and root circuit."""

    def __init__(self, guard: MediaStorageGuard = MEDIA_STORAGE_GUARD) -> None:
        self.guard = guard

    def stat(self, path: Path) -> os.stat_result:
        return self.guard.stat_path(path)

    def resolve(self, path: Path, *, strict: bool = False) -> Path:
        return self.guard.resolve_path(path, strict=strict)

    def exists(self, path: Path) -> bool:
        try:
            self.stat(path)
            return True
        except (FileNotFoundError, NotADirectoryError):
            return False

    def is_symlink(self, path: Path) -> bool:
        try:
            return stat.S_ISLNK(self.guard.stat_path(path, follow_symlinks=False).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False

    def is_file(self, path: Path) -> bool:
        try:
            return stat.S_ISREG(self.stat(path).st_mode)
        except OSError:
            return False
