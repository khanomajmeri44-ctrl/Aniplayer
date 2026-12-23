"""Carry download-menu file visibility into the independent media index."""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path
from typing import Any, NamedTuple, cast

from ..media_storage import MEDIA_STORAGE_GUARD
from ..rules.torrent_deletion import qb_media_path
from .root_scan import scan_version_stamp

BLOCKED_LIBRARY_VIDEO_KEYS = "_blocked_library_video_keys"
BLOCKED_LIBRARY_DIRECTORY_KEYS = "_blocked_library_directory_keys"
QB_INDEX_EVIDENCE = "_qb_index_evidence"
BLOCKED_VIDEO_VERSIONS = "_blocked_video_versions"

VideoObject = tuple[int, int]
VideoVersion = tuple[int, int, int, int, int]
VideoWriters = Mapping[VideoObject, frozenset[str]]


class VideoObservation(NamedTuple):
    path_key: str
    version: VideoVersion
    task_key: str = ""
    member: int = -1


class IndexedLibraryFiles(NamedTuple):
    base: Path
    files: list[dict[str, Any]]
    verify_scanned_version: bool


@dataclass(frozen=True)
class LibraryVideoVisibility:
    files: frozenset[str] = frozenset()
    directories: frozenset[str] = frozenset()
    versions: frozenset[VideoVersion] = frozenset()
    index_source: str | None = None
    indexed_versions: frozenset[str] = frozenset()

    def select_indexed(
        self, root: dict[str, Any], item: dict[str, Any], files: list[dict[str, Any]], qb_source: str | None,
    ) -> IndexedLibraryFiles:
        """Apply the published download evidence before consumers access a library path."""
        base = Path(str(root.get("host_path") or ""))
        item_base = base if item.get("relative_path") == "." else base / str(item.get("relative_path") or "")
        downloader_path = str(root.get("downloader_path") or "")
        qb_managed = bool(qb_source) and qb_managed_root(downloader_path, bool(root.get("is_primary")))
        verify_scanned_version = qb_managed or root.get("mount_type") == "smb"
        if qb_managed:
            files = [
                row for row in files
                if qb_source == self.index_source and indexed_video_key(
                    item_base / row["relative_path"], row["fingerprint"], downloader_path,
                ) in self.indexed_versions
            ]
        if (self.files or self.directories or self.versions) and item_base.is_absolute():
            files = [row for row in files if not self.blocks_indexed(item_base / row["relative_path"], row)]
        return IndexedLibraryFiles(item_base, files, verify_scanned_version)

    def blocks(self, file: Path) -> bool:
        if self.files and library_video_key(file) in self.files:
            return True
        return bool(self.directories) and any(library_video_key(parent) in self.directories for parent in file.parents)

    @cached_property
    def _indexed_versions(self) -> dict[tuple[int, int], list[VideoVersion]]:
        by_size_and_mtime = defaultdict(list)
        for version in self.versions:
            by_size_and_mtime[version[2], version[3]].append(version)
        return dict(by_size_and_mtime)

    def blocks_indexed(self, path: Path, row: dict[str, Any]) -> bool:
        if self.blocks(path):
            return True
        fingerprint = row.get("fingerprint")
        if not self.versions or not isinstance(fingerprint, str):
            return False
        size, mtime = row.get("size"), row.get("mtime_ns")
        if type(size) is not int or type(mtime) is not int:
            return False
        versions = self._indexed_versions.get((size, mtime), ())
        return any(
            hashlib.sha1(scan_version_stamp(row["relative_path"], version).encode("utf-8", "surrogateescape")).hexdigest()
            == fingerprint
            for version in versions
        )


def library_video_key(path: Path) -> str:
    normalized = os.path.normcase(os.path.normpath(path))
    return hashlib.sha256(os.fsencode(normalized)).hexdigest()


@dataclass(frozen=True)
class LibraryRootPaths:
    roots: tuple[Path, ...]
    keys: Callable[[Path], set[str]]
    scan_alias_target: Callable[[Path], Path | None]
    canonical_path: Callable[[Path], Path]


