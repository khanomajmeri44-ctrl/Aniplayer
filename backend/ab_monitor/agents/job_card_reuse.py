"""Durable task cards for repeated hidden backfill agent runs.

Each missing episode keeps ONE agent search card: periodic retries reuse the
latest terminal card instead of adding a new failed/completed entry every
six-hour bucket (same mechanism as the agent_download periodic checks).
Without this, a single series with eight missing episodes produced up to a
dozen duplicate 缺集自动补全 cards a day, and every AI outage left a fresh
red failure card per attempt.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..jobs.contracts import DedupePolicy

_ACTIVE_STATUSES = frozenset({"queued", "running", "canceling"})
_REUSE_RESET_FIELDS = (
    "completed_at",
    "error",
    "ai_error_summary",
    "ai_error_used",
    "ai_error_failed",
    "result",
    "cancel_requested",
    "recovery_count",
)


def backfill_episode_identity(detail: Any) -> tuple[int, str] | None:
    """(bangumi_id, episode key) of a backfill job card, or None when absent."""
    data = detail if isinstance(detail, Mapping) else {}
    try:
        bangumi_id = int(data.get("bangumi_id") or 0)
    except (TypeError, ValueError):
        return None
    episode = str(data.get("episode") or "").strip()
    if bangumi_id <= 0 or not episode:
        return None
    return bangumi_id, episode


def backfill_job_card_dedupe(
    *,
    owner_id: str,
    extra: Mapping[str, Any],
    title: str,
    message: str,
    payload: Mapping[str, Any],
    action_key: str,
) -> DedupePolicy | None:
    """Reuse one durable agent_search card per backfill episode, or None."""
    identity = backfill_episode_identity(extra.get("backfill"))
    if identity is None:
        return None

    def same_card(job: Mapping[str, Any]) -> bool:
        return (
            str(job.get("owner_id") or "") == owner_id
            and backfill_episode_identity(job.get("backfill")) == identity
        )

    updates: dict[str, Any] = {
        "title": title,
        "message": message,
        "percent": 4,
        "payload": dict(payload),
        "action_key": action_key,
    }
    for key in ("backfill", "mikan_bangumi_id"):
        if key in extra:
            updates[key] = extra[key]
    return DedupePolicy(
        match=same_card,
        active_statuses=_ACTIVE_STATUSES,
        persist_on_existing=False,
        reuse_terminal=True,
        reuse_updates=updates,
        reuse_reset_fields=_REUSE_RESET_FIELDS,
    )
