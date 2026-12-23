from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorage
from .rules import media_cache_key

_T = TypeVar("_T")
THUMBNAIL_RENDER_PERMITS = threading.Semaphore(2)


@dataclass(frozen=True, slots=True)
class ThumbnailConfiguration:
    cache_dir: Path
    ffmpeg_path: str


class ThumbnailUnavailable(RuntimeError):
    pass


class PlaybackThumbnailService:
    def __init__(
        self,
        *,
        configuration: Callable[[], ThumbnailConfiguration],
        video: Callable[[int, float, int, str], dict[str, Any]],
        trusted_path: Callable[[Path], bool],
        storage: Callable[[], MediaStorage] = lambda: MEDIA_STORAGE_GUARD,
        permits: threading.Semaphore = THUMBNAIL_RENDER_PERMITS,
        execution: ExecutionControl | None = None,
        wait_timeout: float = 2.0,
        admission_limit: int = 12,
    ) -> None:
        self.configuration, self.video, self.trusted_path, self.storage = configuration, video, trusted_path, storage
        self.permits = permits
        self.wait_timeout = wait_timeout
        self._admission = threading.BoundedSemaphore(admission_limit)
        self._targets: weakref.WeakValueDictionary[Path, threading.Semaphore] = weakref.WeakValueDictionary()
        self._guard = threading.Lock()
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    @contextmanager
    def _slot(self, semaphore: threading.Semaphore, deadline: float) -> Iterator[None]:
        while True:
            self.execution.checkpoint()
            remaining = max(0.0, deadline - time.monotonic())
            if semaphore.acquire(timeout=min(remaining, 0.1)):
                break
            if time.monotonic() >= deadline:
                raise ThumbnailUnavailable("封面生成排队中，请稍后重试")
        try:
            self.execution.checkpoint()
            yield
        finally:
            semaphore.release()

    def _command(
        self, storage: MediaStorage, command: list[str], source: Path, temporary: Path, timeout: float
    ) -> subprocess.CompletedProcess[bytes] | None:
        try:
            return self._observe(lambda: storage.run_thumbnail(command, source, temporary=temporary, timeout=timeout))
        except InterruptedError:
            raise
        except (OSError, subprocess.TimeoutExpired):
            return None

    def render(self, bangumi_id: int, episode: float, file: int = 0, width: int = 640, episode_kind: str = "tv") -> Path:
        return self._observe(lambda: self._render(bangumi_id, episode, file, width, episode_kind))

    def _render(self, bangumi_id: int, episode: float, file: int, width: int, episode_kind: str = "tv") -> Path:
        width = width if width in (160, 288, 480, 640) else 640
        selected = self._observe(lambda: self.video(bangumi_id, episode, file, episode_kind))
        storage = self._observe(self.storage)
        source = self._observe(lambda: storage.resolve_path(Path(selected["file"]["path"])))
        if not self._observe(lambda: self.trusted_path(source)):
            raise FileNotFoundError("video file not found")
        self._observe(lambda: storage.probe_readable(source))
        stat = self._observe(lambda: storage.stat_path(source))
        settings = self._observe(self.configuration)
        root = settings.cache_dir.resolve()
        self._observe(lambda: root.mkdir(parents=True, exist_ok=True))
        digest = media_cache_key(source, stat)[:32]
        target = root / (f"{digest}.jpg" if width == 640 else f"{digest}.w{width}.jpg")
        master = root / f"{digest}.jpg"
        if self._observe(target.is_file):
            return target
        # A grid can request an entire season in one burst. Bound waiting
        # callers separately from the two decoders to preserve ASGI workers.
        if not self._admission.acquire(blocking=False):
            raise ThumbnailUnavailable("封面生成排队中，请稍后重试")
        try:
            deadline = time.monotonic() + self.wait_timeout
            with self._guard:
                gate = self._targets.setdefault(target, threading.Semaphore(1))
            with self._slot(gate, deadline):
                if self._observe(target.is_file):
                    return target
                with self._slot(self.permits, deadline):
                    if self._observe(target.is_file):
                        return target
                    return self._generate(storage, settings, source, master, target, width, digest)
        finally:
            self._admission.release()

    def _generate(
        self, storage: MediaStorage, settings: ThumbnailConfiguration, source: Path,
        master: Path, target: Path, width: int, digest: str,
    ) -> Path:
        root = target.parent

        def ensure_current() -> None:
            if media_cache_key(source, self._observe(lambda: storage.stat_path(source)))[:32] != digest:
                raise ThumbnailUnavailable("片源已更新，请重新获取封面")

        def publish(temporary: Path) -> None:
            ensure_current()
            self._observe(lambda: self.execution.commit(lambda: os.replace(temporary, target)))

        ensure_current()
        if width < 640 and self._observe(master.is_file):
            temporary = root / f".{digest}.{os.getpid()}.{secrets.token_hex(4)}.w{width}.tmp.jpg"
            try:
                command = [
                    settings.ffmpeg_path,
                    "-v",
                    "error",
                    "-i",
                    str(master),
                    "-vf",
                    f"scale={width}:-2",
                    "-q:v",
                    "5",
                    "-y",
                    str(temporary),
                ]
                result = self._command(storage, command, master, temporary, 15)
                if result is not None and result.returncode == 0 and self._observe(temporary.is_file):
                    publish(temporary)
                    return target
            finally:
                temporary.unlink(missing_ok=True)
        temporary = root / f".{digest}.{os.getpid()}.{secrets.token_hex(4)}.tmp.jpg"
        try:
            command = [
                settings.ffmpeg_path,
                "-v",
                "error",
                "-i",
                str(source),
                "-vf",
                f"select=eq(n\\,47),scale={width}:-2",
                "-frames:v",
                "1",
                "-q:v",
                "3",
                "-y",
                str(temporary),
            ]
            result = self._command(storage, command, source, temporary, 45)
            if result is None or result.returncode != 0 or not self._observe(temporary.is_file):
                temporary.unlink(missing_ok=True)
                fallback = [
                    settings.ffmpeg_path,
                    "-v",
                    "error",
                    "-ss",
                    "2",
                    "-i",
                    str(source),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale={width}:-2",
                    "-q:v",
                    "3",
                    "-y",
                    str(temporary),
                ]
                result = self._command(storage, fallback, source, temporary, 45)
            if result is None or result.returncode != 0 or not self._observe(temporary.is_file):
                raise ThumbnailUnavailable("暂时无法生成剧集封面")
            publish(temporary)
            return target
        finally:
            temporary.unlink(missing_ok=True)
