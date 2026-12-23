"""Exclusive subtitle creation and version-checked generated sidecar replacement."""
from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, ExecutionControl
from ..file_identity import FileVersion, media_file_version
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard, MediaStorageHang
from ..persistence.exclusive import rename_exclusive
from ..persistence.locks import ProcessFileRLock
from ..uploads.rules import SUB_EXTENSIONS
from .subtitle_source import SubtitleVideoBinding

SubtitleFileVersion = FileVersion
subtitle_file_version = media_file_version


def subtitle_version_id(
    path: Path, version: SubtitleFileVersion, *, target_version: SubtitleFileVersion | None = None,
) -> str:
    key = f"local-subtitle-v2\0{path}\0" + ":".join(str(field) for field in version)
    if target_version is not None and target_version != version:
        key += "\0target\0" + ":".join(str(field) for field in target_version)
    return hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def publish_exclusive(source: Path, target: Path) -> None:
    """Publish a private same-directory subtitle stage."""
    rename_exclusive(source, target, allow_link=True)


# Filesystem mutation is a declared irreversible boundary. A scoped task must
# grant its phase before the syscall; never hold its SQLite lock during NAS I/O.
_WRITE_GUARD: ContextVar[Callable[[], None] | None] = ContextVar('subtitle_io_guard', default=None)


def mutation_checkpoint(execution: ExecutionControl) -> None:
    execution.checkpoint()
    guard = _WRITE_GUARD.get()
    if guard is not None:
        guard()


_WRITE_PHASE: ContextVar[Callable[[], None] | None] = ContextVar('subtitle_write_phase', default=None)


@contextmanager
def subtitle_write_authorization(callback: Callable[[], None]) -> Iterator[None]:
    binding = _WRITE_PHASE.set(callback)
    try:
        yield
    finally:
        _WRITE_PHASE.reset(binding)


def authorize_subtitle_write() -> None:
    callback = _WRITE_PHASE.get()
    if callback is not None:
        callback()
    elif EXTERNAL_EXECUTION_CHECK.get() is not None:
        raise RuntimeError('Scoped subtitle mutation requires a write phase')


@dataclass(frozen=True)
class SubtitleStage:
    path: Path
    root: Path
    identity: tuple[int, int]


@dataclass(frozen=True)
class GeneratedSubtitlePublication:
    previous: SubtitleFileVersion | None


class SubtitleWrites(Protocol):
    def writable(self, root: Path, *, execution: ExecutionControl) -> bool: ...
    def identity(self, path: Path, *, execution: ExecutionControl) -> SubtitleFileVersion: ...
    def stage(self, root: Path, data: bytes, suffix: str, *, execution: ExecutionControl) -> SubtitleStage: ...
    def publish_new(self, stage: SubtitleStage, target: Path, *, execution: ExecutionControl,
                    authorize: Callable[[], None], binding: SubtitleVideoBinding | None = None,
                    generated: GeneratedSubtitlePublication | None = None) -> Path: ...
    def discard(self, stage: SubtitleStage) -> None: ...
    def remove_local(
        self, path: Path, root: Path, identity: SubtitleFileVersion, *,
        execution: ExecutionControl, authorize: Callable[[], None], target_version: FileVersion | None = None,
    ) -> None: ...


