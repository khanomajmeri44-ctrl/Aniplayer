"""Retain observed files across gaps in an unfinished qB task's inventory."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .library_file_visibility import VideoObservation, VideoVersion, library_video_key

WriterMember = tuple[str, int]


def qb_task_key(source: str, torrent: dict[str, Any]) -> str:
    digest = str(torrent.get("hash") or "").lower()
    added = torrent.get("added_on")
    if not source or not digest or type(added) is not int or added <= 0:
        return ""
    return hashlib.sha256(f"{source}\0{digest}\0{added}".encode()).hexdigest()


def qb_member_index(file: dict[str, Any]) -> int | None:
    if file.get("_qb_file") is not True:
        return -1
    index = file.get("file_index")
    return index if type(index) is int and index >= 0 else None


def has_member_inventory(entries: list[dict[str, Any]]) -> bool:
    indices = {qb_member_index(entry) for entry in entries}
    return bool(indices) and None not in indices and len(indices) == len(entries)


def reconcile_video_observations(
    claims: Mapping[Path, set[WriterMember]],
    observed_paths: Mapping[Path, VideoVersion],
    previous: Iterable[VideoObservation],
    unknown_tasks: set[str],
    moving_tasks: set[str],
) -> set[VideoObservation]:
    current = {
        VideoObservation(library_video_key(path), version, task, member)
        for path, version in observed_paths.items() for task, member in claims[path]
    }
    claimed = {writer for writers in claims.values() for writer in writers}
    observed = {(row.task_key, row.member) for row in current}
    observed_objects = {(row.task_key, row.member, row.version[:2]) for row in current}
    for row in previous:
        if not row.task_key or (row.task_key, row.member, row.version[:2]) in observed_objects:
            continue
        writer = row.task_key, row.member
        if row.task_key in unknown_tasks or (
            writer in claimed and (writer not in observed or row.task_key in moving_tasks)
        ):
            # A prior observation can block a live inode, but cannot verify a
            # pending upload at an exact path in this refresh.
            current.add(VideoObservation("", row.version, *writer))
    return current
