"""Manual PikPak retries. The worker remains the sole offload scheduler."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..domain.pikpak_failures import item_failure
from .pikpak_transfers import occupies_window
from .pikpak_verification import KeepOriginal, drive_id

if TYPE_CHECKING:
    from .pikpak import PikPakService, PikPakSettings

REQUESTS = "manual_retries"


class RetryRejected(ValueError):
    """Only a fixed catalogue key crosses the HTTP boundary."""


def retry_id(key: str, row: Mapping[str, Any], cfg: PikPakSettings, today: str) -> str:
    """Bind the action to one failure. The display hash is deliberately truncated."""
    if (row.get("phase") not in {"complete", "failed", "error"} or row.get("retrieve")
            or row.get("retrieve_job_id") or row.get("cleanup") or row.get("cleanup_intent")
            or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", key)):
        return ""
    failure = item_failure(row, today)
    if not failure or failure["retry"] == "tomorrow":
        return ""
    if failure["stage"] in {"retrieve", "poll"}:
        try:
            drive_id(row.get("task_id"))
            if row.get("file_id"):
                drive_id(row["file_id"])
        except KeepOriginal:
            return ""
    identity = [key, cfg.account_epoch, cfg.rolling_epoch, failure["stage"], failure["code"],
                row.get("task_id"), row.get("file_id"), row.get("phase"), row.get("submitted_at"),
                row.get("updated_at"), row.get("attempts"), row.get("retrieve_attempts"), row.get("poll_errors")]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def pending_retries(service: PikPakService) -> dict[str, str]:
    entry = service.repository.get_cache_entry(service.namespace, REQUESTS)
    value = entry.get("value") if entry else None
    return dict(value) if isinstance(value, dict) else {}


def retry_requested_since(service: PikPakService, since: float) -> bool:
    entry = service.repository.get_cache_entry(service.namespace, REQUESTS)
    timestamp = entry.get("ts") if entry else None
    return bool(entry and entry.get("value") and isinstance(timestamp, (int, float)) and timestamp > since)


def _check_service(service: PikPakService, cfg: PikPakSettings) -> None:
    if not cfg.bound:
        raise RetryRejected("pikpak.reason.unbound")
    if not cfg.enabled:
        raise RetryRejected("pikpak.retry.paused")
    if not service._proxy_ready():
        raise RetryRejected("pikpak.reason.proxy")
    if service.quota_remaining() == 0:
        raise RetryRejected("pikpak.reason.daily_limit")


def _check_torrent(service: PikPakService, key: str, cfg: PikPakSettings) -> None:
    # Give immediate feedback, especially for paused downloads. This check
    # never replaces the worker's fresh inventory and magnet verification.
    try:
        rows = [row for row in service.capabilities.torrents() if service._hash(row) == key]
    except Exception:
        raise RetryRejected("pikpak.reason.qb_unavailable") from None
    if len(rows) == 1 and rows[0].get("state") in {"pausedDL", "stoppedDL"}:
        raise RetryRejected("pikpak.retry.qb_paused")
    if len(rows) != 1 or not service._offload_candidate(
        rows[0], now=service.clock(), timeout_seconds=cfg.stalled_hours * 3600,
    ):
        raise RetryRejected("pikpak.retry.not_stalled")


def request_retry(service: PikPakService, token: str) -> None:
    cfg = service.settings()
    _check_service(service, cfg)
    state = service._load_state()
    today = service._today()
    matches = [(key, row) for key, row in state["items"].items()
               if token and retry_id(key, row, cfg, today) == token]
    if len(matches) != 1:
        raise RetryRejected("pikpak.retry.stale")
    key, row = matches[0]
    if row.get("manual_submit") or pending_retries(service).get(key) == token:
        return
    if (item_failure(row, today) or {}).get("stage") in {"submit", "cloud"}:
        _check_torrent(service, key, cfg)

    # A separate cache entry cannot be overwritten by a cycle that took
    # its state snapshot before the click. No network or job lock inside.
    with service._state_lock:
        current = service.settings()
        live = service._load_state()
        item = live["items"].get(key, {})
        if (not current.permits_submission(cfg) or key in live.get("settled", ())
                or retry_id(key, item, current, service._today()) != token):
            raise RetryRejected("pikpak.retry.stale")
        pending = pending_retries(service)
        if pending.get(key) != token:
            pending[key] = token
            service.repository.set_cache(service.namespace, REQUESTS, pending, ts=service.clock())


def apply_retries(service: PikPakService, cfg: PikPakSettings, now: float) -> set[str]:
    """Consume requests before the worker snapshot, under the normal offload lease."""
    if not pending_retries(service):
        return set()
    with service._state_lock:
        pending = pending_retries(service)
        state = service._load_state()
        items = state["items"]
        today = service._today()
        if not service.settings().permits_submission(cfg):
            return set()
        waiting: dict[str, str] = {}
        available = service.submit_per_cycle - sum(map(occupies_window, items.values()))
        changed: set[str] = set()
        for key, token in pending.items():
            row = items.get(key, {})
            if not token or key in state.get("settled", ()) or retry_id(key, row, cfg, today) != token:
                continue
            stage = (item_failure(row, today) or {})["stage"]
            if cfg.rolling_enabled and stage in {"retrieve", "poll"} and not occupies_window(row):
                if available <= 0:
                    waiting[key] = token
                    continue
                available -= 1
            if stage == "retrieve":
                # Preserve all identity, partial download and rolling-window
                # evidence. Do not renew the one automatic recovery allowance.
                row.update(retrieve_failed=False, retrieve_attempts=0, retrieve_error="",
                           retrieve_error_code="", retrieve_deferred="")
            elif stage == "poll":
                row.update(phase="submitted", poll_errors=0, failure_stage="", error="", error_code="")
            else:
                # Only waive cooldown. The regular candidate checks, window
                # budget, account preflight and enrollment rules still apply.
                row["manual_submit"] = True
            row["updated_at"] = now
            changed.add(key)
        if changed:
            service.repository.set_cache(service.namespace, service.state_key, state, ts=now)
        # Publish the state first. If interrupted, the old request no longer
        # matches the changed failure and cannot reset its budget a second time.
        if pending != waiting:
            service.repository.set_cache(service.namespace, REQUESTS, waiting, ts=now)
        return changed
