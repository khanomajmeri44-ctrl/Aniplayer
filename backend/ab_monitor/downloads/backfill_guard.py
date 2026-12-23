"""Automatic gap filling may add a source, never remove or resume an existing task."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_chosen = ContextVar("backfill_source", default="")
_automatic = ContextVar("episode_backfill", default=False)


@contextmanager
def automatic_backfill() -> Iterator[None]:
    token = _automatic.set(True)
    try:
        yield
    finally:
        _automatic.reset(token)


@contextmanager
def selected_source(digest: str) -> Iterator[None]:
    token = _chosen.set(digest)
    try:
        yield
    finally:
        _chosen.reset(token)


def source_allowed(item: dict[str, Any]) -> bool:
    from ..rules.sources import torrent_hash_from_url

    chosen = _chosen.get()
    return not chosen or str(item.get("hash") or torrent_hash_from_url(item.get("url")) or "").lower() == chosen


def unavailable(task: dict[str, Any], now: float) -> bool:
    state = str(task.get("state") or "").strip().lower()
    if state in {"error", "missingfiles", "unknown"}:
        return True
    if state in {"stalleddl", "metadl", "forcedmetadl", "queueddl"}:
        try:
            last = max(float(task.get(k) or 0) for k in ("last_activity", "added_on"))
            # Leave normal queue scheduling alone. Only zero-progress tasks past the fresh queue window.
            if state == "queueddl" and float(task.get("progress") or 0) > 0:
                return False
            return last > 0 and now - last >= 48 * 3600 and float(task.get("dlspeed") or 0) == 0
        except (ValueError, TypeError):
            return False
    return False


def preserve_existing(task: dict[str, Any], now: float) -> bool:
    if not _automatic.get():
        return False
    if unavailable(task, now):
        raise ValueError("原 qB 任务异常，已保留任务及文件，请换源")
    return True
