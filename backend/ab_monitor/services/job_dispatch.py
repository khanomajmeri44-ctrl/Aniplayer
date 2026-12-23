from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from ..jobs.execution import ExecutionScope, dispatch_scope

JobHandler = Callable[[str, dict[str, Any]], None]
LOG = logging.getLogger('ab_monitor.job_dispatch')


def claim_dispatch_lease(repository: Any, key: str, owner: str, seconds: float) -> bool:
    """A busy writer leaves the job queued. Lease-only adapters retain their API."""
    claim = getattr(repository, "try_acquire_lease", None)
    if not callable(claim):
        claim = repository.acquire_lease
    return bool(claim(key, owner, seconds))


class JobHandlerRegistry:
    """Small explicit dispatch boundary for persistent background jobs."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, job_type: str, handler: JobHandler) -> None:
        normalized = str(job_type).strip()
        if not normalized:
            raise ValueError('job type must not be empty')
        if not callable(handler):
            raise ValueError('job handler must be callable')
        if normalized in self._handlers:
            raise ValueError(f'duplicate job handler: {normalized}')
        self._handlers[normalized] = handler

    def supports(self, job: dict[str, Any]) -> bool:
        return str(job.get('type') or '') in self._handlers

    def dispatch(self, job: dict[str, Any]) -> bool:
        handler = self._handlers.get(str(job.get('type') or ''))
        job_id = str(job.get('id') or '')
        if handler is None or not job_id:
            return False
        handler(job_id, job)
        return True

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(self._handlers)


class ThreadedJobDispatcher:
    """Persistent handlers run off the Worker loop with revocable claims.

    User cancellation stays in the task record and domain execution stages.
    Worker shutdown or lease loss revokes the dispatch scope immediately,
    including while a transport is blocked, so its old token cannot write later.
    """

    def __init__(self, repository: Any, owner: str, *, lease_seconds: float = 120.0,
                 keepalive_seconds: float = 30.0, worker_stop: threading.Event | None = None) -> None:
        if lease_seconds <= 0 or keepalive_seconds <= 0:
            raise ValueError('lease and keepalive intervals must be positive')
        self.repository = repository
        self.owner = owner
        self.lease_seconds = lease_seconds
        self.keepalive_seconds = keepalive_seconds
        self.worker_stop = worker_stop
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._inflight: set[str] = set()
        self._threads: dict[str, threading.Thread] = {}
        self._scopes: dict[str, ExecutionScope] = {}

    def inflight(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._inflight))

    def stop(self) -> None:
        """Close admission and revoke all current claims without joining I/O."""
        self._stopping.set()
        with self._lock:
            scopes = list(self._scopes.values())
        # The control thread must not wait for a claim-store lock. Domain
        # checks reject stopped scopes immediately; keepers invalidate tokens
        # in the background, and exiting handlers finish the same cleanup.
        for scope in scopes:
            scope.stopped.set()

    def _stop_requested(self) -> bool:
        return self._stopping.is_set() or (self.worker_stop is not None and self.worker_stop.is_set())

    def _lease_owned(self, lease_key: str, lease_owner: str) -> bool:
        if self.repository is None:
            return True
        owned = getattr(self.repository, 'lease_owned', None)
        # Compatibility for lease-only test/adapter boundaries. Production
        # supplies the exact owner + expiry check, rather than reacquiring loss.
        return bool(owned(lease_key, lease_owner)) if callable(owned) else True

    def _release(self, lease_key: str, lease_owner: str) -> None:
        if self.repository is not None:
            try:
                self.repository.release_lease(lease_key, lease_owner)
            except Exception:
                LOG.exception('failed to release job-run lease key=%s', lease_key[:20])

    def dispatch(self, registry: JobHandlerRegistry, job: dict[str, Any]) -> bool:
        job_id = str(job.get('id') or '')
        if not job_id or not registry.supports(job):
            return False
        if self._stop_requested():
            self.stop()
            return False
        lease_key, lease_owner = f'job-run:{job_id}', f'{self.owner}:job:{job_id}'
        with self._lock:
            if self._stop_requested() or job_id in self._inflight:
                return False
            # Reserve before SQL, so duplicate admission cannot steal/release
            # the live executor lease. No storage call holds the control lock.
            self._inflight.add(job_id)
        acquired, accepted = False, False
        try:
            if self.repository is not None:
                acquired = claim_dispatch_lease(self.repository, lease_key, lease_owner, self.lease_seconds)
                if not acquired:
                    return False
            with self._lock:
                if self._stop_requested():
                    return False
                scope = ExecutionScope(job_id)
                thread = threading.Thread(target=self._run,
                    args=(registry, job, job_id, lease_key, lease_owner, scope),
                    daemon=True, name=f'job-{job_id[-8:]}')
                self._threads[job_id] = thread
                self._scopes[job_id] = scope
                # Holding only the admission lock removes stop/join vs a not-
                # yet-started thread; no SQL or handler work occurs here.
                thread.start()
                accepted = True
            return True
        except Exception:
            LOG.exception('failed to start job executor job_id=%s', job_id[:12])
            return False
        finally:
            if not accepted:
                with self._lock:
                    abandoned_scope = self._scopes.pop(job_id, None)
                    if abandoned_scope is not None:
                        abandoned_scope.stopped.set()
                    self._inflight.discard(job_id)
                    self._threads.pop(job_id, None)
                if acquired:
                    self._release(lease_key, lease_owner)

    def _run(self, registry: JobHandlerRegistry, job: dict[str, Any], job_id: str,
             lease_key: str, lease_owner: str, scope: ExecutionScope) -> None:
        finished = threading.Event()
        keeper: threading.Thread | None = None

        def keepalive() -> None:
            next_renewal = time.monotonic() + self.keepalive_seconds
            while not finished.wait(min(.05, self.keepalive_seconds)):
                if self._stop_requested():
                    self.stop()
                    scope.revoke()
                    return
                if time.monotonic() < next_renewal:
                    continue
                try:
                    # An expired or stolen lease must never be reacquired by
                    # the old executor's renewable-owner compatibility path.
                    renew = getattr(self.repository, 'renew_lease', None)
                    if callable(renew):
                        renewed = bool(renew(lease_key, lease_owner, self.lease_seconds))
                    else:
                        # Lease-only adapter compatibility; StateRepository
                        # uses the atomic live-owner UPDATE above.
                        renewed = self._lease_owned(lease_key, lease_owner)
                        if renewed and self.repository is not None:
                            renewed = bool(self.repository.acquire_lease(lease_key, lease_owner, self.lease_seconds))
                except Exception:
                    LOG.exception('job-run lease renewal failed job_id=%s', job_id[:12])
                    renewed = False
                if not renewed:
                    scope.revoke()
                    LOG.warning('lost job-run lease job_id=%s', job_id[:12])
                    return
                next_renewal = time.monotonic() + self.keepalive_seconds

        try:
            if self._stop_requested() or not self._lease_owned(lease_key, lease_owner):
                scope.revoke()
                return
            keeper = threading.Thread(target=keepalive, daemon=True, name=f'job-lease-{job_id[-8:]}')
            keeper.start()
            with dispatch_scope(scope):
                if self._stop_requested() or scope.stopped.is_set():
                    scope.revoke()
                    return
                registry.dispatch(job)
        except InterruptedError:
            LOG.info('background execution stopped job_id=%s', job_id[:12])
        except Exception:
            LOG.exception('background job handler failed job_id=%s', job_id[:12])
        finally:
            finished.set()
            try:
                scope.revoke()
            except Exception:
                LOG.exception('failed to revoke exiting execution job_id=%s', job_id[:12])
            if keeper is not None and keeper.is_alive():
                keeper.join(timeout=2)
            self._release(lease_key, lease_owner)
            with self._lock:
                self._inflight.discard(job_id)
                self._threads.pop(job_id, None)
                self._scopes.pop(job_id, None)

    def join_idle(self, timeout: float) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=remaining)
