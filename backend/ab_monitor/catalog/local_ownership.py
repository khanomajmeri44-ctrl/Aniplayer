"""Keep shared download folders from assigning one release to several subscriptions."""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..rules.paths import DownloadPaths, qb_file_entries, save_path_key, save_path_matches
from ..uploads.ownership import verified_upload_binding
from .library_file_visibility import BLOCKED_LIBRARY_VIDEO_KEYS, library_video_key


def catalog_local_paths(item: dict[str, Any]) -> tuple[str, ...]:
    local = item.get("local")
    if not isinstance(local, dict):
        return ()
    values = [*(local.get("paths") or []), local.get("path")]
    return tuple(dict.fromkeys(os.path.normcase(os.path.normpath(str(path))) for path in values if path))


def _file_path(row: dict[str, Any], roots: list[Path]) -> Path | None:
    index = row.get("scan_path_index", 0)
    relative = row.get("path_relative") or row.get("relative")
    if type(index) is not int or not 0 <= index < len(roots) or not relative:
        return None
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        return None
    return roots[index] / path


def catalog_save_path_key(config: DownloadPaths, value: Any, canonical_path: Callable[[Path], Path]) -> str:
    path = save_path_key(config, value)
    return str(canonical_path(Path(path))) if path else ""


def catalog_save_path_matches(
    config: DownloadPaths, left: Any, right: Any, canonical_path: Callable[[Path], Path],
) -> bool:
    directory = catalog_save_path_key(config, left, canonical_path)
    return bool(directory and directory == catalog_save_path_key(config, right, canonical_path)) or save_path_matches(
        config, left, right,
    )


def selected_video_claims(
    config: DownloadPaths,
    sources: list[dict[str, Any]],
    qb_by_hash: dict[str, dict[str, Any] | None],
    torrent_owners: dict[str, set[int]],
    subscription: dict[str, Any],
    canonical_path: Callable[[Path], Path],
) -> tuple[dict[str, Path], dict[Path, set[str]]]:
    chosen: dict[str, Path] = {}
    excluded: dict[Path, set[str]] = defaultdict(set)
    for source in sources:
        name = source.get("qb_selected_video_path")
        if not name:
            continue
        task = qb_by_hash.get(str(source.get("hash") or "").lower())
        if not task or not catalog_save_path_matches(
            config, task.get("save_path"), subscription.get("save_path"), canonical_path,
        ):
            continue
        digest = str(task.get("hash") or "").lower()
        if not digest or torrent_owners.get(digest, set()) - {int(subscription["id"])}:
            continue
        skipped = source.get("qb_excluded_video_paths")
        names = [name, *(skipped if isinstance(skipped, list) else [])]
        entries = qb_file_entries(config, task, [{"name": entry, "index": index} for index, entry in enumerate(names)])
        if not entries or entries[0]["file_index"] != 0:
            continue
        selected_path = canonical_path(Path(entries[0]["_host_path"]))
        chosen[digest] = selected_path
        for entry in entries[1:]:
            path = canonical_path(Path(entry["_host_path"]))
            if path != selected_path:
                excluded[path].add(digest)
    return chosen, excluded


def restrict_local_scan(
    local: dict[str, Any],
    subscription_id: int,
    directory_owners: dict[str, set[int]],
    file_claims: dict[Path, set[str]],
    folder_claims: dict[Path, set[str]],
    torrent_owners: dict[str, set[int]],
    manual_uploads: dict[str, Any],
    *,
    selected_videos: dict[str, Path] | None = None,
    excluded_videos: dict[Path, set[str]] | None = None,
    path_keys: Callable[[Path], set[str]] = lambda path: {library_video_key(path)},
    canonical_path: Callable[[Path], Path] = lambda path: path,
    unresolved_directories: frozenset[Path] = frozenset(),
) -> dict[str, Any]:
    roots = [Path(path) for path in local.get("paths") or []]
    files = local.get("files") or []
    if not roots or not files:
        return local
    chosen = selected_videos or {}
    excluded = excluded_videos or {}

    videos: list[tuple[dict[str, Any], Path]] = []
    subtitles: list[tuple[dict[str, Any], Path, bool]] = []
    blocked: set[str] = set()
    completion_changed = False
    for row in files:
        path = _file_path(row, roots)
        if path is None or ".unwanted" in path.parts:
            continue
        claim_path = canonical_path(path)
        exact_claims = set(file_claims.get(claim_path, ()))
        enclosing_claims: set[str] = set()
        nearest_owners: set[int] | None = None
        unresolved = False
        for parent in claim_path.parents:
            enclosing_claims.update(folder_claims.get(parent, ()))
            unresolved = unresolved or parent in unresolved_directories
            if nearest_owners is None:
                nearest_owners = directory_owners.get(str(parent))
        competing_directory = bool((nearest_owners or set()) - {subscription_id})
        upload = manual_uploads.get(str(path))
        binding = verified_upload_binding(upload, path)
        if binding is not None and binding.subscription_id != subscription_id:
            continue
        if row.get("manual_upload") and isinstance(upload, dict):
            digest = str(upload.get("torrent_hash") or "").lower().strip()
            if digest:
                exact_claims.add(digest)
        claim_owners = [torrent_owners.get(digest, set()) for digest in exact_claims | enclosing_claims]
        if any(owners - {subscription_id} for owners in claim_owners):
            continue
        verified = binding is not None or (bool(exact_claims) and all(owners == {subscription_id} for owners in claim_owners))
        if row.get("kind") == "video":
            restricted = (enclosing_claims | exact_claims) & chosen.keys()
            unwanted = bool(excluded.get(claim_path))
            independent = bool(exact_claims - chosen.keys()) or any(chosen[digest] == claim_path for digest in restricted)
            if unwanted and not independent and not row.get("manual_upload"):
                blocked.update(path_keys(path))
                continue
            if not competing_directory or verified:
                if unresolved and row.get("completed"):
                    row = {**row, "completed": False}
                    completion_changed = True
                videos.append((row, path))
        else:
            subtitles.append((row, path, not competing_directory or verified))

    video_stems: dict[Path, set[str]] = defaultdict(set)
    for _, path in videos:
        video_stems[path.parent].add(path.stem.casefold())
    retained = [row for row, _ in videos]
    subtitle_count = 0
    for row, path, independently_owned in subtitles:
        stem = path.stem.casefold()
        if independently_owned or any(
            stem == video or stem.startswith(video + ".") for video in video_stems.get(path.parent, ())
        ):
            retained.append(row)
            subtitle_count += 1
    if len(retained) == len(files) and not completion_changed:
        return local

    completed = [row for row, _ in videos if row.get("completed")]
    episodes = sorted({row["episode"] for row in completed if row.get("episode") is not None})
    return {
        **local,
        "files": sorted(retained, key=lambda row: row["relative"]),
        "video_count": len(videos),
        "subtitle_count": subtitle_count,
        "completed_video_count": len(completed),
        "completed_episode_count": len(episodes),
        "episodes": episodes,
        **({BLOCKED_LIBRARY_VIDEO_KEYS: sorted(blocked)} if blocked else {}),
    }
