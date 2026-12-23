"""Conservative ownership checks before deleting media through qBittorrent."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

from .media_formats import VIDEO_EXTENSIONS


def qb_media_path(value: object) -> PurePosixPath | None:
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return None
    if "\\" in value or "\0" in value or ".." in value.split("/"):
        return None
    return PurePosixPath(value)


def qb_task_receipt(task: object) -> dict[str, Any] | None:
    if not isinstance(task, dict):
        return None
    added_on = task.get("added_on")
    directory = qb_media_path(task.get("save_path"))
    if type(added_on) is not int or added_on <= 0 or directory is None:
        return None
    return {"added_on": added_on, "save_path": str(directory)}


def qb_progress(task: dict[str, Any]) -> float | None:
    value = task.get("progress")
    if value is None or isinstance(value, bool):
        return None
    try:
        progress = float(value)
    except (TypeError, ValueError):
        return None
    return progress if math.isfinite(progress) and 0 <= progress <= 1 else None


def sole_video_path(task: dict[str, Any], files: list[dict[str, Any]]) -> PurePosixPath | None:
    save = qb_media_path(task.get("save_path"))
    content = qb_media_path(task.get("content_path"))
    if save is None or content is None or save not in content.parents or content.suffix.lower() not in VIDEO_EXTENSIONS:
        return None
    if len(files) != 1:
        return None
    filename = files[0].get("name")
    if not isinstance(filename, str) or not filename or filename.startswith("/"):
        return None
    if qb_media_path(f"{save}/{filename}") != content:
        return None
    return content


def torrent_file_manifest(task: dict[str, Any], files: object) -> tuple[str, int]:
    """Fingerprint the validated deletion paths and lengths independently of API ordering."""
    save = qb_media_path(task.get("save_path") or task.get("savePath"))
    content = qb_media_path(task.get("content_path") or task.get("contentPath"))
    if save is None or content is None or save not in content.parents or not isinstance(files, list) or not files:
        raise ValueError("无法复核任务文件清单，请选择仅移除任务")

    entries: dict[str, int] = {}
    for file in files:
        if not isinstance(file, dict):
            raise ValueError("任务文件清单无效，请重新发起")
        name, size = file.get("name"), file.get("size")
        if not isinstance(name, str) or any(part in {"", ".", ".."} for part in name.split("/")):
            raise ValueError("任务文件清单包含无效路径，请选择仅移除任务")
        path = qb_media_path(f"{save}/{name}")
        if path is None or (path != content and content not in path.parents):
            raise ValueError("任务文件清单超出已确认目录，请选择仅移除任务")
        if type(size) is not int or size < 0 or name in entries:
            raise ValueError("任务文件清单有重复路径或无效大小，请选择仅移除任务")
        entries[name] = size
    encoded = json.dumps(sorted(entries.items()), ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest(), len(entries)


def other_tasks_may_use_path(path: PurePosixPath, task: dict[str, Any], inventory: Iterable[dict[str, Any]]) -> bool:
    target_hash = str(task.get("hash") or "").lower()
    for other in inventory:
        other_hash = str(other.get("hash") or "").lower()
        if other_hash and other_hash == target_hash:
            continue
        content = qb_media_path(other.get("content_path") or other.get("contentPath"))
        if content is None:
            save = qb_media_path(other.get("save_path") or other.get("savePath"))
            if save is None or save == path or save in path.parents or path in save.parents:
                return True
        elif content == path or content in path.parents or path in content.parents:
            # A multi-file torrent advertises its containing directory.
            return True
    return False


def same_torrent_in(task: dict[str, Any], inventory: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    target_hash = str(task.get("hash") or "").lower()
    if not target_hash:
        return None
    for current in inventory:
        if str(current.get("hash") or "").lower() != target_hash:
            continue
        keys = ("name", "save_path", "content_path", "added_on")
        return current if all(current.get(key) == task.get(key) for key in keys) else None
    return None


def has_unstable_paths(task: dict[str, Any]) -> bool:
    return str(task.get("state") or "").lower() in {
        "moving", "checkingresumedata", "checkingdl", "checkingup", "allocating",
    }
