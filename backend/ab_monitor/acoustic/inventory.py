"""Select stable local episodes using the catalog's download publication."""
from __future__ import annotations

import os
import stat as stat_mode
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..catalog.library_file_visibility import (
    LibraryVideoVisibility,
    blocked_library_videos,
)
from ..catalog.root_scan import scan_file_fingerprint
from ..rules.video_extras import video_extra
from .store import file_fingerprint_key

LOCAL_VIDEO_SUFFIXES = frozenset({".mkv", ".mp4", ".webm", ".avi", ".m4v", ".mov"})
PARTIAL_SUFFIXES = (".!qb", ".part", ".tmp", ".downloading", ".crdownload")
MIN_LOCAL_VIDEO_BYTES = 15 * 1024 * 1024  # 15 MB: ignore stubs / tiny non-episode clips
SETTLING_SECONDS = 10.0


@dataclass(frozen=True)
class LocalEpisodeCandidate:
    bangumi_id: int
    title: str
    episode: float
    file_index: int
    episode_kind: str
    path: Path
    file_key: str
    mtime: float
    size: int
    item_id: int | None = None

    def is_current(self, runtime: Any) -> bool:
        # A queue can span several long analyses. Re-read just this member even
        # when its bytes are unchanged, e.g. the downloader took ownership.
        if self.item_id is not None:
            matches, _ = local_inventory(runtime, member=(self.item_id, self.file_index))
            return self in matches
        try:
            return file_fingerprint_key(self.path) == self.file_key
        except OSError:
            return False


def _local_video(path: Path) -> os.stat_result | None:
    if path.name.lower().endswith(PARTIAL_SUFFIXES) or path.suffix.lower() not in LOCAL_VIDEO_SUFFIXES:
        return None
    if {part.lower() for part in path.parts} & {"openlist", "quark_mount", "pikpak_mount"}:
        return None
    try:
        observed = path.stat()
    except OSError:
        return None
    if not stat_mode.S_ISREG(observed.st_mode) or observed.st_size < MIN_LOCAL_VIDEO_BYTES:
        return None
    return observed


def accept_local_path(path: Path) -> bool:
    """Apply local origin, size and freshness checks for on-demand recognition."""
    observed = _local_video(path)
    return observed is not None and time.time() - observed.st_mtime >= SETTLING_SECONDS


def download_publication(runtime: Any) -> tuple[str | None, LibraryVideoVisibility]:
    """Read already-published evidence once per inventory, without contacting the downloader."""
    source = getattr(runtime.media_library, "qb_index_source", lambda: None)()
    load = getattr(runtime.repository, "load_status", None)
    snapshot = load()[0] if callable(load) else None
    return source, blocked_library_videos(snapshot or {})


def local_inventory(
    runtime: Any, *, member: tuple[int, int] | None = None,
) -> tuple[list[LocalEpisodeCandidate], bool]:
    """Return candidates and whether a recent write must be rechecked after the quiet period."""
    library = getattr(runtime, "media_library", None)
    if library is None:
        return [], False
    repository = library.repository
    if member is None:
        items = repository.list_items(available_only=True, include_path=True)
    else:
        current = repository.get_item(member[0])
        items = [current] if current and current.get("available") else []
    if not items:
        return [], False
    files_by_item = repository.files_for_items([int(item["id"]) for item in items])
    roots = {int(root["id"]): root for root in repository.list_roots(enabled_only=True)}
    source, visibility = download_publication(runtime)
    writers = {(version[0], version[1]) for version in visibility.versions}
    settling = False
    candidates: list[LocalEpisodeCandidate] = []
    seen_keys: set[str] = set()
    for item in items:
        try:
            bangumi_id = int(item.get("bangumi_subject_id") or 0)
        except (TypeError, ValueError):
            continue
        if bangumi_id <= 0:
            continue
        title = str(item.get("title") or item.get("folder_name") or f"番剧 #{item.get('id')}")
        root = roots.get(int(item["root_id"]))
        if root is None:
            continue
        rows = files_by_item.get(int(item["id"]), [])
        if member is not None:
            rows = [row for row in rows if int(row["id"]) == member[1]]
        selection = visibility.select_indexed(root, item, rows, source)
        for media_file in selection.files:
            info = media_file.get("media_info")
            if media_file.get("available") is False or (isinstance(info, dict) and info.get("truncated")):
                continue
            try:
                path = library.host_path_from_root_file(item, media_file)
            except (FileNotFoundError, OSError, ValueError, KeyError):
                continue
            stat = _local_video(path)
            if stat is None or video_extra(path.name) or (stat.st_dev, stat.st_ino) in writers:
                continue
            if (selection.verify_scanned_version
                    and scan_file_fingerprint(media_file["relative_path"], stat) != media_file["fingerprint"]):
                continue
            if time.time() - stat.st_mtime < SETTLING_SECONDS:
                settling = True
                continue
            try:
                fk = file_fingerprint_key(path, observed=stat)
            except OSError:
                continue
            if fk in seen_keys:
                continue
            seen_keys.add(fk)
            try:
                ep_num = float(media_file.get("episode") or 0.0)
            except (TypeError, ValueError):
                ep_num = 0.0
            ep_kind = str(media_file.get("episode_kind") or "tv")
            if ep_kind not in {"tv", "sp"}:
                ep_kind = "tv"
            candidates.append(
                LocalEpisodeCandidate(
                    bangumi_id=bangumi_id,
                    title=title,
                    episode=ep_num,
                    file_index=int(media_file["id"]),
                    item_id=int(item["id"]),
                    episode_kind=ep_kind,
                    path=path,
                    file_key=fk,
                    mtime=stat.st_mtime,
                    size=stat.st_size,
                )
            )
    return candidates, settling
