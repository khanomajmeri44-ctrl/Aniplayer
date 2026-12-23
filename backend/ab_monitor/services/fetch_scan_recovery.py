"""Route post-download scan requests through the existing maintenance interval."""
from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..catalog.scan_delta import import_scope
from ..catalog.scan_queue import MISSING_CONFIRMATION_PREFIX, ROOT_ACTIVATION_PREFIX
from ..jobs import TERMINAL_STATUSES
from ..jobs.contracts import MEDIA_SCAN_RECEIPTS
from ..repositories.state import StateRepository
from .media_scan_recovery import (
    QB_COMPLETION_INTENT,
    SCAN_INTENTS,
    WATCHER_SCAN_INTENT,
    advance_scan_intent,
    matching_watcher_roots,
    scan_intent_lease,
)

if TYPE_CHECKING:
    from .media_library import MediaLibraryService

LOG = logging.getLogger("uvicorn.error.fetch_scan_recovery")

FetchJobLookup = Callable[[str], dict[str, Any] | None]


def scan_pending(repository: StateRepository, job_id: str) -> bool:
    return repository.get_cache_entry(SCAN_INTENTS, job_id) is not None


def fetch_scan_root_ids(roots: list[dict[str, Any]], job: dict[str, Any] | None) -> set[int]:
    monitored = {int(root["id"]): Path(root["host_path"]) for root in roots}
    result = (job or {}).get("result") or {}
    directories = result.get("output_dirs")
    if not isinstance(directories, list) or not directories:
        return set(monitored)

    matched: set[int] = set()
    for directory in directories:
        if not isinstance(directory, str) or not Path(directory).is_absolute():
            return set(monitored)
        covering = {root_id for root_id, path in monitored.items() if Path(directory).is_relative_to(path)}
        if not covering:
            return set(monitored)
        matched.update(covering)
    return matched


def run_fetch_for_scan(
    repository: StateRepository, job_id: str, run: Callable[[str], None],
    lookup_job: FetchJobLookup, library: MediaLibraryService,
) -> None:
    # Persist the intent before the provider can publish its first file.
    repository.set_cache(SCAN_INTENTS, job_id, {"revision": secrets.token_hex(12)})
    try:
        run(job_id)
    finally:
        _settle_scan(repository, job_id, lookup_job, library)


def retry_fetch_scans(
    repository: StateRepository, lookup_job: FetchJobLookup, library: MediaLibraryService, *, limit: int = 16,
) -> None:
    attempts = 0
    pending = sorted(repository.iter_cache(SCAN_INTENTS), key=lambda row: row[2]["ts"])
    for _, job_id, _ in pending:
        if _settle_scan(repository, job_id, lookup_job, library):
            attempts += 1
            if attempts >= limit:
                break
    referenced = {
        scan_id
        for _, _, entry in pending if isinstance(entry["value"], dict)
        for scan_id in (entry["value"].get("roots") or {}).values() if scan_id
    }
    repository.delete_expired_cache(MEDIA_SCAN_RECEIPTS, retain_keys=referenced)


def _settle_scan(
    repository: StateRepository, job_id: str, lookup_job: FetchJobLookup, library: MediaLibraryService,
) -> bool:
    try:
        with scan_intent_lease(repository, job_id) as acquired:
            if not acquired:
                return False
            entry = repository.get_cache_entry(SCAN_INTENTS, job_id)
            if entry is None:
                return False
            value = entry["value"]
            missing_confirmation = job_id.startswith(MISSING_CONFIRMATION_PREFIX)
            root_activation = job_id.startswith(ROOT_ACTIVATION_PREFIX)
            automatic_scan = missing_confirmation or root_activation or job_id in {QB_COMPLETION_INTENT, WATCHER_SCAN_INTENT}
            if missing_confirmation and isinstance(value, dict) and time.time() < value.get("not_before", 0):
                return False
            job = None if automatic_scan else lookup_job(job_id)
            if job is not None and job.get("status") not in TERMINAL_STATUSES:
                return False
            # A fetch job may have expired after publishing some files.
            roots = library.repository.list_roots(enabled_only=True)
            enabled = (matching_watcher_roots(roots, value) if missing_confirmation or job_id == WATCHER_SCAN_INTENT
                       else fetch_scan_root_ids(roots, job))
            return advance_scan_intent(repository, job_id, value, library, enabled, queue_after_active=not root_activation,
                                       work_dirs=import_scope(roots, job))
    except Exception:
        LOG.exception("Media scan intent remains pending key=%s", job_id)
        return True
