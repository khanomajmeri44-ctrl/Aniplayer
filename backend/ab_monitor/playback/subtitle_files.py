from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ..capabilities.external import ExecutionControl
from ..file_identity import FileVersion
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard


class SubtitleReads(Protocol):
    def paths(self, root: Path, *, execution: ExecutionControl) -> tuple[Path, ...]: ...
    def content(
        self, path: Path, root: Path, *, execution: ExecutionControl, version: FileVersion | None = None,
    ) -> bytes: ...


class GuardedSubtitleReads:
    """Directory/content reads share the existing media deadline and root circuit."""
    def __init__(self, guard: MediaStorageGuard = MEDIA_STORAGE_GUARD) -> None:
        self.guard = guard

    def paths(self, root: Path, *, execution: ExecutionControl) -> tuple[Path, ...]:
        return self.guard.list_subtitle_paths(root, execution=execution)

    def content(
        self, path: Path, root: Path, *, execution: ExecutionControl, version: FileVersion | None = None,
    ) -> bytes:
        return self.guard.read_subtitle_bytes(path, root, execution=execution, version=version)
