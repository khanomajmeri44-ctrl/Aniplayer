"""Read-only catalog scan rules independent of runtime and compatibility core."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..matroska_text import path_container_is_truncated
from ..rules.episode_evidence import apply_directory_numbers
from ..rules.folder_identity import is_hardsub_staging, parse_media_episode
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..uploads.installation import manual_upload_key
from ..uploads.ownership import upload_binding_fingerprint, verified_upload_binding
from ..uploads.rules import SUB_EXTENSIONS
from .library_file_visibility import VideoWriters, blocks_observed_video
from .qb_readiness import qb_file_ready
from .root_scan import regular_scan_file, scan_file_fingerprint


def alternate_season_names(name: str) -> list[str]:
    names = [name]
    match = re.fullmatch(r"Season\s+(\d{1,2})", name, re.IGNORECASE)
    if match:
        number = int(match.group(1))
        names.extend([f"Season {number}", f"Season {number:02d}"])
    return list(dict.fromkeys(names))


def scan_path_candidates(path: Path | None) -> list[Path]:
    if not path:
        return []
    candidates = [path]
    title_dir = path.parent
    root = title_dir.parent
    if title_dir.name and root != title_dir and root.exists():
        title_match = re.fullmatch(r"(.+)\s+\((\d{4})\)", title_dir.name)
        base_title = title_match.group(1) if title_match else title_dir.name
        season_names = alternate_season_names(path.name)
        dated_title = re.compile(re.escape(base_title) + r"\s+\((\d{4})\)")
        try:
            siblings = [sibling for sibling in root.iterdir() if not sibling.is_symlink() and sibling.is_dir()]
        except OSError:
            siblings = []
        years = {match.group(1) for sibling in siblings if (match := dated_title.fullmatch(sibling.name))}
        requested_year = title_match.group(2) if title_match else None
        for sibling in siblings:
            match = dated_title.fullmatch(sibling.name)
            matches_year = match is not None and (requested_year is None or match.group(1) == requested_year)
            if sibling == title_dir or (len(years) <= 1 and (sibling.name == base_title or matches_year)):
                candidates.extend(sibling / season_name for season_name in season_names)
    return list(dict.fromkeys(candidates))


def scan_files(
    path: Path | None,
    qb_by_host_path: dict[str, dict[str, Any]],
    manual_uploads: dict[str, Any] | None = None,
    blocked_writers: VideoWriters | None = None,
    resolve_scan_alias: Callable[[Path], Path | None] | None = None,
) -> dict[str, Any]:
    paths: list[Path] = []
    alias_targets: dict[Path, Path] = {}
    for scan_candidate in scan_path_candidates(path):
        if scan_candidate.is_symlink() or scan_candidate.parent.is_symlink():
            target = resolve_scan_alias(scan_candidate) if resolve_scan_alias is not None else None
            if target is None:
                continue
            try:
                if scan_candidate.resolve(strict=True) != target:
                    continue
            except (OSError, RuntimeError):
                continue
            alias_targets[scan_candidate] = target
        if scan_candidate.is_dir():
            paths.append(scan_candidate)
    manual_uploads = manual_uploads or {}
    result: dict[str, Any] = {
        "path": str(path) if path else None,
        "paths": [str(candidate) for candidate in paths],
        "path_exists": bool(paths),
        "video_count": 0,
        "subtitle_count": 0,
        "completed_video_count": 0,
        "completed_episode_count": 0,
        "episodes": [],
        "files": [],
    }
    if not paths:
        return result
    for scan_index, scan_path in enumerate(paths):
        scope = alias_targets.get(scan_path)
        if scope is None:
            scope = scan_path.resolve()
        else:
            try:
                if scan_path.resolve(strict=True) != scope:
                    continue
            except (OSError, RuntimeError):
                continue
        for file_path in scope.rglob("*"):
            if is_hardsub_staging(file_path.name):
                continue
            extension = video_extension(file_path)
            suffix = extension if extension in VIDEO_EXTENSIONS else file_path.suffix.lower()
            if suffix not in VIDEO_EXTENSIONS and suffix not in SUB_EXTENSIONS:
                continue
            try:
                stat = regular_scan_file(file_path, scope)
                if stat is None:
                    continue
                # Keep the original path for upload receipts and catalog
                # output, alongside the canonical path for qB claims.
                actual_path = file_path
                file_path = scan_path / file_path.relative_to(scope)
            except OSError:
                # 扫描与删除并发(或悬空 symlink): 跳过该文件, 不让整部
                # 番剧的 item 构建因单文件竞态失败。
                continue
            qb = qb_by_host_path.get(str(actual_path)) or qb_by_host_path.get(str(file_path))
            if qb is None:
                for actual_parent, logical_parent in zip(actual_path.parents, file_path.parents, strict=False):
                    candidate = qb_by_host_path.get(str(actual_parent)) or qb_by_host_path.get(str(logical_parent))
                    if candidate and candidate.get("_file_root"):
                        qb = candidate
                        break
                    if logical_parent == scan_path.parent:
                        break
            progress = qb.get("progress") if qb else None
            allocated_size = int(getattr(stat, "st_blocks", 0) or 0) * 512
            sparse_partial = bool(
                suffix in VIDEO_EXTENSIONS
                and stat.st_size > 8_000_000
                and allocated_size > 0
                and allocated_size < int(stat.st_size * 0.85)
            )
            manual_upload = manual_uploads.get(manual_upload_key(file_path))
            manual_completed = False
            binding = verified_upload_binding(manual_upload, file_path, stat)
            if isinstance(manual_upload, dict) and ("binding" not in manual_upload or binding is not None):
                try:
                    manual_completed = int(manual_upload.get("size") or -1) == int(stat.st_size) and not sparse_partial
                except (TypeError, ValueError):
                    manual_completed = False
            qb_completed = qb is not None and qb_file_ready(qb)
            pending_upload = bool(manual_completed and qb and not qb_completed)
            completed = qb_completed
            if (suffix in VIDEO_EXTENSIONS and manual_completed) or (not qb and suffix in VIDEO_EXTENSIONS and stat.st_size > 2_000_000 and not sparse_partial):
                completed = True
            container_truncated = bool(completed and suffix in VIDEO_EXTENSIONS and path_container_is_truncated(actual_path))
            if container_truncated:
                completed = False
            if completed and blocked_writers and blocks_observed_video(
                blocked_writers, file_path, stat, owns_pending_upload=pending_upload,
            ):
                completed = False
            # 与媒体扫描同一解析器: extract 对「[SP01]」解不出集号(候选集会空),
            # parse 同时给出集号与 kind(SP N 与正片第 N 集不再混在同一列表)。
            episode, _season, episode_kind = parse_media_episode(file_path.name, 1)
            upload_episode = binding is not None and binding.episode is not None and binding.episode_kind is not None
            if binding is not None and upload_episode:
                episode, episode_kind = binding.episode, binding.episode_kind or episode_kind
            path_relative = str(file_path.relative_to(scan_path))
            relative = path_relative
            if len(paths) > 1:
                relative = f"{scan_path.parent.name}/{relative}"
            entry = {
                "name": file_path.name,
                "relative": relative,
                "path_relative": path_relative,
                "scan_path_index": scan_index,
                "size": stat.st_size,
                "mtime_ns": int(getattr(stat, "st_mtime_ns", 0) or 0),
                "allocated_size": allocated_size,
                "episode": episode,
                "episode_kind": episode_kind,
                "kind": "video" if suffix in VIDEO_EXTENSIONS else "subtitle",
                "qb_progress": progress,
                "completed": completed,
                "manual_upload": manual_completed,
                "manual_upload_pending_qb": pending_upload,
                "sparse_partial": sparse_partial,
                **({"truncated": True} if container_truncated else {}),
            }
            if binding is not None:
                entry["upload_binding_fingerprint"] = upload_binding_fingerprint(stat)
            if completed and suffix in VIDEO_EXTENSIONS:
                entry["_scanned_fingerprint"] = scan_file_fingerprint(path_relative, stat)
            if upload_episode:
                entry["upload_episode_bound"] = True
            result["files"].append(entry)
            if suffix in VIDEO_EXTENSIONS:
                result["video_count"] += 1
                if completed:
                    result["completed_video_count"] += 1
                    if episode is not None:
                        result["episodes"].append(episode)
            else:
                result["subtitle_count"] += 1
    result["files"].sort(key=lambda x: x["relative"])
    apply_directory_numbers(result["files"])
    result["episodes"] = sorted({row["episode"] for row in result["files"]
                                 if row["kind"] == "video" and row["completed"] and row["episode"] is not None})
    result["completed_episode_count"] = len(result["episodes"])
    return result
