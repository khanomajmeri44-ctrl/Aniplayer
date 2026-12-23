"""Runtime lifetime fence composed with request/job execution ownership."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ..capabilities.external import ContextExternalExecution


class RuntimeExecution(ContextExternalExecution):
    def __init__(self) -> None:
        self._stopped = threading.Event()
        self._condition = threading.Condition()
        self._local = threading.local()
        self._in_flight = 0

    def begin_shutdown(self) -> None:
        if getattr(self._local, 'depth', 0):
            raise RuntimeError('runtime shutdown cannot run inside a business write')
        with self._condition:
            self._stopped.set()
            while self._in_flight:
                self._condition.wait()

    def checkpoint(self) -> None:
        if self._stopped.is_set() and not getattr(self._local, 'depth', 0):
            raise InterruptedError('runtime is closing')
        super().checkpoint()

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if getattr(self._local, 'depth', 0):
                time.sleep(min(0.1, remaining))
            else:
                self._stopped.wait(min(0.1, remaining))

    @contextmanager
    def write_scope(self) -> Iterator[None]:
        """Admit a short write without holding a mutex across domain locks.

        Nested writes belong to the already admitted outer operation. Shutdown
        closes admissions and drains those operations before disposing owners.
        This lifetime-only scope does not re-enter a job ContextVar commit.
        """
        with self._condition:
            depth = getattr(self._local, 'depth', 0)
            if depth == 0:
                if self._stopped.is_set():
                    raise InterruptedError('runtime is closing')
                self._in_flight += 1
            self._local.depth = depth + 1
        try:
            yield
        finally:
            with self._condition:
                self._local.depth -= 1
                if self._local.depth == 0:
                    self._in_flight -= 1
                    self._condition.notify_all()

    def commit(self, callback: Callable[[], None]) -> None:
        def admitted() -> None:
            with self.write_scope():
                callback()
        # Job generation validation runs before admission. No lifecycle mutex
        # is held while entering a task lock or invoking business callbacks.
        super().commit(admitted)
