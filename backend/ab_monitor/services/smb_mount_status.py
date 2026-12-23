"""Bounded status observations for registered SMB shares."""

from __future__ import annotations

import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal

from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang
from ..rules.smb_locations import SMB_FILESYSTEMS, LinuxMount, SmbLocation, read_linux_mount_table

_STATUS_BUDGET = 0.75
_WRITE_PROBE_BUDGET = 8.0
_MAX_PARALLEL_CHECKS = 4


@dataclass(frozen=True, slots=True)
class MountStatus:
    state: Literal["mounted", "unmounted", "mismatch", "unknown"]
    writable: bool = False


def _write_probe(descriptor: int) -> bool:
    name = f".aniplayer-write-probe-{secrets.token_hex(12)}"
    try:
        probe = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=descriptor)
        try:
            return os.write(probe, b"probe") == len(b"probe")
        finally:
            try:
                os.close(probe)
            finally:
                os.unlink(name, dir_fd=descriptor)
    except OSError:
        return False


def _observe(
    root: dict[str, Any],
    *,
    mounts: dict[str, LinuxMount] | None,
    deadline: float,
    write: bool = False,
) -> MountStatus:
    endpoint = str(root.get("host_path") or "")
    if mounts is None or not endpoint:
        return MountStatus("unknown")
    mount = mounts.get(endpoint)
    if mount is None or mount.filesystem == "autofs":
        return MountStatus("unmounted")
    location = SmbLocation.from_fields(str(root.get("smb_server") or ""), str(root.get("smb_share") or ""))
    if mount.filesystem not in SMB_FILESYSTEMS or (
        location is not None and not location.matches_mount(mount.source, mount.mount_root)
    ):
        return MountStatus("mismatch")
    if location is None:
        return MountStatus("unknown")
    budget = deadline - time.monotonic()
    if budget <= 0:
        return MountStatus("unknown")

    def inspect(descriptor: int) -> bool:
        if write:
            if time.monotonic() >= deadline:
                raise MediaStorageBusy("主媒体目录写入探测已超时")
            return _write_probe(descriptor)
        return os.access(".", os.W_OK | os.X_OK, dir_fd=descriptor)

    try:
        writable = MEDIA_STORAGE_GUARD.inspect_mount_root(Path(endpoint), mount.mount_id, budget, inspect, write=write)
    except (OSError, MediaStorageBusy, MediaStorageHang):
        return MountStatus("unknown")
    return MountStatus("mounted", writable)


def observe_smb_mount(root: dict[str, Any], *, probe_writable: bool) -> MountStatus:
    deadline = time.monotonic() + (_WRITE_PROBE_BUDGET if probe_writable else _STATUS_BUDGET)
    return _observe(root, mounts=read_linux_mount_table(), deadline=deadline, write=probe_writable)


def observe_smb_mounts(roots: list[dict[str, Any]]) -> list[MountStatus]:
    if not roots:
        return []
    deadline = time.monotonic() + _STATUS_BUDGET
    observe = partial(_observe, mounts=read_linux_mount_table(), deadline=deadline)
    with ThreadPoolExecutor(max_workers=min(_MAX_PARALLEL_CHECKS, len(roots))) as pool:
        return list(pool.map(observe, roots))
