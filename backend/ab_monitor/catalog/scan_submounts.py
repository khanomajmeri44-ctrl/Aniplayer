"""Discover and reconcile independently mounted subtrees of one media root."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .root_scan import (
    ScanStorage,
    discover_video_stats,
    scan_file_stamp,
    scan_listing_fingerprint,
    scan_mount_key,
    traversable_scan_directory,
)


@dataclass(frozen=True)
class ScanSubmounts:
    known: dict[str, str]
    storage: dict[Path, ScanStorage | None]

    @classmethod
    def capture(
        cls,
        root: Path,
        mounts: list[dict[str, str]],
        previous: dict[str, str],
        depth: int,
        patterns: list[str],
    ) -> ScanSubmounts:
        entered = {
            Path(row["path"]): scan_mount_key(row, include_bind_root=True)
            for row in mounts
            if traversable_scan_directory(Path(row["path"]), root, depth, patterns)
        }
        known = {
            name: key for name, key in previous.items()
            if traversable_scan_directory(root / name, root, depth, patterns)
        }
        paths = entered.keys() | {root / name for name in known}
        storage: dict[Path, ScanStorage | None] = {}
        for path in sorted(paths, key=lambda value: (len(value.parts), value)):
            relative = path.relative_to(root).as_posix()
            key = entered.get(path)
            storage[path] = None
            if key is None or known.get(relative, key) != key or any(
                parent in storage and storage[parent] is None for parent in path.parents
            ):
                continue
            known[relative] = key
            try:
                storage[path] = ScanStorage.for_mount(path, key)
            except OSError:
                # Still retain the endpoint when its mount is listed but unreadable.
                continue
        return cls(known, storage)

    def require_same_path(self, path: Path) -> None:
        for candidate in (path, *path.parents):
            if candidate in self.storage:
                storage = self.storage[candidate]
                if storage is None:
                    raise OSError("扫描期间媒体子挂载已变更")
                storage.require_same_root(candidate)

    def discover(
        self, root: Path, depth: int, patterns: list[str], canceled: Callable[[], bool],
    ) -> tuple[list[tuple[Path, os.stat_result]], frozenset[Path]]:
        excluded = frozenset(self.storage)
        files = list(discover_video_stats(root, depth, patterns, canceled, excluded=excluded))
        unavailable: set[Path] = set()
        for path, storage in self.storage.items():
            if storage is None or not unavailable.isdisjoint(path.parents):
                unavailable.add(path)
                continue
            try:
                subtree = list(discover_video_stats(root, depth, patterns, canceled, start=path, excluded=excluded))
                storage.require_same_root(path)
            except InterruptedError:
                raise
            except OSError:
                unavailable.add(path)
            else:
                files.extend(subtree)
        return files, frozenset(unavailable)


def unavailable_mount_stamps(root: Path, unavailable: Iterable[Path]) -> Iterator[str]:
    for path in unavailable:
        # File stamps start with a filename. A NUL prefix reserves this namespace.
        yield "\0unavailable-mount\0" + path.relative_to(root).as_posix()


def submount_listing_fingerprint(
    root: Path, depth: int, patterns: list[str], mounts: list[dict[str, str]], previous: dict[str, str],
) -> str:
    submounts = ScanSubmounts.capture(root, mounts, previous, depth, patterns)
    files, unavailable = submounts.discover(root, depth, patterns, lambda: False)
    return scan_listing_fingerprint([
        *(scan_file_stamp(path.relative_to(root).as_posix(), observed) for path, observed in files),
        *unavailable_mount_stamps(root, unavailable),
    ])
