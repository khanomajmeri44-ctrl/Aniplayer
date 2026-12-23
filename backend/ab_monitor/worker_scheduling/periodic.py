"""One serial, leased maintenance round; no unbounded executor queue."""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..capabilities.external import external_execution
from ..persistence.execution import background_write_control, completed_operation_receipts

LOG = logging.getLogger("ab_monitor.worker.maintenance")


class MaintenanceRepository(Protocol):
    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool: ...
    def release_lease(self, key: str, owner: str) -> None: ...
    def lease_owned(self, key: str, owner: str) -> bool: ...
    def renew_lease(self, key: str, owner: str, seconds: float) -> bool: ...
    def set_meta(self, key: str, value: str) -> None: ...
    def record_audit(self, request_id: str, actor_id: str | None, action: str, resource: str,
                     details: dict[str, Any]) -> None: ...


@dataclass(frozen=True, slots=True)
class PeriodicSpec:
    name: str
    handler: Callable[[], None]
    mode: str = "serial_threaded"
    concurrency_group: str = "maintenance"
    deadline_seconds: None = None
    stop_policy: str = "cooperative"

    def __post_init__(self) -> None:
        if not self.name.strip() or not callable(self.handler):
            raise ValueError("periodic work needs a name and callable")
        if (self.mode != "serial_threaded" or self.concurrency_group != "maintenance"
                or self.deadline_seconds is not None or self.stop_policy != "cooperative"):
            raise ValueError("invalid periodic execution policy")


class MaintenanceLane:
    lease_key = "worker-maintenance-round"

    def __init__(self, repository: MaintenanceRepository, owner: str, stop: threading.Event,
                 specs: tuple[PeriodicSpec, ...], *, lease_seconds: float = 120,
                 keepalive_seconds: float = 30) -> None:
        names = [spec.name for spec in specs]
        if len(set(names)) != len(names):
            raise ValueError("duplicate periodic execution policy")
        if not 0 < keepalive_seconds < lease_seconds:
            raise ValueError("maintenance renewal must precede expiry")
        self.repository, self.owner, self.stop_event, self.specs = repository, owner, stop, specs
        self.lease_seconds, self.keepalive_seconds = lease_seconds, keepalive_seconds
        self.lease_owner = ""
        self.thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._admission = threading.Lock()
        self._closed = threading.Event()
        self._revoked = threading.Event()
        self._state: dict[str, Any] = {"phase": "idle", "running": False}

    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            value = dict(self._state)
        if value.get("running"):
            value["phase_seconds"] = round(time.monotonic() - value["phase_started"], 3)
        value.pop("phase_started", None)
        return value

    def describe(self) -> list[dict[str, Any]]:
        return [{"name": s.name, "mode": s.mode, "concurrency_group": s.concurrency_group,
                 "deadline_seconds": s.deadline_seconds, "stop_policy": s.stop_policy} for s in self.specs]

    def _checkpoint(self) -> None:
        if self.stop_event.is_set() or self._closed.is_set() or self._revoked.is_set():
            raise InterruptedError("worker maintenance stopped")
        if not self.repository.lease_owned(self.lease_key, self.lease_owner):
            self._revoked.set()
            raise InterruptedError("worker maintenance lease lost")

    def _commit(self, callback: Callable[[], None]) -> None:
        self._checkpoint()
        callback()

    def _receipt(self, provider: str, operation: str, identity: str) -> None:
        # A successful external call can race stop/lease expiry. Preserve a
        # bounded, secret-free receipt without replacing another round's state.
        with background_write_control(None):
            self.repository.record_audit("maintenance-receipt:" + secrets.token_hex(12), None,
                "worker.external.accepted", "worker:maintenance",
                {"provider": provider, "operation": operation, "identity": identity[:160],
                 "round": self.lease_owner, "phase": self.snapshot()["phase"]})

    def tick(self) -> bool:
        with self._admission:
            return self._start_round()

    def _start_round(self) -> bool:
        if self.stop_event.is_set() or self._closed.is_set() or self.alive():
            return False
        owner = f"{self.owner}:maintenance:{secrets.token_hex(12)}"
        if not self.repository.acquire_lease(self.lease_key, owner, self.lease_seconds):
            return False
        self.lease_owner = owner
        self._revoked.clear()
        self.thread = threading.Thread(target=self._run, args=(owner,), daemon=True, name="worker-maintenance")
        try:
            self.thread.start()
        except BaseException:
            self.thread = None
            self.repository.release_lease(self.lease_key, owner)
            raise
        return True

    def _run(self, owner: str) -> None:
        keeper_stop = threading.Event()
        def keepalive() -> None:
            while not keeper_stop.wait(self.keepalive_seconds):
                if self.stop_event.is_set():
                    self._revoked.set()
                    return
                try:
                    valid = self.repository.renew_lease(self.lease_key, owner, self.lease_seconds)
                except Exception:
                    valid = False
                if not valid:
                    self._revoked.set()
                    return
        keeper = threading.Thread(target=keepalive, daemon=True, name="worker-maintenance-lease")
        durations: dict[str, float] = {}
        errors: dict[str, str] = {}
        try:
            keeper.start()
            with (external_execution(self._checkpoint, self._commit),
                  background_write_control(self._checkpoint), completed_operation_receipts(self._receipt)):
                for spec in self.specs:
                    self._checkpoint()
                    started = time.monotonic()
                    with self._lock:
                        self._state = {"phase": spec.name, "phase_started": started, "running": True,
                                       "durations": dict(durations), "errors": dict(errors)}
                    try:
                        spec.handler()
                        self._checkpoint()
                    except InterruptedError:
                        raise
                    except Exception as error:
                        # Business error messages can contain credentials/paths.
                        errors[spec.name] = type(error).__name__
                        LOG.warning("maintenance phase failed phase=%s error_type=%s", spec.name, type(error).__name__)
                    durations[spec.name] = round(time.monotonic() - started, 3)
        except InterruptedError:
            pass
        except Exception as error:
            errors["lane"] = type(error).__name__
        finally:
            keeper_stop.set()
            if keeper.ident is not None:
                keeper.join(timeout=0.1)
            with self._lock:
                self._state = {"phase": "idle", "running": False, "durations": durations,
                               "errors": errors, "stopped": self.stop_event.is_set() or self._revoked.is_set()}
            try:
                if self.repository.lease_owned(self.lease_key, owner):
                    self.repository.set_meta("maintenance_state", json.dumps(self.snapshot(), ensure_ascii=False))
            except Exception:
                LOG.warning("maintenance diagnostics write failed")
            finally:
                self.repository.release_lease(self.lease_key, owner)

    def stop(self) -> None:
        self._closed.set()
        self._revoked.set()

    def join(self, timeout: float) -> None:
        if self.thread is not None:
            self.thread.join(max(0, timeout))
