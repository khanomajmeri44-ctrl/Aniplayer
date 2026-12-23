"""Bind media writes to the configured SMB mount even during a detach."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Any

from ..rules.smb_locations import (
    SMB_FILESYSTEMS,
    SmbLocation,
    open_linux_mount_root,
    read_linux_mount_table,
    require_linux_mount_id,
)


class UploadStorageUnavailable(ValueError):
    """A managed SMB destination cannot safely receive writes."""


class UploadDirectories:
    def __init__(
        self, roots: Callable[[], list[dict[str, Any]]], active_root: Callable[[], Path] | None,
        managed_smb_directory: Path,
    ) -> None:
        self.roots = roots
        self.active_root = active_root
        self.managed_smb_directory = managed_smb_directory

    def _registered_root(self, path: Path) -> dict[str, Any] | None:
        roots = self.roots()
        if self.active_root is not None:
            active = self.active_root()
            managed_active = active.is_relative_to(self.managed_smb_directory) or any(
                root["mount_type"] == "smb" and Path(root["host_path"]) == active for root in roots
            )
            if managed_active and not path.is_relative_to(active):
                raise UploadStorageUnavailable("媒体目录的 SMB 挂载路径已变化，写入已暂停")
        return max(
            (root for root in roots if path.is_relative_to(Path(root["host_path"]))),
            key=lambda root: len(Path(root["host_path"]).parts),
            default=None,
        )

    def require_stable_source(self, selected: Path, resolved: Path) -> None:
        """Keep canonicalization from rerouting a sidecar outside its selected share."""
        if selected.parent == resolved.parent:
            return
        root = self._registered_root(selected)
        if selected.is_relative_to(self.managed_smb_directory) or (root is not None and root["mount_type"] == "smb"):
            raise UploadStorageUnavailable("片源的 SMB 目录已被重定向，字幕写入已暂停")

    @contextmanager
    def directory(self, path: Path, create: bool, mode: int) -> Iterator[Path]:
        root = self._registered_root(path)
        if root is None or root["mount_type"] != "smb":
            if path.is_relative_to(self.managed_smb_directory):
                raise UploadStorageUnavailable("媒体目录的 SMB 挂载未登记，写入已暂停")
            if create:
                path.mkdir(mode=mode, parents=True, exist_ok=True)
            yield path
            return

        host = Path(root["host_path"])
        relative = path.relative_to(host)
        location = SmbLocation.from_fields(root["smb_server"], root["smb_share"])
        table = read_linux_mount_table()
        mount = table.get(str(host)) if table is not None else None
        if (not root["enabled"] or ".." in relative.parts or location is None or mount is None
                or mount.filesystem not in SMB_FILESYSTEMS or not location.matches_mount(mount.source, mount.mount_root)):
            raise UploadStorageUnavailable("媒体目录的 SMB 挂载不可用或来源不符，写入已暂停")

        with ExitStack() as opened:
            try:
                descriptor = opened.enter_context(open_linux_mount_root(host, mount.mount_id))
                for part in relative.parts:
                    descriptor = self._open_child(opened, descriptor, part, create, mode)
                    require_linux_mount_id(descriptor, mount.mount_id)
            except FileNotFoundError:
                if not create:
                    raise
                raise UploadStorageUnavailable("媒体目录的 SMB 挂载已变化，写入已暂停") from None
            except OSError as exc:
                raise UploadStorageUnavailable("无法确认媒体目录的 SMB 挂载，写入已暂停") from exc
            # Resolving this alias would discard the held mount identity.
            yield Path("/proc/self/fd") / str(descriptor)

    @staticmethod
    def _open_child(opened: ExitStack, parent: int, name: str, create: bool, mode: int) -> int:
        flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            child = os.open(name, flags, dir_fd=parent)
        except FileNotFoundError:
            if not create:
                raise
            with suppress(FileExistsError):
                os.mkdir(name, mode=mode, dir_fd=parent)
            child = os.open(name, flags, dir_fd=parent)
        opened.callback(os.close, child)
        return child
