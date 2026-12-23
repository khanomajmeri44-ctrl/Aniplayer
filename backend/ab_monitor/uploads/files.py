"""Fixed file operations and cross-process target locks for media transactions."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from ..capabilities.external import ExecutionControl
from ..persistence.exclusive import rename_exclusive
from ..persistence.files import atomic_write_json, fsync_directory, fsync_file
from .mount_writes import UploadDirectories, UploadStorageUnavailable


def file_identity(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass
class UploadStageReceipt:
    identity: tuple[int, int, int, int] | None = None


class UploadTargetBusy(TimeoutError):
    """Another upload is holding the target lock."""


class LocalUploadFiles:
    def __init__(self, directories: UploadDirectories | None = None) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}
        self._directories = directories

    @contextmanager
    def _directory(self, path: Path, *, create: bool = False, mode: int = 0o755) -> Iterator[Path]:
        if self._directories is None:
            if create:
                path.mkdir(mode=mode, parents=True, exist_ok=True)
            yield path
        else:
            with self._directories.directory(path, create, mode) as pinned:
                yield pinned

    def ensure_directory(self, path: Path) -> None:
        with self._directory(path, create=True):
            pass

    def journal_paths(self, directory: Path) -> list[Path]:
        with self._directory(directory) as pinned:
            return sorted(directory / entry.name for entry in pinned.glob("*.json"))

    def read_journal(self, path: Path) -> Any:
        with self._directory(path.parent) as pinned:
            return json.loads((pinned / path.name).read_text(encoding="utf-8"))

    def thread_lock(self, target: Path) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(str(target.resolve()), threading.RLock())

    @contextmanager
    def target_lock(
        self, root: Path, target: Path, execution: ExecutionControl, *, blocking: bool = True,
    ) -> Iterator[None]:
        execution.checkpoint()
        lock = self.thread_lock(target)
        if blocking:
            while not lock.acquire(timeout=0.05):
                execution.checkpoint()
        elif not lock.acquire(blocking=False):
            raise UploadTargetBusy("media upload target is busy")
        try:
            execution.checkpoint()
            lock_root = root / ".ab-media-locks"
            name = hashlib.sha256(str(target).encode("utf-8", errors="strict")).hexdigest() + ".lock"
            with self._directory(lock_root, create=True, mode=0o700) as pinned:
                flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(pinned / name, flags, 0o600)
            with os.fdopen(descriptor, "a+b") as handle:
                if os.name == "posix":
                    import fcntl

                    while True:
                        execution.checkpoint()
                        try:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if not blocking:
                                raise UploadTargetBusy("media upload target is busy") from None
                            execution.wait(0.05)
                try:
                    execution.checkpoint()
                    yield
                finally:
                    if os.name == "posix":
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            lock.release()

    def write_journal(self, path: Path, value: dict[str, Any]) -> None:
        with self._directory(path.parent, create=True, mode=0o700) as pinned:
            atomic_write_json(pinned / path.name, value, mode=0o600)

    def publish_exclusive(self, source: Path, target: Path) -> None:
        with self._directory(target.parent) as pinned:
            if source.parent != target.parent:
                raise ValueError("uploaded temporary file must be beside its target")
            rename_exclusive(pinned / source.name, pinned / target.name, allow_link=True)

    def remove(self, path: Path) -> None:
        with self._directory(path.parent) as pinned:
            (pinned / path.name).unlink(missing_ok=True)

    def sync_directory(self, path: Path) -> None:
        with self._directory(path) as pinned:
            fsync_directory(pinned)

    def sync_file(self, path: Path) -> None:
        with self._directory(path.parent) as pinned:
            fsync_file(pinned / path.name)

    @contextmanager
    def open_temporary(self, path: Path) -> Iterator[BinaryIO]:
        with self._directory(path.parent) as pinned, (pinned / path.name).open("xb") as handle:
            yield handle
            if pinned != path.parent:
                self._confirm_mounted_stage(path, os.fstat(handle.fileno()))

    def _confirm_mounted_stage(self, path: Path, written: os.stat_result) -> None:
        try:
            with self._directory(path.parent) as current:
                entry = (current / path.name).lstat()
                if current != path.parent and os.path.samestat(written, entry):
                    return
        except OSError as exc:
            raise UploadStorageUnavailable("媒体目录的 SMB 挂载已变化，已保留上传暂存文件") from exc
        raise UploadStorageUnavailable("媒体目录的 SMB 挂载已变化，已保留上传暂存文件")

    def sync_stream(self, handle: BinaryIO) -> None:
        handle.flush()
        os.fsync(handle.fileno())
