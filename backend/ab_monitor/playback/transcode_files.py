"""Bounded cache filesystem calls; no task-store locks or process control."""
from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard

_T = TypeVar('_T')


class TranscodeCacheFiles(Protocol):
    def is_file(self, path: Path, root: Path) -> bool: ...
    def size(self, path: Path, root: Path) -> int: ...
    def text(self, path: Path, root: Path) -> str: ...
    def status_files(self, root: Path, limit: int) -> tuple[Path, ...]: ...
    def resolve(self, path: Path) -> Path: ...


class GuardedTranscodeCacheFiles:
    def __init__(self, *, guard: MediaStorageGuard = MEDIA_STORAGE_GUARD, timeout: float = 8.0,
                 execution: ExecutionControl | None = None) -> None:
        self.guard = guard
        self.timeout = timeout
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _run(self, path: Path, root: Path, operation: str, callback: Callable[[], _T]) -> _T:
        # The producer closes over immutable paths, never the caller's token.
        # Waiters retain their own cancellation and the producer its deadline.
        self.execution.checkpoint()
        try:
            result: _T = self.guard._run(path, ('transcode-cache-' + operation, str(root)), self.timeout,
                                         callback, checkpoint=self.execution.checkpoint)
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    @staticmethod
    def _checked(path: Path, root: Path) -> Path:
        base = root.resolve()
        target = path.resolve()
        try:
            target.relative_to(base)
        except ValueError:
            raise OSError('转码缓存文件不在会话目录内') from None
        return target

    def is_file(self, path: Path, root: Path) -> bool:
        def read() -> bool:
            try:
                return stat.S_ISREG(self._checked(path, root).stat().st_mode)
            except (FileNotFoundError, NotADirectoryError):
                return False
        return self._run(path, root, 'is-file', read)

    def list_regular_files(self, directory: Path, root: Path) -> frozenset[str]:
        def read() -> frozenset[str]:
            target = self._checked(directory, root)
            names: set[str] = set()
            try:
                with os.scandir(target) as entries:
                    for entry in entries:
                        try:
                            if entry.is_file(follow_symlinks=False) or (
                                entry.is_symlink() and stat.S_ISREG(self._checked(Path(entry.path), root).stat().st_mode)
                            ):
                                names.add(entry.name)
                        except OSError:
                            continue
            except (FileNotFoundError, NotADirectoryError):
                return frozenset()
            return frozenset(names)
        return self._run(directory, root, 'list-regular-files', read)

    def size(self, path: Path, root: Path) -> int:
        return self._run(path, root, 'size', lambda: self._checked(path, root).stat().st_size)

    def text(self, path: Path, root: Path) -> str:
        def read() -> str:
            target = self._checked(path, root)
            parent_info = target.parent.stat()
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            if os.name == 'posix':
                parent = os.open(target.parent, flags | getattr(os, 'O_DIRECTORY', 0))
                try:
                    opened_parent = os.fstat(parent)
                    if (opened_parent.st_dev, opened_parent.st_ino) != (parent_info.st_dev, parent_info.st_ino):
                        raise OSError('转码缓存目录已变化')
                    descriptor = os.open(target.name, flags, dir_fd=parent)
                finally:
                    os.close(parent)
            else:
                descriptor = os.open(target, flags)
            with os.fdopen(descriptor, 'rb') as handle:
                opened = os.fstat(handle.fileno())
                if not stat.S_ISREG(opened.st_mode):
                    raise OSError('转码缓存不是普通文件')
                value = handle.read()
                current = target.stat()
                if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
                    raise OSError('转码缓存文件已变化')
                self._checked(target, root)
            return value.decode('utf-8', 'replace')
        return self._run(path, root, 'text', read)

    def status_files(self, root: Path, limit: int) -> tuple[Path, ...]:
        return self._run(root, root, 'status-files-' + str(limit),
                         lambda: tuple(list(self._checked(root, root).glob('*/status.json'))[:limit]))

    def resolve(self, path: Path) -> Path:
        return self._run(path, path, 'resolve', path.resolve)
