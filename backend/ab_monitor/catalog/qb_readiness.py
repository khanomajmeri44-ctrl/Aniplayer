"""Scope playback restrictions using qB's file and directory evidence."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from stat import S_ISREG
from typing import Any

from ..media_storage import MEDIA_STORAGE_GUARD
from ..playback.files import media_file_version
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..rules.paths import DownloadPaths, host_path_from_container, qb_file_entries, save_path_matches
from ..rules.sources import qb_media_is_processing_or_failed
from ..rules.torrent_deletion import qb_media_path, qb_progress
from .library_file_visibility import VideoVersion


def catalog_media_root_paths(roots: Iterable[dict[str, Any]]) -> tuple[Path, ...]:
    return tuple(
        Path(host) for row in roots
        if row["enabled"] and (host := qb_media_path(row.get("host_path"))) is not None
    )


def qb_file_ready(row: dict[str, Any]) -> bool:
    progress = qb_progress(row)
    return (
        progress == 1.0
        and not qb_media_is_processing_or_failed(row.get("state"))
        and not qb_file_skipped(row)
    )


def qb_file_skipped(row: dict[str, Any]) -> bool:
    return row.get("_qb_file") is True and row.get("priority") == 0


def qb_file_claim_order(row: dict[str, Any]) -> int:
    """Rank a writer above a complete file, and a complete file above a skip."""
    if qb_file_skipped(row) and not qb_media_is_processing_or_failed(row.get("state")):
        return 0
    return 1 if qb_file_ready(row) else 2


def qb_file_blocks_aliases(row: dict[str, Any]) -> bool:
    return qb_file_claim_order(row) == 2


def observe_unready_video(path: Path, roots: tuple[Path, ...]) -> VideoVersion | None:
    if not path.is_absolute() or ".." in path.parts:
        return None
    scopes = [root for root in roots if path.is_relative_to(root)]
    if not scopes:
        return None
    guard = MEDIA_STORAGE_GUARD
    try:
        parent = guard.resolve_path(path.parent, strict=True)
        if not any(parent.is_relative_to(guard.resolve_path(root, strict=True)) for root in scopes):
            return None
        observed = guard.stat_path(parent / path.name, follow_symlinks=False)
    except InterruptedError:
        raise
    except (OSError, RuntimeError):
        # Older Python versions report symlink loops as RuntimeError.
        return None
    return media_file_version(observed) if S_ISREG(observed.st_mode) and observed.st_ino > 0 else None


def _magnet_without_file_data(torrent: dict[str, Any]) -> bool:
    state = str(torrent.get("state") or "").casefold()
    return "metadl" in state and not qb_progress(torrent) and not (torrent.get("size") or torrent.get("total_size"))


def verified_qb_file_entries(
    config: DownloadPaths,
    torrent: dict[str, Any],
    files: list[dict[str, Any]],
    canonical_path: Callable[[Path], Path],
) -> list[dict[str, Any]]:
    """Only an inventory contained by the task can replace its directory claim."""
    content = qb_media_path(torrent.get("content_path"))
    if content is None or not files or any(not isinstance(row, dict) or qb_progress(row) is None for row in files):
        raise OSError("qB 文件列表不完整")
    host = host_path_from_container(config, str(content))
    entries = qb_file_entries(config, torrent, files)
    if host is None or len(entries) != len(files):
        raise OSError("qB 文件列表不完整")
    scope = canonical_path(host)
    paths = {canonical_path(Path(row["_host_path"])) for row in entries}
    if len(paths) != len(entries) or any(not path.is_relative_to(scope) for path in paths):
        raise OSError("qB 文件列表与种子内容目录不一致")
    return entries


def catalog_unready_torrent_directory(
    config: DownloadPaths, torrent: dict[str, Any], catalog_paths: tuple[Path, ...],
) -> Path | None:
    if not torrent.get("hash") or qb_file_ready(torrent) or _magnet_without_file_data(torrent):
        return None
    content = qb_media_path(torrent.get("content_path"))
    save = qb_media_path(torrent.get("save_path"))
    if content is None or save is None or video_extension(content) in VIDEO_EXTENSIONS:
        return None
    host = host_path_from_container(config, str(content))
    destination = host_path_from_container(config, str(save))
    if host is None or destination is None or host == destination or not host.is_relative_to(destination):
        return None
    if any(host.is_relative_to(path) or path.is_relative_to(host) for path in catalog_paths):
        return host
    return None


def flat_torrent_needs_file_list(
    config: DownloadPaths, torrent: dict[str, Any], catalog_paths: tuple[Path, ...],
) -> bool:
    save_path = torrent.get("save_path")
    if not save_path_matches(config, save_path, torrent.get("content_path")):
        return False
    host = host_path_from_container(config, save_path)
    if host is None or not any(host.is_relative_to(path) or path.is_relative_to(host) for path in catalog_paths):
        return False
    return not _magnet_without_file_data(torrent) and not qb_file_ready(torrent)
