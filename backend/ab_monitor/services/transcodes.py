from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..capabilities.transcodes import TranscodeCapabilities

LOG = logging.getLogger(__name__)
TRANSCODE_KEY_RE = re.compile(r"[a-f0-9]{64}")
CLIENT_ID_RE = re.compile(r"[A-Za-z0-9._:-]{8,128}")


def normalize_transcode_client_id(value: Any) -> str:
    client_id = str(value or "").strip()
    if not client_id:
        return ""
    if not CLIENT_ID_RE.fullmatch(client_id):
        raise ValueError("invalid transcode client id")
    return client_id


class TranscodeSupervisor:
    """Owns playback leases and reaps FFmpeg processes abandoned by clients."""

    def __init__(
        self,
        capabilities: TranscodeCapabilities,
        *,
        idle_seconds: float = 45.0,
        interval_seconds: float = 5.0,
        startup_grace_seconds: float = 10.0,
        cache_max_bytes: int = 20 * 1024**3,
        cache_max_age_seconds: float = 14 * 24 * 60 * 60,
        cache_cleanup_seconds: float = 10 * 60,
        failed_cache_grace_seconds: float = 60 * 60,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.capabilities = capabilities
        self.idle_seconds = max(10.0, float(idle_seconds))
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.startup_grace_seconds = max(0.0, float(startup_grace_seconds))
        self.cache_max_bytes = max(2 * 1024**3, int(cache_max_bytes))
        self.cache_max_age_seconds = max(60.0, float(cache_max_age_seconds))
        self.cache_cleanup_seconds = max(60.0, float(cache_cleanup_seconds))
        self.failed_cache_grace_seconds = max(60.0, float(failed_cache_grace_seconds))
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.RLock()
        self._activity: dict[str, float] = {}
        self._leases: dict[str, dict[str, float]] = {}
        self._started_at = self.clock()
        self._last_cache_cleanup = 0.0
        self._closing = False
        self._starting = 0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self.reconcile_stale_statuses()
            self.cleanup_cache_once(force=True)
            self._thread = threading.Thread(
                target=self._run,
                name="transcode-supervisor",
                daemon=True,
            )
            self._thread.start()

    def begin_shutdown(self) -> None:
        with self._lock:
            self._closing = True
        self._stop_event.set()

    def shutdown(self) -> None:
        self.begin_shutdown()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(2.0, self.interval_seconds + 1.0))
        for key in self._active_keys():
            try:
                self.capabilities.stop({"key": key, "stop_reason": "service shutdown"})
            except Exception:
                LOG.exception("failed to stop transcode during shutdown key=%s", key)
        with self._lock:
            self._activity.clear()
            self._leases.clear()
            self._thread = None

    def register(self, key: str, client_id: Any = None) -> bool:
        client = normalize_transcode_client_id(client_id)
        now = self.clock()
        with self._lock:
            if self._closing:
                return False
            self._activity[key] = now
            if client:
                self._leases.setdefault(key, {})[client] = now
            return True

    @contextmanager
    def starting(self) -> Iterator[None]:
        """Prevent the reaper from racing FFmpeg startup before its lease key is known."""
        with self._lock:
            if self._closing:
                raise RuntimeError("transcode service is shutting down")
            self._starting += 1
        try:
            yield
        finally:
            with self._lock:
                self._starting = max(0, self._starting - 1)

    def touch(self, key: str, client_id: Any = None) -> bool:
        return self.register(key, client_id)

    def release(self, key: str, client_id: Any) -> bool:
        """Release one lease and return whether another live client still owns the key."""
        client = normalize_transcode_client_id(client_id)
        now = self.clock()
        with self._lock:
            leases = self._leases.get(key)
            if leases is not None and client:
                leases.pop(client, None)
            self._prune_leases_locked(key, now)
            return bool(self._leases.get(key))

    def forget(self, key: str) -> None:
        with self._lock:
            self._activity.pop(key, None)
            self._leases.pop(key, None)

    def client_count(self, key: str) -> int:
        now = self.clock()
        with self._lock:
            self._prune_leases_locked(key, now)
            return len(self._leases.get(key, {}))

    def held_exclusively_by(self, key: str, client_id: Any) -> bool:
        """True when ``client_id`` is the only live lease holder of ``key``.

        Full-slot replacement relies on this: a switching client may free its
        own slot, but never one another viewer is still watching.
        """
        client = normalize_transcode_client_id(client_id)
        if not client:
            return False
        now = self.clock()
        with self._lock:
            self._prune_leases_locked(key, now)
            leases = self._leases.get(key) or {}
            return set(leases) == {client}

    def exclusive_keys(self, client_id: Any) -> list[str]:
        """Active transcode keys exclusively held by ``client_id``, oldest first."""
        client = normalize_transcode_client_id(client_id)
        if not client:
            return []
        active = self._active_keys()
        now = self.clock()
        owned: list[tuple[float, str]] = []
        with self._lock:
            for key in active:
                self._prune_leases_locked(key, now)
                leases = self._leases.get(key) or {}
                if set(leases) == {client}:
                    owned.append((leases[client], key))
        owned.sort()
        return [key for _, key in owned]

    def holders(self, key: str) -> set[str]:
        now = self.clock()
        with self._lock:
            self._prune_leases_locked(key, now)
            return set(self._leases.get(key) or ())

    def reap_once(self) -> list[str]:
        now = self.clock()
        active = self._active_keys()
        reaped: list[str] = []
        with self._lock:
            tracked = set(self._activity) | set(self._leases)
            for key in tracked:
                self._prune_leases_locked(key, now)
                if key not in active and not self._leases.get(key):
                    self._activity.pop(key, None)
                    self._leases.pop(key, None)
            stale: list[str] = []
            for key in active:
                self._prune_leases_locked(key, now)
                lease_times = self._leases.get(key, {}).values()
                last_seen = max([self._activity.get(key, 0.0), *lease_times])
                if self._closing:
                    stale.append(key)
                elif last_seen <= 0:
                    if self._starting <= 0 and now - self._started_at >= self.startup_grace_seconds:
                        stale.append(key)
                elif now - last_seen >= self.idle_seconds:
                    stale.append(key)
        for key in stale:
            try:
                result = self.capabilities.stop(
                    {"key": key, "stop_reason": "playback lease expired"}
                )
                if result.get("stopped") or result.get("status") in {"stopped", "idle"}:
                    reaped.append(key)
            except Exception:
                LOG.exception("failed to reap idle transcode key=%s", key)
            finally:
                self.forget(key)
        return reaped

    def cleanup_cache_once(self, *, force: bool = False) -> dict[str, int]:
        """Remove stale and least-recently-written HLS variants without touching live leases."""
        now_monotonic = self.clock()
        with self._lock:
            if not force and now_monotonic - self._last_cache_cleanup < self.cache_cleanup_seconds:
                return {"removed": 0, "bytes_removed": 0, "bytes_kept": 0}
            if self._starting:
                # A start may have re-created a directory whose old on-disk state
                # (stale mtime, terminal status.json) still looks removable. The
                # new key is not registered as a lease yet, so the protected set
                # cannot see it; defer this pass instead of rmtree-ing under it.
                return {"removed": 0, "bytes_removed": 0, "bytes_kept": 0}
            self._last_cache_cleanup = now_monotonic
            now = self.wall_clock()
            for key in list(self._leases):
                self._prune_leases_locked(key, now_monotonic)
            protected = {key for key, leases in self._leases.items() if leases}
        protected.update(self._active_keys())

        root = Path(self.capabilities.directory())
        try:
            directories = [
                entry
                for entry in root.iterdir()
                if entry.is_dir() and TRANSCODE_KEY_RE.fullmatch(entry.name)
            ][:5000]
        except OSError:
            return {"removed": 0, "bytes_removed": 0, "bytes_kept": 0}

        candidates: list[tuple[float, int, Path, str]] = []
        total_bytes = 0
        for directory in directories:
            size = 0
            latest = 0.0
            try:
                for entry in directory.iterdir():
                    if not entry.is_file():
                        continue
                    stat = entry.stat()
                    size += stat.st_size
                    latest = max(latest, stat.st_mtime)
            except OSError:
                continue
            total_bytes += size
            state = ""
            try:
                raw = json.loads((directory / "status.json").read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    state = str(raw.get("status") or "")
            except (OSError, ValueError, TypeError):
                pass
            candidates.append((latest, size, directory, state))

        removed = 0
        bytes_removed = 0

        def remove(directory: Path, size: int) -> bool:
            nonlocal removed, bytes_removed, total_bytes
            if directory.name in protected:
                return False
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                LOG.warning("failed to remove transcode cache directory=%s", directory, exc_info=True)
                return False
            removed += 1
            bytes_removed += size
            total_bytes = max(0, total_bytes - size)
            return True

        retained: list[tuple[float, int, Path, str]] = []
        terminal_states = {"failed", "stopped", "idle", "unknown", ""}
        for latest, size, directory, state in sorted(candidates):
            age = max(0.0, now - latest) if latest else self.cache_max_age_seconds + 1
            expired = age >= self.cache_max_age_seconds
            abandoned = state in terminal_states and age >= self.failed_cache_grace_seconds
            if (expired or abandoned) and remove(directory, size):
                continue
            retained.append((latest, size, directory, state))

        for _latest, size, directory, _state in retained:
            if total_bytes <= self.cache_max_bytes:
                break
            remove(directory, size)

        if removed:
            LOG.info(
                "cleaned transcode cache removed=%s bytes_removed=%s bytes_kept=%s protected=%s",
                removed,
                bytes_removed,
                total_bytes,
                len(protected),
            )
        return {"removed": removed, "bytes_removed": bytes_removed, "bytes_kept": total_bytes}

    def reconcile_stale_statuses(self) -> int:
        root = Path(self.capabilities.directory())
        try:
            status_paths = list(root.glob("*/status.json"))[:2000]
        except OSError:
            return 0
        changed = 0
        for status_path in status_paths:
            key = status_path.parent.name
            if not TRANSCODE_KEY_RE.fullmatch(key):
                continue
            try:
                raw = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(raw, dict):
                continue
            state = str(raw.get("status") or "")
            if state in {"running", "stopping"} and not self.capabilities.process_running(key, raw):
                final = self.capabilities.read_status(key)
                final.update(
                    {
                        "status": "stopped",
                        "ready": False,
                        "stopped": True,
                        "stopped_at": final.get("stopped_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "stop_reason": "recovered stale transcode state after service restart",
                    }
                )
                final.pop("error", None)
                self.capabilities.write_status(key, final)
                changed += 1
            elif state == "queued":
                raw.update(
                    {
                        "status": "idle",
                        "ready": False,
                        "stop_reason": "stale queue entry cleared after service restart",
                    }
                )
                self.capabilities.write_status(key, raw)
                changed += 1
        if changed:
            LOG.info("reconciled %s stale transcode status records", changed)
        return changed

    def _active_keys(self) -> set[str]:
        return self.capabilities.active_keys()

    def _prune_leases_locked(self, key: str, now: float) -> None:
        leases = self._leases.get(key)
        if not leases:
            self._leases.pop(key, None)
            return
        expired = [client for client, touched in leases.items() if now - touched >= self.idle_seconds]
        for client in expired:
            leases.pop(client, None)
        if not leases:
            self._leases.pop(key, None)

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_seconds):
            try:
                reaped = self.reap_once()
                if reaped:
                    LOG.info("reaped %s idle transcodes", len(reaped))
                self.cleanup_cache_once()
            except Exception:
                LOG.exception("transcode supervisor iteration failed")


def slots_exhausted(capabilities: TranscodeCapabilities) -> bool:
    """True when every realtime transcode slot is busy."""
    active = capabilities.active_keys()
    max_active = capabilities.max_active()
    return len(active) >= max_active


def release_exclusive_stale_leases(
    capabilities: TranscodeCapabilities,
    supervisor: TranscodeSupervisor,
    payload: dict[str, Any],
) -> list[str]:
    """Free slots the requester alone still holds when capacity is full.

    A client that switches profile/seek while every transcode slot is busy
    would otherwise queue behind its own keep-alive lease. Only keys with
    this exact client as the sole live holder are stopped; shared tasks and
    other users' tasks are never touched, and the replacement still goes
    through normal queueing afterwards. Returns the keys actually stopped.
    """
    client_id = normalize_transcode_client_id(payload.get("client_id"))
    if not client_id:
        return []
    raw_keys = payload.get("replace_keys")
    if not isinstance(raw_keys, (list, tuple)):
        return []
    candidates: list[str] = []
    for raw in raw_keys[:4]:
        key = str(raw or "").strip().lower()
        if TRANSCODE_KEY_RE.fullmatch(key) and key not in candidates:
            candidates.append(key)
    if not candidates or not slots_exhausted(capabilities):
        return []
    released: list[str] = []
    for key in candidates:
        if not supervisor.held_exclusively_by(key, client_id):
            continue
        try:
            status = capabilities.read_status(key)
            if str(status.get("status") or "") in {"failed", "stopped", "idle"}:
                continue
            result = capabilities.stop(
                {
                    "key": key,
                    "client_id": client_id,
                    "stop_reason": "client switched playback target while slots were full",
                }
            )
            if result.get("stopped") or result.get("status") == "stopped":
                released.append(key)
        except Exception:
            LOG.exception("failed to release exclusive transcode for replacement key=%s", key)
    return released
