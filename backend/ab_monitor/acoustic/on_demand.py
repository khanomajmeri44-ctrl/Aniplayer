"""Runtime-owned admission and cancellation for interactive song recognition."""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable

LOG = logging.getLogger("uvicorn.error.aniplayer.acoustic")
Work = Callable[[threading.Event], None]


class OnDemandQueue:
    """One file at a time. Each file already runs parallel audio probes internally."""

    def __init__(self, *, capacity: int = 9) -> None:
        if capacity < 1:
            raise ValueError("capacity must include the active request")
        self._capacity = capacity
        self._condition = threading.Condition()
        self._stopping = threading.Event()
        self._pending: OrderedDict[str, Work] = OrderedDict()
        self._active: str | None = None
        self._worker: threading.Thread | None = None

    def contains(self, key: str) -> bool:
        with self._condition:
            return key == self._active or key in self._pending

    def submit(self, key: str, run: Work) -> bool:
        with self._condition:
            if self._stopping.is_set() or self.contains(key):
                return False
            if len(self._pending) + int(self._active is not None) >= self._capacity:
                return False
            if self._worker is None:
                worker = threading.Thread(target=self._drain, name="acoustic-on-demand", daemon=True)
                try:
                    worker.start()
                except (RuntimeError, OSError) as exc:
                    LOG.warning("could not start acoustic worker type=%s", type(exc).__name__)
                    return False
                self._worker = worker
            self._pending[key] = run
            self._condition.notify()
            return True

    def _drain(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or self._stopping.is_set())
                if self._stopping.is_set():
                    return
                self._active, run = self._pending.popitem(last=False)
            try:
                run(self._stopping)
            except InterruptedError:
                if not self._stopping.is_set():
                    LOG.info("on-demand acoustic task withdrawn")
            except Exception as exc:
                LOG.warning("on-demand acoustic task failed type=%s", type(exc).__name__)
            finally:
                del run
                with self._condition:
                    self._active = None

    def close(self) -> None:
        with self._condition:
            self._stopping.set()
            self._pending.clear()
            self._condition.notify_all()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join()
