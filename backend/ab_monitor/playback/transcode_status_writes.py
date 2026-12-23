"""Fixed transcode-state publication, with owned staging and a bounded caller wait."""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard, MediaStorageHang


def require_transcode_write_phase() -> None:
    if EXTERNAL_EXECUTION_CHECK.get() is not None:
        raise RuntimeError('Scoped transcode status publication requires a write phase')


class TranscodeStatusWrites(Protocol):
    def write(self, root: Path, key: str, value: dict[str, Any], *,
              authorize: Callable[[], None] = require_transcode_write_phase) -> None: ...


class GuardedTranscodeStatusWrites:
    def __init__(self, *, guard: MediaStorageGuard = MEDIA_STORAGE_GUARD,
                 timeout: float = 8.0, execution: ExecutionControl | None = None) -> None:
        self.guard = guard
        self.timeout = timeout
        self.execution = execution if execution is not None else ContextExternalExecution()

    def write(self, root: Path, key: str, value: dict[str, Any], *,
              authorize: Callable[[], None] = require_transcode_write_phase) -> None:
        if not re.fullmatch('[a-f0-9]{64}', key or ''):
            raise ValueError('转码 key 无效')
        # Serialization belongs to the caller. The producer owns immutable bytes,
        # its execution context and a nonce, never another caller's shared flight.
        payload = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
        self.execution.checkpoint()
        context = copy_context()
        deadline = time.monotonic() + self.timeout
        abandoned = threading.Event()
        def check() -> None:
            self.execution.checkpoint()
            if abandoned.is_set() or time.monotonic() >= deadline:
                raise MediaStorageHang('转码状态写入等待已超时')
        def publish() -> None:
            check()
            base = root.resolve()
            directory = (base / key).resolve()
            try:
                directory.relative_to(base)
            except ValueError:
                raise ValueError('转码目录无效') from None
            directory.mkdir(parents=True, exist_ok=True)
            check()
            before = directory.stat()
            flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            descriptor = os.open(directory, flags) if os.name == 'posix' else None
            name = '.transcode-status-' + secrets.token_hex(16) + '.tmp'
            stage = directory / name
            identity = None
            try:
                if descriptor is not None:
                    opened = os.fstat(descriptor)
                    if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                        raise ValueError('转码目录已变化')
                open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
                fd = (os.open(name, open_flags, 0o666, dir_fd=descriptor) if descriptor is not None
                    else os.open(stage, open_flags, 0o666))
                with os.fdopen(fd, 'wb') as handle:
                    info = os.fstat(handle.fileno())
                    identity = (info.st_dev, info.st_ino)
                    check()
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                check()
                current = directory.stat()
                if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError('转码目录已变化')
                directory.resolve(strict=True).relative_to(base)
                current_stage = stage.lstat()
                if not stat.S_ISREG(current_stage.st_mode) or (current_stage.st_dev, current_stage.st_ino) != identity:
                    raise ValueError('转码状态暂存文件已变化')
                # No SQLite commit callback spans filesystem I/O. Authorization
                # finishes before the syscall; a reclaimed context is checked again.
                authorize()
                check()
                current = directory.stat()
                if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError('转码目录已变化')
                try:
                    directory.resolve(strict=True).relative_to(base)
                except ValueError:
                    raise ValueError('转码目录无效') from None
                current_stage = (os.stat(name, dir_fd=descriptor, follow_symlinks=False) if descriptor is not None
                    else stage.lstat())
                if not stat.S_ISREG(current_stage.st_mode) or (current_stage.st_dev, current_stage.st_ino) != identity:
                    raise ValueError('转码状态暂存文件已变化')
                if descriptor is not None:
                    os.replace(name, 'status.json', src_dir_fd=descriptor, dst_dir_fd=descriptor)
                else:
                    os.replace(stage, directory / 'status.json')
                if descriptor is not None:
                    with contextlib.suppress(OSError):
                        os.fsync(descriptor)
                check()
            finally:
                if identity is not None:
                    with contextlib.suppress(FileNotFoundError, OSError):
                        info = (os.stat(name, dir_fd=descriptor, follow_symlinks=False) if descriptor is not None
                            else stage.lstat())
                        if (info.st_dev, info.st_ino) == identity:
                            if descriptor is not None:
                                os.unlink(name, dir_fd=descriptor)
                            else:
                                stage.unlink()
                if descriptor is not None:
                    os.close(descriptor)
        path = root / key / 'status.json'
        try:
            self.guard._run(path, ('transcode-status-write', secrets.token_hex(16)), self.timeout,
                            lambda: context.run(publish), self.execution.checkpoint)
        except BaseException:
            abandoned.set()
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
