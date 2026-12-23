"""Find completed videos in torrents that still have other files downloading."""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Callable
from pathlib import PurePosixPath
from time import monotonic
from typing import Any

from ..rules.folder_identity import is_extra_release, is_hardsub_staging
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..rules.torrent_deletion import qb_media_path, qb_progress, qb_task_receipt

LOG = logging.getLogger("uvicorn.error.qb_video_completion")

_PARTIAL_STATES = frozenset({"downloading", "forceddl", "stalleddl", "queueddl", "pauseddl", "stoppeddl"})
_MAX_MANIFESTS_PER_POLL = 8
_MANIFEST_POLL_BUDGET_SECONDS = 2.0

TaskKey = tuple[str, int, PurePosixPath, PurePosixPath]
VideoKey = tuple[PurePosixPath, int]
ReadyVideos = dict[TaskKey, set[VideoKey]]


def _task_keys(torrents: list[dict[str, Any]]) -> list[TaskKey]:
    candidates: set[TaskKey] = set()
    for row in torrents:
        if str(row.get("state") or "").lower() not in _PARTIAL_STATES or not qb_progress(row):
            continue
        receipt = qb_task_receipt(row)
        content = qb_media_path(row.get("content_path"))
        digest = str(row.get("hash") or "").lower()
        if not digest or receipt is None or content is None:
            continue
        save = PurePosixPath(receipt["save_path"])
        if content.is_relative_to(save):
            candidates.add((digest, receipt["added_on"], save, content))
    return sorted(candidates)


def _completed_videos(files: list[dict[str, Any]], save: PurePosixPath, content: PurePosixPath) -> set[VideoKey] | None:
    if not files:
        return None
    completed: set[VideoKey] = set()
    seen: set[PurePosixPath] = set()
    for row in files:
        name = row.get("name") if isinstance(row, dict) else None
        if not isinstance(name, str) or any(part in {"", ".", ".."} for part in name.split("/")):
            return None
        path = qb_media_path(f"{str(save).rstrip('/')}/{name}")
        size = row.get("size")
        if path is None or not path.is_relative_to(content) or path in seen or type(size) is not int or size < 0:
            return None
        seen.add(path)
        # qB 5.3 can report is_seed=false for a complete file in an incomplete torrent.
        priority = row.get("priority")
        if (
            size > 0 and type(priority) is int and priority > 0 and qb_progress(row) == 1.0
            and video_extension(path) in VIDEO_EXTENSIONS
            and not is_extra_release(path.name, allow_numbered_specials=True)
            and not is_hardsub_staging(path.name)
        ):
            completed.add((path, size))
    return completed


class VideoCompletionTracker:
    def __init__(self, list_files: Callable[[str], list[dict[str, Any]]]) -> None:
        self._list_files = list_files
        self._checked_after: TaskKey | None = None
        self._ready: ReadyVideos = {}

    def candidates(self, torrents: list[dict[str, Any]]) -> list[TaskKey]:
        candidates = _task_keys(torrents)
        self._ready = {key: self._ready[key] for key in candidates if key in self._ready}
        return candidates

    def observe(
        self, keys: list[TaskKey], roots: list[tuple[int, PurePosixPath]],
    ) -> tuple[ReadyVideos, dict[int, None], int]:
        keys = [key for key in keys if any(
            key[3].is_relative_to(base) or base.is_relative_to(key[3]) for _, base in roots
        )]
        start = bisect_right(keys, self._checked_after) if self._checked_after is not None else 0
        ordered = keys[start:] + keys[:start]
        updates: ReadyVideos = {}
        affected_roots: dict[int, None] = {}
        newly = 0
        deadline = monotonic() + _MANIFEST_POLL_BUDGET_SECONDS
        for key in ordered[:_MAX_MANIFESTS_PER_POLL]:
            if monotonic() >= deadline:
                break
            self._checked_after = key
            digest, _, save, content = key
            try:
                files = self._list_files(digest)
            except Exception:
                # A slow or unavailable qB endpoint must not consume a whole round.
                LOG.debug("qB video completion file lookup failed", exc_info=True)
                break
            ready = _completed_videos(files, save, content)
            if ready is None:
                continue
            mapped = {(path, size) for path, size in ready if any(path.is_relative_to(base) for _, base in roots)}
            updates[key] = mapped
            for path, _size in sorted(mapped - self._ready.get(key, set())):
                affected_roots.update(dict.fromkeys(root_id for root_id, base in roots if path.is_relative_to(base)))
                newly += 1
        return updates, affected_roots, newly

    def new_paths(self, updates: ReadyVideos) -> list[PurePosixPath]:
        return [p for key, ready in updates.items() for p, _ in ready - self._ready.get(key, set())]

    def acknowledge(self, updates: ReadyVideos) -> None:
        self._ready.update(updates)
