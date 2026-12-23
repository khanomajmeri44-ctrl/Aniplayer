"""Prepare and apply a verified file choice for a single-episode torrent."""

from __future__ import annotations

import hashlib
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from ..rules.episodes import extract_episode_number, extract_special_episode_number
from ..rules.folder_identity import is_extra_release, is_hardsub_staging
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..rules.resources import require_resource_episode
from ..rules.sources import torrent_hash_from_url
from ..rules.torrent_deletion import qb_task_receipt, torrent_file_manifest
from ..rules.torrent_metadata import verify_torrent_source


@dataclass(frozen=True)
class EpisodeTorrentFiles:
    episode: int | float
    token: str
    files: dict[str, int]
    unavailable: bool
    existing_task_hash: str | None = None

    def preview(self) -> dict[str, Any]:
        return {
            "episode": self.episode,
            "token": self.token,
            "unavailable": self.unavailable,
            "files": [{"path": path, "size": size} for path, size in self.files.items()],
        }


def inspect_episode_torrent(
    source: dict[str, Any], fetch: Callable[[str], bytes],
) -> EpisodeTorrentFiles:
    episode = require_resource_episode(source.get("episode"))
    url = str(source.get("url") or "")
    source_hash = str(source.get("hash") or "")
    token = hashlib.sha256(f"{source_hash}\0{url}\0{source.get('magnet') or ''}".encode()).hexdigest()
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        return EpisodeTorrentFiles(episode, token, {}, True)
    try:
        content = fetch(url)
    except InterruptedError:
        raise
    except (OSError, RuntimeError, ValueError):
        return EpisodeTorrentFiles(episode, token, {}, True)
    # Verification errors are not a reason to submit a different file.
    metadata = verify_torrent_source(content, source_hash, torrent_hash_from_url(url))
    video_files = _video_versions(metadata.entries, special=source.get("episode_kind") == "sp")
    return EpisodeTorrentFiles(episode, metadata.qb_id, video_files, False)


def _video_episode(path: PurePosixPath) -> tuple[bool, int | float] | None:
    # Version-only filenames can live under episode-numbered directories.
    for label in (path.stem, *reversed(path.parts[:-1])):
        special = extract_special_episode_number(label)
        if special is not None:
            return True, special
        number = extract_episode_number(label)
        if number is not None:
            return False, number
    return None


def _video_versions(entries: list[dict[str, Any]], *, special: bool) -> dict[str, int]:
    video_files: dict[str, int] = {}
    numbers = set()
    for row in entries:
        path = PurePosixPath(row["path"])
        if (video_extension(path) not in VIDEO_EXTENSIONS
                or is_extra_release(path.name, allow_numbered_specials=special)
                or is_hardsub_staging(path.name)):
            continue
        identity = _video_episode(path)
        if identity is not None:
            is_special, number = identity
            if is_special != special:
                continue
            numbers.add(number)
        video_files[row["path"]] = row["size"]
    # Leave multi-episode packs intact even if an RSS title resembles a single.
    return video_files if len(numbers) <= 1 else {}


def existing_task_file_token(task: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    receipt = qb_task_receipt(task)
    if receipt is None:
        raise ValueError("qB 无法确认种子任务，请重新确认种子文件")
    try:
        manifest, _ = torrent_file_manifest(task, rows)
    except ValueError as exc:
        raise ValueError("qB 无法复核文件清单，请重新确认种子文件") from exc
    identity = "\0".join((
        task["hash"].lower(), str(receipt["added_on"]), receipt["save_path"], task["content_path"], manifest,
    ))
    return hashlib.sha256(identity.encode()).hexdigest()


def inspect_existing_episode_torrent(
    source: dict[str, Any], task: dict[str, Any], rows: list[dict[str, Any]],
) -> EpisodeTorrentFiles | None:
    token = existing_task_file_token(task, rows)
    entries = [{"path": row["name"], "size": row["size"]} for row in rows]
    videos = _video_versions(entries, special=source.get("episode_kind") == "sp")
    if len(videos) < 2:
        return None
    return EpisodeTorrentFiles(
        require_resource_episode(source.get("episode")), token, videos, False, task["hash"].lower(),
    )


def confirm_torrent_choices(
    previews: dict[int | float, EpisodeTorrentFiles], raw: Any,
) -> dict[int | float, str]:
    if not isinstance(raw, list) or len(raw) != len(previews):
        raise ValueError("换源资源已更新，请重新确认种子文件")
    confirmed: dict[int | float, str] = {}
    for choice in raw:
        if not isinstance(choice, dict):
            raise ValueError("无效的种子文件选择")
        episode = require_resource_episode(choice.get("episode"))
        preview = previews.get(episode)
        if episode in confirmed or preview is None or choice.get("token") != preview.token:
            raise ValueError("换源资源已更新，请重新确认种子文件")
        path = choice.get("path") or ""
        if not isinstance(path, str) or (len(preview.files) > 1 and path not in preview.files) or (
            len(preview.files) <= 1 and path
        ):
            raise ValueError(f"请选择第 {episode} 集的一个视频文件")
        confirmed[episode] = path
    return confirmed


def video_priority_rows(
    preview: EpisodeTorrentFiles, rows: list[dict[str, Any]], selected: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    def matches(paths: dict[str, int]) -> dict[str, dict[str, Any]]:
        matched = {}
        for path, size in paths.items():
            candidates = [row for row in rows if row.get("name") == path and row.get("size") == size]
            if len(candidates) != 1:
                return {}
            row = candidates[0]
            if type(row.get("index")) is not int or row["index"] < 0 or type(row.get("priority")) is not int:
                return {}
            matched[path] = row
        return matched

    matched = matches(preview.files)
    if not matched:
        # v2 metainfo may expose paths relative to the torrent name. qB can
        # include that outer directory. Accept only one common prefix.
        prefixes = {str(row.get("name") or "").split("/", 1)[0] for row in rows if "/" in str(row.get("name") or "")}
        alternatives = [(prefix, matches({f"{prefix}/{path}": size for path, size in preview.files.items()}))
                        for prefix in prefixes]
        valid = [(prefix, result) for prefix, result in alternatives if result]
        if len(valid) == 1:
            prefix, result = valid[0]
            matched = {path: result[f"{prefix}/{path}"] for path in preview.files}
    if not matched or len({row["index"] for row in matched.values()}) != len(preview.files):
        raise ValueError("qB 文件列表与确认的种子不一致，已停止提交")
    return matched[selected], [row for path, row in matched.items() if path != selected]