class GuardedSubtitleWrites:
    """Only owned stages and local subtitle leaves can reach a mutation syscall."""
    def __init__(
        self, guard: MediaStorageGuard = MEDIA_STORAGE_GUARD, *,
        directory: Callable[[Path, bool, int], AbstractContextManager[Path]] | None = None,
    ) -> None:
        self.guard = guard
        self._directory = directory if directory is not None else self._local_directory
        self._mutex = threading.Lock()
        self._owned: dict[Path, SubtitleStage] = {}

    @staticmethod
    @contextmanager
    def _local_directory(path: Path, create: bool, mode: int) -> Iterator[Path]:
        if create:
            path.mkdir(mode=mode, exist_ok=True)
        yield path

    def _work(self, path: Path, operation: str, callback: Callable[[], object],
              execution: ExecutionControl) -> object:
        context = copy_context()
        deadline, abandoned = time.monotonic() + 8, threading.Event()
        def check() -> None:
            if abandoned.is_set() or time.monotonic() >= deadline:
                raise MediaStorageHang('字幕写入等待已超时')
        def operate() -> object:
            binding = _WRITE_GUARD.set(check)
            try:
                mutation_checkpoint(execution)
                value = callback()
                mutation_checkpoint(execution)
                return value
            finally:
                _WRITE_GUARD.reset(binding)
        try:
            # A mutation producer carries its caller's phase and lease context.
            # Never let an unrelated caller join that producer (even for the
            # writable/identity preparation reads); cancellation is not shared.
            return self.guard._run(path, (operation, secrets.token_hex(8)), 8,
                                   lambda: context.run(operate), execution.checkpoint)
        except BaseException:
            abandoned.set()
            raise

    def writable(self, root: Path, *, execution: ExecutionControl) -> bool:
        def check() -> bool:
            with self._directory(root, False, 0) as directory:
                return os.access(directory, os.W_OK)
        return bool(self._work(root, 'subtitle-writable', check, execution))

    def identity(self, path: Path, *, execution: ExecutionControl) -> SubtitleFileVersion:
        if path.suffix.lower() not in SUB_EXTENSIONS:
            raise ValueError('invalid subtitle file')
        def observe() -> SubtitleFileVersion:
            return subtitle_file_version(path.lstat())
        value = self._work(path, 'subtitle-identity', observe, execution)
        assert isinstance(value, tuple) and len(value) == 5
        return value

    def _owned_stage(self, stage: SubtitleStage, directory: Path) -> os.stat_result:
        with self._mutex:
            if self._owned.get(stage.path) is not stage:
                raise ValueError('invalid subtitle staging owner')
        value = (directory / stage.path.name).lstat()
        if not stat.S_ISREG(value.st_mode) or (value.st_dev, value.st_ino) != stage.identity:
            raise ValueError('字幕暂存文件已改变')
        if directory == stage.root and stage.path.parent.resolve(strict=True) != stage.root:
            raise ValueError('字幕路径越界')
        return value

    def _discard_direct(self, stage: SubtitleStage, directory: Path | None = None) -> None:
        with self._mutex:
            if self._owned.get(stage.path) is not stage:
                return
        try:
            opened = self._directory(stage.root, False, 0) if directory is None else nullcontext(directory)
            with opened as pinned:
                self._owned_stage(stage, pinned)
                (pinned / stage.path.name).unlink()
        except FileNotFoundError:
            pass
        finally:
            with self._mutex:
                self._owned.pop(stage.path, None)

    def stage(self, root: Path, data: bytes, suffix: str, *, execution: ExecutionControl) -> SubtitleStage:
        if not root.is_absolute() or suffix.lower() not in SUB_EXTENSIONS or len(data) > 20 * 1024 * 1024:
            raise ValueError('invalid subtitle staging request')
        path = root / ('.subtitle-' + secrets.token_hex(16) + '.stage')
        abandoned, ready, mutex = threading.Event(), threading.Event(), threading.Lock()
        holder: list[SubtitleStage] = []
        deadline = time.monotonic() + 8
        def prepare() -> SubtitleStage:
            with self._directory(root, False, 0) as directory:
                owned = None
                try:
                    actual_root = root.resolve(strict=True) if directory == root else root
                    with (directory / path.name).open('xb') as handle:
                        identity = os.fstat(handle.fileno())
                        owned = SubtitleStage(path, actual_root, (identity.st_dev, identity.st_ino))
                        with self._mutex:
                            self._owned[path] = owned
                        holder.append(owned)
                        mutation_checkpoint(execution)
                        handle.write(data)
                        handle.flush()
                        mutation_checkpoint(execution)
                    return owned
                finally:
                    with mutex:
                        ready.set()
                        discard = abandoned.is_set() or time.monotonic() >= deadline
                    if owned is not None and discard:
                        with contextlib.suppress(OSError, ValueError):
                            self._discard_direct(owned, directory)
        try:
            value = self._work(path, 'subtitle-stage', prepare, execution)
            assert isinstance(value, SubtitleStage)
            mutation_checkpoint(execution)
            return value
        except BaseException:
            with mutex:
                abandoned.set()
                finished = ready.is_set()
            if finished and holder:
                self.discard(holder[0])
            raise

    @contextmanager
    def _target(
        self, root: Path, path: Path, execution: ExecutionControl,
    ) -> Iterator[tuple[Path, Callable[[], None]]]:
        if path.parent != root or path.suffix.lower() not in SUB_EXTENSIONS:
            raise ValueError('字幕路径越界')
        lock_directory = root / '.ab-subtitle-locks'
        lock_name = hashlib.sha256(path.name.encode('utf-8', 'surrogateescape')).hexdigest() + '.lock'
        with contextlib.ExitStack() as opened:
            pinned_root = opened.enter_context(self._directory(root, False, 0))
            root_stat = pinned_root.stat()
            pinned_lock = opened.enter_context(self._directory(lock_directory, True, 0o700))
            lock_stat = pinned_lock.stat()
            lock_path = pinned_lock / lock_name

            def check_scope() -> None:
                try:
                    with (
                        self._directory(root, False, 0) as current_root,
                        self._directory(lock_directory, False, 0) as current_lock,
                    ):
                        if current_root == root and root.resolve(strict=True) != root:
                            raise ValueError('字幕路径越界')
                        current_root_stat = current_root.stat() if current_root != root else root.lstat()
                        current_lock_stat = (
                            current_lock.stat() if current_lock != lock_directory else lock_directory.lstat()
                        )
                except FileNotFoundError as exc:
                    raise ValueError('字幕或锁目录已改变，请重试') from exc
                if (
                    lock_path.is_symlink()
                    or (pinned_root == root) != (current_root == root)
                    or (pinned_lock == lock_directory) != (current_lock == lock_directory)
                ):
                    raise ValueError('字幕路径越界')
                if (
                    not stat.S_ISDIR(current_root_stat.st_mode)
                    or not stat.S_ISDIR(current_lock_stat.st_mode)
                    or not os.path.samestat(root_stat, current_root_stat)
                    or not os.path.samestat(lock_stat, current_lock_stat)
                ):
                    raise ValueError('字幕或锁目录已改变，请重试')

            check_scope()
            lock = ProcessFileRLock(lock_path, blocking=False)
            while True:
                mutation_checkpoint(execution)
                try:
                    lock.__enter__()
                    break
                except TimeoutError:
                    execution.wait(.05)
            try:
                mutation_checkpoint(execution)
                check_scope()
                yield pinned_root, check_scope
            finally:
                lock.__exit__(None, None, None)

    def publish_new(self, stage: SubtitleStage, target: Path, *, execution: ExecutionControl,
                    authorize: Callable[[], None], binding: SubtitleVideoBinding | None = None,
                    generated: GeneratedSubtitlePublication | None = None) -> Path:
        def publish() -> Path:
            if target.parent != stage.root:
                raise ValueError('字幕路径越界')
            with self._target(stage.root, target, execution) as (directory, check_scope):
                source = self._owned_stage(stage, directory)
                mutation_checkpoint(execution)
                authorize()
                check_scope()
                if subtitle_file_version(self._owned_stage(stage, directory)) != subtitle_file_version(source):
                    raise ValueError('字幕暂存文件已改变')
                source_path = directory / stage.path.name
                destination_path = directory / target.name
                if binding is not None:
                    binding.verify_publication(stage.root, directory=directory)
                if generated is not None and generated.previous is not None:
                    destination = destination_path.lstat()
                    if not stat.S_ISREG(destination.st_mode) or subtitle_file_version(destination) != generated.previous:
                        raise ValueError('字幕文件已改变，请重试')
                    mutation_checkpoint(execution)
                    os.replace(source_path, destination_path)
                    return target
                mutation_checkpoint(execution)
                publish_exclusive(source_path, destination_path)
            return target
        value = self._work(stage.path, 'subtitle-publish', publish, execution)
        assert isinstance(value, Path)
        return value

    def discard(self, stage: SubtitleStage) -> None:
        # Cleanup owns only the random stage, runs without the revoked task, and
        # cannot hold SQLite. An unavailable NAS may retain this owned temp file.
        with contextlib.suppress(Exception):
            self.guard._run(stage.path, ('subtitle-stage-cleanup',), 8, lambda: self._discard_direct(stage))

    def remove_local(
        self, path: Path, root: Path, identity: SubtitleFileVersion, *,
        execution: ExecutionControl, authorize: Callable[[], None], target_version: FileVersion | None = None,
    ) -> None:
        def remove() -> None:
            def check_file(pinned: Path) -> os.stat_result:
                current = pinned.lstat()
                if not (stat.S_ISREG(current.st_mode) or stat.S_ISLNK(current.st_mode)):
                    raise ValueError('invalid subtitle file')
                if subtitle_file_version(current) != identity:
                    raise ValueError('字幕文件已改变，请重试')
                if stat.S_ISLNK(current.st_mode):
                    path.resolve(strict=True).relative_to(root)
                if target_version is not None and subtitle_file_version(pinned.stat()) != target_version:
                    raise ValueError('字幕文件已改变，请重试')
                return current

            with self._target(root, path, execution) as (directory, check_scope):
                pinned = directory / path.name
                original = check_file(pinned)
                mutation_checkpoint(execution)
                authorize()
                check_scope()
                if subtitle_file_version(check_file(pinned)) != subtitle_file_version(original):
                    raise ValueError('字幕文件已改变，请重试')
                mutation_checkpoint(execution)
                pinned.unlink()
        self._work(path, 'subtitle-delete', remove, execution)
