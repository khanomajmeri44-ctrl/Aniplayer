"""Small shared foreground signal; never scan every historical HLS session."""
from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_storage import MediaStorageBusy, MediaStorageHang
from .files import GuardedMediaFiles
from .ports import MediaFiles

_LOG = logging.getLogger('uvicorn.error.playback_activity')


class ForegroundPlaybackActivity:
    def __init__(self, path: Path, *, files: MediaFiles | None = None,
                 execution: ExecutionControl | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if not path.is_absolute():
            raise ValueError('foreground activity requires an owned absolute path')
        self.path = path
        self.files = files if files is not None else GuardedMediaFiles()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.monotonic = monotonic
        self._lock = threading.Lock()
        self._last_touch = float('-inf')
        self._last_check = float('-inf')
        self._active = True

    def _stream_descriptor(self) -> int:
        descriptor = os.open(str(self.path) + '.streams',
                             os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise OSError('invalid foreground stream lease')
        return descriptor

    @contextmanager
    def streaming(self) -> Iterator[None]:
        """Retain shared ownership through slow reads and socket backpressure."""
        self.touch()
        descriptor = None
        try:
            if os.name == 'posix':
                import fcntl

                try:
                    descriptor = self._stream_descriptor()
                    fcntl.flock(descriptor, fcntl.LOCK_SH)
                except OSError as error:
                    _LOG.warning('Foreground stream signal unavailable type=%s', type(error).__name__)
            yield
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _stream_active(self) -> bool:
        import fcntl

        descriptor = self._stream_descriptor()
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
        finally:
            os.close(descriptor)

    def touch(self) -> None:
        self.execution.checkpoint()
        if os.name != 'posix':
            return
        with self._lock:
            now = self.monotonic()
            if now - self._last_touch < 1:
                return
            def write() -> None:
                descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                        raise OSError('invalid foreground activity file')
                    os.utime(descriptor, None)
                finally:
                    os.close(descriptor)
            try:
                self.execution.commit(write)
            except OSError as error:
                # An optional optimization must not turn playback into an error.
                _LOG.warning('Foreground activity signal unavailable type=%s', type(error).__name__)
            else:
                self._last_touch = now

    def active(self) -> bool:
        self.execution.checkpoint()
        if os.name != 'posix':
            return True
        with self._lock:
            now = self.monotonic()
            if now - self._last_check < 0.25:
                return self._active
            try:
                if self._stream_active():
                    self._active = True
                else:
                    value = self.files.stat(self.path)
                    self._active = not stat.S_ISREG(value.st_mode) or time.time() - value.st_mtime < 30
            except FileNotFoundError:
                self._active = False
            except (OSError, MediaStorageBusy, MediaStorageHang):
                self._active = True
            self.execution.checkpoint()
            self._last_check = now
            return self._active
