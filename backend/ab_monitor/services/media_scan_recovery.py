"""Persistent requests for incrementally scanning media into the library."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from ..catalog.scan_queue import SCAN_INTENTS as SCAN_INTENTS
from ..jobs.contracts import MEDIA_SCAN_RECEIPTS, TERMINAL_STATUSES
from ..repositories.state import StateRepository
from .media_watch import WatchObservation, media_watch_scope

if TYPE_CHECKING:
    from .media_library import MediaLibraryService

QB_COMPLETION_INTENT = "qb:completion"
WATCHER_SCAN_INTENT = "watcher:changes"
LOG = logging.getLogger("uvicorn.error.media_scan_recovery")


def stored_watch_observations(current: Any) -> dict[str, WatchObservation]:
    return (current.get("observations") or {}) if isinstance(current, dict) else {}


def matching_watcher_roots(roots: list[dict[str, Any]], current: Any) -> set[int]:
    observations = stored_watch_observations(current)
    matching: set[int] = set()
    for root in roots:
        if not root.get("auto_scan_on_change", True):
            continue
        root_id = int(root["id"])
        observation = observations.get(str(root_id))
        if observation is None or observation["scope"] == media_watch_scope(root):
            matching.add(root_id)
    return matching


@contextmanager
def scan_intent_lease(repository: StateRepository, job_id: str) -> Iterator[bool]:
    lease = f"media-fetch-scan:{job_id}"
    owner = secrets.token_hex(12)
    acquired = repository.acquire_lease(lease, owner, 60)
    try:
        yield acquired
    finally:
        if acquired:
            repository.release_lease(lease, owner)


def enqueue_scan_request(
    repository: StateRepository, library: MediaLibraryService, root_ids: list[int], key: str,
    *, observation: WatchObservation | None = None, work_dirs: dict[str,list[str]] | None = None,
) -> None:
    if not root_ids:
        return
    with scan_intent_lease(repository, key) as acquired:
        if not acquired:
            # The caller can keep its observation for the next poll.
            raise RuntimeError("Another worker is processing the scan request")
        entry = repository.get_cache_entry(SCAN_INTENTS, key)
        current = entry["value"] if entry else None
        existing = current.get("roots", {}) if isinstance(current, dict) else {}
        roots = {**existing, **dict.fromkeys(map(str, root_ids), "")}
        pending = {"revision": secrets.token_hex(12), "roots": roots}
        if key == WATCHER_SCAN_INTENT:
            observations = dict(stored_watch_observations(current))
            if observation is not None:
                observations.update(dict.fromkeys(map(str, root_ids), observation))
            pending["observations"] = observations
        if not repository.replace_cache_if_unchanged(SCAN_INTENTS, key, current, pending):
            raise RuntimeError("The scan request changed before it could be saved")
        configured = library.repository.list_roots(enabled_only=True)
        enabled = (matching_watcher_roots(configured, pending) if key == WATCHER_SCAN_INTENT
                   else {int(row["id"]) for row in configured})
        # A still-outstanding request can cover another folder in the same root.
        advance_scan_intent(repository, key, pending, library, enabled, work_dirs=None if existing else work_dirs)


def _outstanding_roots(
    repository: StateRepository, library: MediaLibraryService, enabled: set[int], saved: dict[str, str] | None,
) -> dict[int, str]:
    if saved is None:
        return dict.fromkeys(sorted(enabled), "")

    scans = {scan_id: library.jobs.queries.get(scan_id) for scan_id in set(saved.values()) if scan_id}
    receipts = repository.cache_entries(MEDIA_SCAN_RECEIPTS, [scan_id for scan_id, scan in scans.items() if scan is None])
    outstanding = {}
    for root_id in sorted(enabled):
        if str(root_id) not in saved:
            continue
        scan_id = saved[str(root_id)]
        scan = scans.get(scan_id) or receipts.get(scan_id, {}).get("value") or {}
        status = scan.get("status")
        if status == "canceled":
            continue
        if status in TERMINAL_STATUSES:
            completed = (scan.get("result") or {}).get("roots") or []
            if any(row.get("root_id") == root_id for row in completed):
                continue
        # Missing or failed scans do not prove this root was indexed.
        outstanding[root_id] = scan_id if status and status not in TERMINAL_STATUSES else ""
    return outstanding


def advance_scan_intent(
    repository: StateRepository, job_id: str, current: Any, library: MediaLibraryService, enabled: set[int],
    *, queue_after_active: bool = True, work_dirs: dict[str,list[str]] | None = None,
) -> bool:
    saved = current.get("roots") if isinstance(current, dict) else None
    outstanding = _outstanding_roots(repository, library, enabled, saved)
    observed = stored_watch_observations(current)
    observations = {str(root_id): observed[str(root_id)] for root_id in enabled if str(root_id) in observed}

    def save() -> bool:
        nonlocal current
        value = {
            "revision": secrets.token_hex(12),
            "roots": {str(root_id): scan_id for root_id, scan_id in outstanding.items()},
        } if outstanding or observations else None
        if value is not None and observations:
            value["observations"] = observations
        if not repository.replace_cache_if_unchanged(SCAN_INTENTS, job_id, current, value):
            return False
        current = value
        return True

    pending = {root_id for root_id, scan_id in outstanding.items() if not scan_id}
    if (not pending and observed == observations
            and saved == {str(root_id): scan_id for root_id, scan_id in outstanding.items()}):
        return False
    if not save():
        return False
    while pending:
        options: dict[str,Any] = {"work_dirs": work_dirs} if work_dirs else {}
        queued = library.enqueue_scan(
            sorted(pending), full=False, owner=None, system_task=True, queue_after_active=queue_after_active,
            **options,
        )
        scan_id = str(queued["id"])
        scan = library.jobs.queries.get(scan_id) or {}
        # Existing queued jobs may cover different subsets. Record only the roots
        # attributable to this receipt, then ask for the remainder.
        covered = pending.intersection(scan.get("root_ids") or [])
        if not covered:
            LOG.warning("Media scan receipt did not cover pending roots key=%s", job_id)
            break
        outstanding.update(dict.fromkeys(covered, scan_id))
        if not save():
            break
        pending.difference_update(covered)
    return True
