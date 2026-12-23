"""File coordination shared by SQLite stores, publishing and job execution."""
from __future__ import annotations

import errno
import importlib
import math
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import BinaryIO


class LockBusy(TimeoutError):
    """Contention, distinct from an I/O failure opening or locking the file."""


class ProcessFileRLock:
    """A small re-entrant lock shared by threads and sibling service processes."""

    def __init__(self, path: Path, timeout: float = 30.0, *, blocking: bool = True):
        self.path = path
        if not math.isfinite(timeout) or timeout < 0 or timeout > threading.TIMEOUT_MAX:
            raise ValueError("file lock timeout must be finite and within the thread wait range")
        self.timeout = timeout
        self.blocking = blocking
        self._thread_lock = threading.RLock()
        self._local = threading.local()

    def __enter__(self) -> ProcessFileRLock:
        return self._enter(self.blocking)

    @contextmanager
    def nonblocking(self) -> Iterator[ProcessFileRLock]:
        """Try once without changing the policy for other callers of this instance."""
        self._enter(False)
        try:
            yield self
        finally:
            self._leave()

    def _enter(self, blocking: bool) -> ProcessFileRLock:
        # A thread and another process may both contend during one call.
        # Spend one monotonic wait budget across both locks.
        timeout = self.timeout if blocking else 0.0
        deadline = time.monotonic() + timeout
        if not self._thread_lock.acquire(timeout=timeout):
            raise LockBusy(f"lock is already owned: {self.path}")
        depth = int(getattr(self._local, "depth", 0))
        if depth == 0:
            handle = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                handle = self.path.open("a+b")
                self._acquire_file(handle, deadline)
            except BaseException:
                try:
                    if handle is not None:
                        handle.close()
                finally:
                    self._thread_lock.release()
                raise
            self._local.handle = handle
        self._local.depth = depth + 1
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._leave()

    def _leave(self) -> None:
        depth = int(getattr(self._local, "depth", 1)) - 1
        self._local.depth = depth
        try:
            if depth == 0:
                handle = self._local.handle
                try:
                    self._release_file(handle)
                finally:
                    handle.close()
                    del self._local.handle
        finally:
            self._thread_lock.release()

    def _acquire_file(self, handle: BinaryIO, deadline: float) -> None:
        if os.name == "nt":
            handle.seek(0)
            if handle.read(1) == b"":
                handle.write(b"\0")
                handle.flush()

        delay = 0.001
        while True:
            try:
                self._try_file(handle)
                return
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LockBusy(f"lock is already owned: {self.path}")
            time.sleep(min(delay, remaining))
            delay = min(2 * delay, 0.05)
            if time.monotonic() >= deadline:
                raise LockBusy(f"timed out waiting for lock: {self.path}")

    @staticmethod
    def _try_file(handle: BinaryIO) -> None:
        if os.name == "nt":
            msvcrt = importlib.import_module("msvcrt")
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _release_file(handle: BinaryIO) -> None:
        if os.name != "nt":
            fcntl = importlib.import_module("fcntl")
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return
        msvcrt = importlib.import_module("msvcrt")

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
