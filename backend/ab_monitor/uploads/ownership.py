"""Subscription provenance for a specific installed upload."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..rules.episodes import safe_episode_number
from ..rules.torrent_deletion import qb_media_path, qb_task_receipt


@dataclass(frozen=True)
class UploadBinding:
    subscription_id: int
    episode: int | float | None = None
    episode_kind: str | None = None

    @classmethod
    def from_record(cls, value: Any) -> UploadBinding | None:
        if not isinstance(value, dict):
            return None
        subscription_id = value.get("subscription_id")
        if type(subscription_id) is not int or subscription_id <= 0:
            return None
        number = safe_episode_number(value.get("episode"))
        kind = value.get("episode_kind")
        if not isinstance(kind, str) or kind not in {"tv", "sp"}:
            return cls(subscription_id)
        return cls(subscription_id, number, kind)

    def record(self, identity: tuple[int, int, int, int]) -> dict[str, Any]:
        return {
            "subscription_id": self.subscription_id,
            "episode": self.episode,
            "episode_kind": self.episode_kind,
            "identity": list(identity),
        }


def _uploaded_file_identity(observed: os.stat_result) -> tuple[int, int, int, int]:
    return observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns


def upload_binding_fingerprint(observed: os.stat_result) -> str:
    return hashlib.sha256(repr(_uploaded_file_identity(observed)).encode("ascii")).hexdigest()


def verified_upload_binding(
    record: Any, path: Path, observed: os.stat_result | None = None,
) -> UploadBinding | None:
    if not isinstance(record, dict):
        return None
    value = record.get("binding")
    if not isinstance(value, dict):
        return None
    binding = UploadBinding.from_record(value)
    if binding is None:
        return None
    if observed is None:
        try:
            observed = path.lstat()
        except OSError:
            return None
    identity = list(_uploaded_file_identity(observed))
    return binding if stat.S_ISREG(observed.st_mode) and value.get("identity") == identity else None



def qb_finalization_receipt(task: object) -> dict[str, Any] | None:
    receipt = qb_task_receipt(task)
    if receipt is None or not isinstance(task, dict):
        return None
    content = qb_media_path(task.get("content_path"))
    if content is not None:
        receipt["content_path"] = str(content)
    elif task.get("content_path"):
        return None
    if "media" in task:
        media = task["media"]
        if not isinstance(media, dict):
            return None
        path = qb_media_path(media.get("path"))
        identity = media.get("identity")
        if path is None or not isinstance(identity, (list, tuple)) or len(identity) != 4:
            return None
        if any(type(part) is not int for part in identity):
            return None
        receipt["media"] = {"path": str(path), "identity": list(identity)}
    return receipt
