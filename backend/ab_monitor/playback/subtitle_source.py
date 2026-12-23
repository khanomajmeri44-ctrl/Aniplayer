"""The video version a sidecar publication is allowed to accompany."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path

from ..file_identity import FileVersion, media_file_version
from ..media_storage import SubtitleSnapshotChanged
from .ports import MediaFiles
from .rules import media_cache_key

_SOURCE_CHANGED = "字幕任务的原始片源已变化，请重新选择后提交"


@dataclass(frozen=True)
class SubtitleVideoBinding:
    path: Path
    version: str
    file_version: FileVersion

    @classmethod
    def capture(
        cls, path: Path, files: MediaFiles, *, expected_version: FileVersion | None = None,
    ) -> SubtitleVideoBinding:
        resolved = files.resolve(path, strict=True)
        info = files.stat(resolved)
        file_version = media_file_version(info)
        if expected_version is not None and file_version != expected_version:
            raise SubtitleSnapshotChanged(video=True)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("字幕片源不是普通文件")
        return cls(resolved, media_cache_key(resolved, info), file_version)

    def verify_for_read(self, files: MediaFiles) -> None:
        try:
            current = self.capture(self.path, files, expected_version=self.file_version)
        except (FileNotFoundError, NotADirectoryError):
            raise SubtitleSnapshotChanged(video=True) from None
        if current != self:
            raise SubtitleSnapshotChanged(video=True)

    def require_same(self, current: SubtitleVideoBinding) -> None:
        if current != self:
            raise ValueError(_SOURCE_CHANGED)

    def verify_publication(self, root: Path, *, directory: Path | None = None) -> None:
        """Run within the guarded writer immediately before publishing."""
        try:
            info = ((directory / self.path.name) if directory is not None else self.path).lstat()
        except FileNotFoundError as exc:
            raise ValueError(_SOURCE_CHANGED) from exc
        if (self.path.parent != root or not stat.S_ISREG(info.st_mode)
                or media_cache_key(self.path, info) != self.version):
            raise ValueError(_SOURCE_CHANGED)
