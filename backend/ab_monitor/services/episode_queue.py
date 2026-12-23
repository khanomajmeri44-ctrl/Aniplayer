"""Keep freshly collected episodes at the front of the qB download queue.

The subscription engine appends every newly collected torrent to the BACK of qB's queue.
Behind a long-lived backlog (hundreds of queued tasks; dead swarms holding the
active download slots) a brand-new episode can sit at queue position #170
forever: the subscription looks broken even though collection worked, and the
user cannot re-subscribe because the dedup correctly reports "already
subscribed". This pass gives tasks that entered the queue recently one
priority bump, once per task. It never pauses, resumes, deletes, rechecks, or
force-starts anything, and a manual re-prioritisation by the user is never
undone because bumped hashes are remembered for a month.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from ..capabilities.episode_queue import EpisodeQueueRuntime

LOG = logging.getLogger("ab_monitor.episode_queue")

STATE_VERSION = 1
NAMESPACE = "episode_queue_priority"
LEASE_KEY = "episode-queue-priority"
FRESH_WINDOW_SECONDS = 48 * 60 * 60.0
BUMPED_TTL_SECONDS = 30 * 24 * 60 * 60
BUMP_LIMIT_PER_CYCLE = 16
COMPLETED_PROGRESS = 0.999999


class EpisodeQueuePrioritizer:
    def __init__(self, runtime: EpisodeQueueRuntime, *, clock: Callable[[], float] = time.time):
        self.capabilities = runtime.episode_queue
        self.repository = runtime.repository
        self.clock = clock
        self._last_run = 0.0

    def settings(self) -> bool:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        return bool(services.get("episode_queue_priority_enabled", True))

    def _already_bumped(self, torrent_hash: str) -> bool:
        try:
            return self.capabilities.cache.get(NAMESPACE, torrent_hash, BUMPED_TTL_SECONDS) is not None
        except Exception:
            LOG.exception("failed to read bump marker hash=%s", torrent_hash[:12])
            return True

    def run_once(self, *, owner: str, force: bool = False) -> dict[str, Any]:
        now = float(self.clock())
        if not force and now - self._last_run < 60.0:
            return {"status": "throttled"}
        self._last_run = now
        if not self.settings():
            return {"status": "disabled", "bumped": 0}
        if not self.repository.acquire_lease(LEASE_KEY, owner, 55):
            return {"status": "lease_busy", "bumped": 0}
        try:
            return self._run_locked(now)
        finally:
            self.repository.release_lease(LEASE_KEY, owner)

    def _run_locked(self, now: float) -> dict[str, Any]:
        torrents = self.capabilities.qb.torrents()
        candidates = []
        for torrent in torrents:
            if str(torrent.get("state") or "") != "queuedDL":
                continue
            try:
                progress = float(torrent.get("progress") or 0.0)
            except (TypeError, ValueError):
                continue
            if progress >= COMPLETED_PROGRESS:
                continue
            torrent_hash = str(torrent.get("hash") or "").strip()
            if not torrent_hash or self._already_bumped(torrent_hash):
                continue
            try:
                added_on = float(torrent.get("added_on") or 0)
            except (TypeError, ValueError):
                added_on = 0.0
            if added_on <= 0 or now - added_on > FRESH_WINDOW_SECONDS:
                continue
            candidates.append((added_on, torrent_hash))
        candidates.sort()
        bumped: list[str] = []
        errors = 0
        for _added_on, torrent_hash in candidates[:BUMP_LIMIT_PER_CYCLE]:
            try:
                self.capabilities.qb.top_priority(torrent_hash)
            except Exception:
                errors += 1
                LOG.exception("failed to prioritize fresh episode hash=%s", torrent_hash[:12])
                continue
            self.capabilities.cache.set(NAMESPACE, torrent_hash, {"queued_at": now})
            bumped.append(torrent_hash)
        status = {
            "version": STATE_VERSION,
            # Errors outrank a partial bump: a half-applied pass deserves attention.
            "status": "errors" if errors else ("bumped" if bumped else "idle"),
            "updated_at": now,
            "eligible": len(candidates),
            "bumped": len(bumped),
            "errors": errors,
        }
        self.repository.set_cache(NAMESPACE, "last", status, ts=now)
        if bumped:
            try:
                self.repository.record_audit(
                        f"episode-queue:{int(now)}",
                        None,
                        "qb.episode_queue.top_priority",
                        "qb:torrents",
                        {"count": len(bumped), "hashes": bumped},
                )
            except Exception:
                LOG.exception("failed to record episode queue priority audit")
        return status
