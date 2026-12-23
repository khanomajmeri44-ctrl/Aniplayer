"""Read-only diagnostics for an existing media root."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any

from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang
from ..rules.torrent_deletion import qb_media_path


def check_media_root(
    root: dict[str, Any],
    *,
    smb_mount_key: Callable[[Path], str | None],
    sync_ready: Callable[[], bool],
) -> dict[str, bool]:
    host = Path(root["host_path"])
    enabled = bool(root["enabled"])
    primary = bool(root["is_primary"])
    smb = root.get("mount_type") == "smb"
    mapping = qb_media_path(root.get("downloader_path"))
    downloader_ok = mapping is not None and mapping != PurePosixPath("/")
    mount_verified = enabled and smb and smb_mount_key(host) is not None
    readable, writable = False, False
    if enabled and host.is_absolute() and (not smb or mount_verified):
        with suppress(OSError, MediaStorageBusy, MediaStorageHang):
            readable, writable = MEDIA_STORAGE_GUARD.directory_permissions(host)
    result = {
        "ok": readable and (not primary or (writable and downloader_ok)),
        "enabled": enabled,
        "readable": readable,
        "writable": writable,
        "downloader_mapping": downloader_ok,
        "ab_sync_ready": bool(sync_ready()),
    }
    if smb:
        result["smb_mount_verified"] = mount_verified
    return result
