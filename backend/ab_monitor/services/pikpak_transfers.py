"""PikPak transfer ownership, queue repair and one bounded recovery after a network outage."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..domain.pikpak_failures import item_failure
from .pikpak_verification import KeepOriginal, drive_id, in_rolling_window, matches_source

if TYPE_CHECKING:
    from .pikpak import PikPakService

RECOVERY_DELAY = 6 * 3600
_ACTIVE = {"running", "queued", "canceling"}


def occupies_window(row: Mapping[str, Any]) -> bool:
    return (row.get("phase") in {"running", "submitted"}
            or (row.get("phase") == "complete" and not row.get("retrieve_failed"))
            or row.get("cleanup") in {"pending", "verifying", "intent", "confirm", "retry"})


def recovery_candidate(key: str, row: Mapping[str, Any], window: str) -> bool:
    if (row.get("phase") != "complete" or not row.get("retrieve_failed") or row.get("recovery_attempted")
            or not in_rolling_window(row, window) or not matches_source(key, row.get("magnet"))
            or row.get("retrieve") or row.get("truncated")):
        return False
    try:
        drive_id(row.get("task_id"))
        drive_id(row.get("file_id"))
        if not 0 < float(row.get("submitted_at") or 0) <= float(row.get("updated_at") or 0):
            return False
    except (KeepOriginal, TypeError, ValueError):
        return False
    failure = item_failure(row, "")
    return bool(failure and failure["code"] in {"network", "timeout"})


@dataclass(frozen=True)
class RetrievalOwner:
    """Fence every state update, not just the first one, to the job and the exact cloud task."""

    service: PikPakService
    key: str
    job: str
    task: str
    submitted: object

    def current(self) -> dict[str, Any]:
        row = self.service._load_state()["items"].get(self.key)
        if not self.key:
            # Standalone legacy jobs do not own an offload state entry.
            return row if isinstance(row, dict) else {}
        if (not isinstance(row, dict) or row.get("task_id") != self.task
                or row.get("submitted_at") != self.submitted or row.get("phase") != "complete"
                or row.get("retrieve_job_id") not in {None, "", self.job}):
            raise KeepOriginal()
        return row

    def update(self, **patch: Any) -> None:
        with self.service._state_lock:
            self.current()
            self.service._update_item(self.key, **patch)

    def release(self, **patch: Any) -> None:
        try:
            self.update(**patch)
        except KeepOriginal:
            # A cancel/error from a stale claim must not mutate the replacement.
            return


def _repair_abandoned_job(service: PikPakService, key: str, row: dict[str, Any]) -> bool:
    """A queued job can be canceled before the transfer handler ever runs."""
    job_id = str(row.get("retrieve_job_id") or "")
    if not job_id:
        return False
    job = service.jobs.queries.get(job_id)
    if job and job.get("status") in _ACTIVE:
        return False
    with service._state_lock:
        live = service._load_state()["items"].get(key)
        if (not live or live.get("retrieve_job_id") != job_id or live.get("phase") != "complete"
                or live.get("task_id") != row.get("task_id") or live.get("submitted_at") != row.get("submitted_at")):
            return False
        service._update_item(key, retrieve="", retrieve_job_id="")
    return True


def queue_one_transfer(service: PikPakService, now: float, *, only: set[str] | None = None) -> None:
    """Dispatch in submission order. Never hold the state lock while accessing the job board."""
    today = service._today()
    cfg = service.settings()
    if not (cfg.enabled and cfg.bound and service._proxy_ready()):
        return
    for key, row in service._ordered_items(service._load_state()["items"]):
        if only is not None and key not in only:
            continue
        if row.get("phase") != "complete" or row.get("retrieve_deferred") == today:
            continue
        if row.get("retrieve") in {"queued", "running"} and not _repair_abandoned_job(service, key, row):
            continue
        recovery = bool(row.get("retrieve_failed"))
        if recovery and not (cfg.rolling_enabled and recovery_candidate(key, row, cfg.rolling_epoch)
                             and now - float(row["updated_at"]) >= RECOVERY_DELAY):
            continue
        task = str(row.get("task_id") or "")
        job = service.submit_retrieve_job(torrent_hash=key, name=str(row.get("name") or key[:12]), task_id=task)
        payload = job.get("payload") or {}
        if (payload.get("task_id") != task or payload.get("submitted_at") != row.get("submitted_at")
                or job.get("status") != "queued"):
            return
        owner = RetrievalOwner(service, key, str(job["id"]), task, row.get("submitted_at"))
        with service._state_lock:
            try:
                live = owner.current()
            except KeepOriginal:
                return
            # The worker can finish even before submission returns to us.
            if (live.get("retrieve") not in {"running", "queued"}
                    and live.get("retrieve_attempts") == row.get("retrieve_attempts")
                    and live.get("retrieve_deferred") != today and bool(live.get("retrieve_failed")) == recovery):
                patch = {"recovery_attempted": True, "retrieve_failed": False} if recovery else {}
                owner.update(retrieve="queued", retrieve_job_id=owner.job, **patch)
        return