def library_root_paths(
    roots: Iterable[Path], mapping_targets: Iterable[Path] = (),
) -> LibraryRootPaths:
    """Add downloader aliases of managed roots and publish both path spellings."""
    declared = tuple(dict.fromkeys(root for root in roots if root.is_absolute() and ".." not in root.parts))

    @cache
    def canonical(root: Path) -> Path:
        try:
            return MEDIA_STORAGE_GUARD.resolve_path(root, strict=True)
        except InterruptedError:
            raise
        except (OSError, RuntimeError):
            return root

    scoped = set(declared)
    for alias in mapping_targets:
        target = canonical(alias)
        for root in declared:
            resolved_root = canonical(root)
            if target.is_relative_to(resolved_root):
                scoped.add(alias)
            elif resolved_root.is_relative_to(target):
                scoped.add(alias / resolved_root.relative_to(target))
    managed = tuple(sorted(scoped, key=lambda path: (-len(path.parts), path)))

    def canonical_path(path: Path) -> Path:
        if ".." not in path.parts:
            for root in managed:
                if path.is_relative_to(root):
                    return canonical(root) / path.relative_to(root)
        return path

    def keys(path: Path) -> set[str]:
        result = {library_video_key(path)}
        if ".." in path.parts:
            return result
        # Keep relative children lexical. A directory claim above a managed
        # root also covers that root on the canonical side.
        result.add(library_video_key(canonical_path(path)))
        result.update(library_video_key(canonical(root)) for root in managed if root.is_relative_to(path))
        return result

    def scan_alias_target(path: Path) -> Path | None:
        for root in (path, path.parent):
            if root in scoped:
                target = canonical(root)
                if target != root:
                    return target / path.relative_to(root)
        return None

    return LibraryRootPaths(managed, keys, scan_alias_target, canonical_path)


def qb_index_source(url: str) -> str | None:
    return hashlib.sha256(url.encode()).hexdigest() if url else None


def qb_managed_root(downloader_path: str, primary: bool) -> bool:
    return primary or qb_media_path(downloader_path) is not None


def indexed_video_key(path: Path, fingerprint: str, downloader_path: str) -> str:
    value = (os.path.normcase(os.path.normpath(path)), fingerprint, downloader_path)
    return hashlib.sha256(os.fsencode("\0".join(value))).hexdigest()


def _marker_keys(marker: Any) -> set[str]:
    return {key for key in marker if isinstance(key, str) and len(key) == 64} if isinstance(marker, list) else set()


def blocked_video_observations(marker: Any) -> frozenset[VideoObservation]:
    if not isinstance(marker, list):
        return frozenset()
    rows: set[VideoObservation] = set()
    for entry in marker:
        if not isinstance(entry, (tuple, list)) or len(entry) not in {2, 4}:
            continue
        path, version = entry[:2]
        if (not isinstance(path, str) or len(path) not in {0, 64}
                or not isinstance(version, (tuple, list)) or len(version) != 5
                or any(type(value) is not int for value in version) or version[1] <= 0):
            continue
        task, member = entry[2:] if len(entry) == 4 else ("", -1)
        if isinstance(task, str) and len(task) in {0, 64} and type(member) is int and member >= -1:
            rows.add(VideoObservation(path, cast(VideoVersion, tuple(version)), task, member))
    return frozenset(rows)


def blocked_video_writers(observations: Iterable[VideoObservation]) -> VideoWriters:
    paths = defaultdict(set)
    for observed in observations:
        paths[observed.version[0], observed.version[1]].add(observed.path_key)
    return {identity: frozenset(keys) for identity, keys in paths.items()}


def blocks_observed_video(
    writers: VideoWriters, path: Path, observed: os.stat_result, *, owns_pending_upload: bool = False,
) -> bool:
    paths = writers.get((observed.st_dev, observed.st_ino))
    # An existing upload may satisfy the exact qB task at its own path. Its
    # receipt cannot also attest to writers at a different name for that inode.
    return bool(paths) and (not owns_pending_upload or paths != frozenset({library_video_key(path)}))


def blocked_library_videos(payload: dict[str, Any]) -> LibraryVideoVisibility:
    blocked = _marker_keys(payload.get(BLOCKED_LIBRARY_VIDEO_KEYS))
    for item in payload.get("items") or ():
        local = item.get("local") if isinstance(item, dict) else None
        if not isinstance(local, dict):
            continue
        roots = local.get("paths") or ([local["path"]] if local.get("path") else [])
        for row in local.get("files") or ():
            if (not isinstance(row, dict) or row.get("kind") != "video"
                    or row.get("completed") or row.get("qb_progress") is None):
                continue
            index = row.get("scan_path_index", 0)
            relative = row.get("path_relative") or row.get("relative")
            if type(index) is not int or not isinstance(relative, str) or not 0 <= index < len(roots):
                continue
            root = roots[index]
            leaf = Path(relative)
            if isinstance(root, str) and Path(root).is_absolute() and not leaf.is_absolute() and ".." not in leaf.parts:
                blocked.add(library_video_key(Path(root) / leaf))
    index = payload.get(QB_INDEX_EVIDENCE)
    if not isinstance(index, dict):
        index = {}
    source = index.get("source")
    return LibraryVideoVisibility(
        frozenset(blocked), frozenset(_marker_keys(payload.get(BLOCKED_LIBRARY_DIRECTORY_KEYS))),
        frozenset(row.version for row in blocked_video_observations(payload.get(BLOCKED_VIDEO_VERSIONS))),
        source if isinstance(source, str) else None, frozenset(_marker_keys(index.get("versions"))),
    )
