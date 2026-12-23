"""Fixed operations on owned derived transcode cache and font metadata."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard, MediaStorageHang
from ..persistence.exclusive import rename_exclusive
from .files import media_file_version
from .font_rules import subtitle_font_catalog_stamp
from .transcode_input import TranscodeFileBinding, TranscodeInputChanged
from .transcode_input_fds import open_verified_transcode_file


class TranscodeLifecycleCache(Protocol):
    def ensure_session(self, key: str) -> None: ...
    def reset_session(self, key: str) -> None: ...
    def font_directory(self) -> Path: ...
    def subtitle_stat(self, path: Path) -> os.stat_result: ...
    def subtitle_link_target(self, link: TranscodeFileBinding) -> TranscodeFileBinding: ...
    def subtitle_text(self, binding: TranscodeFileBinding) -> str: ...
    def publish_styled_subtitle(self, key: str, render: Callable[[], str]) -> Path: ...
    def font_stamp(self) -> str: ...
    def process_identity(self, key: str) -> dict[str, Any] | None: ...
    def hardware_log(self, key: str) -> str: ...


class GuardedTranscodeLifecycleCache:
    def __init__(
        self,
        *,
        directory: Callable[[], Path],
        static_dir: Callable[[], Path],
        execution: ExecutionControl | None = None,
        guard: MediaStorageGuard = MEDIA_STORAGE_GUARD,
        timeout: float = 8.0,
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("invalid transcode cache timeout")
        self.directory, self.static_dir = directory, static_dir
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.guard, self.timeout = guard, timeout

    def _run(self, path: Path, operation: str, action: Callable[[Callable[[], None]], Any]) -> Any:
        self.execution.checkpoint()
        context, abandoned = copy_context(), threading.Event()
        deadline = time.monotonic() + self.timeout

        def check() -> None:
            self.execution.checkpoint()
            if abandoned.is_set() or time.monotonic() >= deadline:
                raise MediaStorageHang("转码缓存操作等待超时")

        try:
            value = self.guard._run(
                path,
                ("transcode-lifecycle-cache-" + operation, secrets.token_hex(16)),
                self.timeout,
                lambda: context.run(action, check),
                self.execution.checkpoint,
            )
            self.execution.checkpoint()
            return value
        except BaseException:
            abandoned.set()
            self.execution.checkpoint()
            raise

    def hardware_log(self, key: str) -> str:
        self._key(key)
        root = Path(self.directory())
        def read(check: Callable[[], None]) -> str:
            check()
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            parent = os.open(root / key, flags | getattr(os, 'O_DIRECTORY', 0))
            try:
                descriptor = os.open('ffmpeg.log', flags, dir_fd=parent)
            finally:
                os.close(parent)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise OSError('invalid hardware diagnostic file')
                stream.seek(max(0, info.st_size - 32768))
                data = stream.read(32768)
            check()
            return data.decode('utf-8', 'replace')
        result: str = self._run(root / key, 'hardware-log', read)
        return result

    def _session(self, root: Path, key: str) -> Path:
        base = root.resolve()
        target = (base / key).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            raise ValueError("转码目录无效") from None
        return target

    @staticmethod
    def _key(key: str) -> None:
        if not re.fullmatch("[a-f0-9]{64}", key or ""):
            raise ValueError("转码 key 无效")

    def ensure_session(self, key: str) -> None:
        self._key(key)
        self.execution.checkpoint()
        root = Path(self.directory())

        def ensure(check: Callable[[], None]) -> None:
            check()
            target = self._session(root, key)
            check()
            target.mkdir(parents=True, exist_ok=True)
            check()
            self._session(root, key)

        self._run(root / key, "ensure", ensure)

    def reset_session(self, key: str) -> None:
        self._key(key)
        self.execution.checkpoint()
        root = Path(self.directory())

        def reset(check: Callable[[], None]) -> None:
            check()
            target = self._session(root, key)
            check()
            target.mkdir(parents=True, exist_ok=True)
            check()
            before = target.stat()
            descriptor = None
            try:
                if os.name == "posix":
                    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
                    opened = os.fstat(descriptor)
                    if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                        raise ValueError("转码目录已变化")
                names = os.listdir(descriptor if descriptor is not None else target)
                check()
                # Retain the generation receipt while an old playlist may
                # still be opened. A failed removal aborts the new generation.
                for name in sorted(names, key=lambda value: value == "status.json"):
                    if not (
                        name in {"index.m3u8", "status.json", "ffmpeg.log"}
                        or re.fullmatch(r"seg_.*\.ts|stream_.*\.m3u8", name)
                    ):
                        continue
                    check()
                    current = target.stat()
                    if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino) or self._session(
                        root, key
                    ) != target:
                        raise ValueError("转码目录已变化")
                    # Only a leaf entry from this opened, initially owned session
                    # directory can be removed. A symlink's target is untouched.
                    with contextlib.suppress(FileNotFoundError):
                        if descriptor is not None:
                            os.unlink(name, dir_fd=descriptor)
                        else:
                            (target / name).unlink()
                    check()
            finally:
                if descriptor is not None:
                    os.close(descriptor)

        self._run(root / key, "reset", reset)

    def font_directory(self) -> Path:
        self.execution.checkpoint()
        root = Path(self.static_dir())

        def prepare(check: Callable[[], None]) -> Path:
            check()
            base = root.resolve()
            target = (base / "fonts").resolve()
            try:
                target.relative_to(base)
            except ValueError:
                raise ValueError("字体目录无效") from None
            check()
            target.mkdir(parents=True, exist_ok=True)
            check()
            (base / "fonts").resolve().relative_to(base)
            return target

        result: Path = self._run(root / "fonts", "font-directory", prepare)
        return result

    def subtitle_stat(self, path: Path) -> os.stat_result:
        def read(check: Callable[[], None]) -> os.stat_result:
            check()
            value = path.lstat()
            check()
            return value

        result: os.stat_result = self._run(path, "subtitle-stat", read)
        return result

    def subtitle_link_target(self, link: TranscodeFileBinding) -> TranscodeFileBinding:
        def resolve(check: Callable[[], None]) -> TranscodeFileBinding:
            check()
            parent = link.path.parent.resolve(strict=True)
            try:
                target = link.path.resolve(strict=True)
            except RuntimeError:
                raise TranscodeInputChanged(subtitle=True) from None
            if not target.is_relative_to(parent):
                raise TranscodeInputChanged(subtitle=True)
            observed = target.lstat()
            check()
            if (not stat.S_ISREG(observed.st_mode) or media_file_version(link.path.lstat()) != link.version
                    or link.path.resolve(strict=True) != target):
                raise TranscodeInputChanged(subtitle=True)
            return TranscodeFileBinding(target, media_file_version(observed))

        result: TranscodeFileBinding = self._run(link.path, "subtitle-target", resolve)
        return result

    def subtitle_text(self, binding: TranscodeFileBinding) -> str:
        def read(check: Callable[[], None]) -> str:
            with contextlib.ExitStack() as resources:
                fd = open_verified_transcode_file(binding, resources, check, subtitle=True)
                with os.fdopen(fd, "rb", closefd=False) as source:
                    data = source.read(binding.version[2] + 1)
                check()
                if len(data) != binding.version[2] or media_file_version(os.fstat(fd)) != binding.version:
                    raise TranscodeInputChanged(subtitle=True)
            return data.decode("utf-8", errors="replace")

        result: str = self._run(binding.path, "subtitle-text", read)
        return result

    def publish_styled_subtitle(self, key: str, render: Callable[[], str]) -> Path:
        self._key(key)
        root = Path(self.directory())

        def publish(check: Callable[[], None]) -> Path:
            check()
            directory = root.resolve() / "_styled_subs"
            directory.mkdir(parents=True, exist_ok=True)
            if directory.resolve(strict=True) != directory:
                raise ValueError("转码字幕缓存目录无效")
            target = directory / (key + ".ass")
            if target.is_file():
                return target
            text = render()
            check()
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                                 prefix=".style-", suffix=".tmp", delete=False) as output:
                    temporary = Path(output.name)
                    output.write(text)
                check()
                if directory.resolve(strict=True) != directory:
                    raise ValueError("转码字幕缓存目录已变化")
                with contextlib.suppress(FileExistsError):
                    rename_exclusive(temporary, target, allow_link=True)
                return target
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)

        result: Path = self._run(root / "_styled_subs" / key, "publish-styled-subtitle", publish)
        return result

    def process_identity(self, key: str) -> dict[str, Any] | None:
        self._key(key)
        self.execution.checkpoint()
        root = Path(self.directory())

        def read(check: Callable[[], None]) -> dict[str, Any] | None:
            check()
            directory = self._session(root, key)
            path = directory / "status.json"
            before_directory, before = directory.stat(), path.lstat()
            check()
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError("转码状态文件已变化")
                data = bytearray()
                while True:
                    check()
                    part = os.read(descriptor, 65536)
                    if not part:
                        break
                    data.extend(part)
                    if len(data) > 1048576:
                        raise ValueError("转码状态文件过大")
                check()
                after_directory, after = directory.stat(), path.lstat()
                if (
                    (after_directory.st_dev, after_directory.st_ino)
                    != (before_directory.st_dev, before_directory.st_ino)
                    or (after.st_dev, after.st_ino) != (opened.st_dev, opened.st_ino)
                    or self._session(root, key) != directory
                ):
                    raise ValueError("转码状态文件已变化")
                value = json.loads(data)
                identity = value.get("_process_identity") if isinstance(value, dict) else None
                check()
                return identity if isinstance(identity, dict) else None
            finally:
                os.close(descriptor)

        # The outer status writer owns the status.json flight. This fixed
        # observation has its own guard key, so publication never waits on
        # its own single-file writer or on another caller's execution scope.
        result: dict[str, Any] | None = self._run(root / key / ".status-identity-check", "identity", read)
        return result

    def font_stamp(self) -> str:
        self.execution.checkpoint()
        directory = Path(self.static_dir()) / "fonts"

        def read(check: Callable[[], None]) -> str:
            check()
            value = subtitle_font_catalog_stamp(directory)
            check()
            return value

        result: str = self._run(directory, "font-stamp", read)
        return result
