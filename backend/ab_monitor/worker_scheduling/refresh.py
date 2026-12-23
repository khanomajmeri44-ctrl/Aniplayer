"""Single-flight refresh with nonblocking result collection and a deadline."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from ..capabilities.external import external_execution
from ..capabilities.maintenance import StatusRefreshControl
from ..catalog.publication import observe_publication
from ..jobs.contracts import now_iso
from ..persistence.execution import background_write_control

LOG = logging.getLogger("ab_monitor.worker.refresh")


class MetadataWriter(Protocol):
    def set_meta(self, key: str, value: str) -> None: ...


class RefreshController:
    def __init__(self, refresh: StatusRefreshControl, repository: MetadataWriter, stop: threading.Event,
                 *, deadline_seconds: float = 180, monotonic: Callable[[], float] = time.monotonic,
                 clock: Callable[[], float] = time.time) -> None:
        if deadline_seconds <= 0:
            raise ValueError("refresh deadline must be positive")
        self.refresh, self.repository, self.stop_event = refresh, repository, stop
        self.deadline_seconds, self.monotonic, self.clock = deadline_seconds, monotonic, clock
        self.thread: threading.Thread | None = None
        self.last_refresh = 0.0
        self.started_at = 0.0
        self.started_wall = 0.0
        self._state_lock = threading.Lock()
        self._published = threading.Event()
        self._publishing = threading.Event()
        self._published_result: dict[str, Any] | None = None
        self._done = threading.Event()
        self._revoked = threading.Event()
        self._closed = threading.Event()
        self._requested = threading.Event()
        self._result: dict[str, Any] | None = None
        self._recorded = False

    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _checkpoint(self) -> None:
        if self.stop_event.is_set() or self._closed.is_set():
            raise InterruptedError("status refresh worker stopped")
        if not self._published.is_set() and (self._revoked.is_set() or self.monotonic() >= self.started_at + self.deadline_seconds):
            raise InterruptedError("status refresh deadline exceeded")

    def publication_started(self) -> None:
        with self._state_lock:
            self._publishing.set()

    def publication_accepted(self) -> None:
        # Called only after the catalog store transaction accepted publication.
        # Notification and context exit cannot reclassify this durable result.
        with self._state_lock:
            self._published_result = {"ok": True, "timed_out": False,
                                      "duration_seconds": round(self.monotonic() - self.started_at, 3)}
            self._published.set()

    def publication_finished(self) -> None:
        with self._state_lock:
            self._publishing.clear()

    def _commit(self, callback: Callable[[], None]) -> None:
        # No controller mutex may be held while a business write waits on SQL.
        # SQLite statement/commit checkpoints also fence delayed publication.
        self._checkpoint()
        callback()

    def _run(self) -> None:
        result: dict[str, Any] = {"ok": False, "timed_out": False}
        try:
            with observe_publication(self), external_execution(self._checkpoint, self._commit), background_write_control(self._checkpoint):
                self.refresh.run()
            error = self.refresh.error()
            result["ok"] = error is None
            if error is not None:
                # Error messages may contain URL credentials/provider secrets.
                category = str(error).split(":", 1)[0]
                result["error"] = (category if category.isidentifier() else "RefreshError") + ": refresh failed"
        except InterruptedError:
            result["timed_out"] = self.monotonic() >= self.started_at + self.deadline_seconds
            result["stopped"] = not result["timed_out"]
        except Exception as error:
            result["error"] = type(error).__name__ + ": refresh failed"
        finally:
            result["duration_seconds"] = round(self.monotonic() - self.started_at, 3)
            self._result = self._published_result if self._published.is_set() else result
            self._done.set()

    def _record(self, result: dict[str, Any]) -> None:
        if self._recorded:
            return
        record = {**result, "finished_at": now_iso()}
        try:
            self.repository.set_meta("refresh_state", json.dumps(record, ensure_ascii=False))
        except Exception:
            LOG.warning("refresh diagnostics write failed")
            return  # Retry metadata only; never rerun business work.
        self._recorded = True

    def tick(self) -> None:
        if self.thread is not None:
            now = self.monotonic()
            record = None
            # Only state transitions use this lock; no SQL or business callback.
            with self._state_lock:
                if self._published.is_set():
                    record = self._published_result or {"ok": True, "timed_out": False}
                elif self._done.is_set():
                    record = self._result or {"ok": False, "timed_out": False}
                elif now >= self.started_at + self.deadline_seconds:
                    self._revoked.set()
                    # Await acknowledgment if SQL passed its final admission
                    # checkpoint; otherwise publication will reject revocation.
                    if not self._publishing.is_set():
                        record = {"ok": False, "timed_out": True,
                                  "duration_seconds": round(now - self.started_at, 3)}
            if record is not None:
                self._record(record)
            if self.alive() or not self._recorded:
                return
        if self.stop_event.is_set() or self._closed.is_set():
            return
        interval = max(10, self.refresh.interval_seconds())
        requested = self._requested.is_set()
        if not requested and self.clock() - self.last_refresh < interval:
            return
        if self.refresh.begin() is False:
            return
        if requested:
            self._requested.clear()
        self.last_refresh = self.clock()
        self.started_at, self.started_wall = self.monotonic(), self.clock()
        self._published.clear()
        self._publishing.clear()
        self._published_result = None
        self._done.clear()
        self._revoked.clear()
        self._result, self._recorded = None, False
        self.thread = threading.Thread(target=self._run, daemon=True, name="status-refresh")
        try:
            self.thread.start()
        except BaseException:
            self.thread = None
            self.last_refresh = 0.0
            if requested:
                self._requested.set()
            self.refresh.abandon()
            raise

    def request_soon(self) -> None:
        """Ask the next idle controller tick to publish a new snapshot."""
        self._requested.set()

    def stop(self) -> None:
        self._closed.set()
        self._revoked.set()

    def join(self, timeout: float) -> None:
        if self.thread is not None:
            self.thread.join(max(0, timeout))
