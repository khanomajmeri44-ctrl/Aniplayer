"""Keep HLS output tied to its configured SMB source after FFmpeg exits."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .transcode_input import TranscodeInputChanged, TranscodeInputUnavailable

HLS_MOUNT_SOURCE = "_hls_mount_source"


class TranscodeMounts:
    def __init__(self, roots: Callable[[], list[dict[str, Any]]], mount_key: Callable[[int, Path], str | None]) -> None:
        self._roots = roots
        self._mount_key = mount_key

    def _smb_roots(self) -> list[tuple[Path, int]]:
        return [(Path(row["host_path"]), int(row["id"])) for row in self._roots() if row["mount_type"] == "smb"]

    @staticmethod
    def _root_id(path: Path, roots: list[tuple[Path, int]]) -> int | None:
        return max(
            ((len(root.parts), root_id) for root, root_id in roots if root.is_absolute() and path.is_relative_to(root)),
            default=(0, None),
        )[1]

    def capture(self, path: Path) -> dict[str, Any] | None:
        root_id = self._root_id(path, self._smb_roots())
        if root_id is None:
            return None
        mount_key = self._require_mount(root_id, path)
        return {"root_id": root_id, "path": str(path), "mount_key": mount_key}

    def needs_new_cache(self, status: dict[str, Any]) -> bool:
        return HLS_MOUNT_SOURCE not in status and "_input_source" not in status and bool(self._smb_roots())

    def check(self, status: dict[str, Any]) -> None:
        if HLS_MOUNT_SOURCE in status:
            source = status[HLS_MOUNT_SOURCE]
            if source is None:
                return
            path = self._source_path(source)
            root_id = source.get("root_id")
            mount_key = source.get("mount_key")
            if type(root_id) is not int or not isinstance(mount_key, str):
                raise TranscodeInputUnavailable
            if self._require_mount(root_id, path) != mount_key:
                raise TranscodeInputChanged
            return
        if "_input_source" in status:
            path = self._source_path(status["_input_source"])
            root_id = self._root_id(path, self._smb_roots())
            if root_id is not None:
                self._require_mount(root_id, path)
            return
        if self.needs_new_cache(status):
            raise TranscodeInputChanged

    @staticmethod
    def _source_path(source: Any) -> Path:
        value = source.get("path") if isinstance(source, dict) else None
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise TranscodeInputUnavailable
        return Path(value)

    def _require_mount(self, root_id: int, path: Path) -> str:
        mount_key = self._mount_key(root_id, path.parent)
        if mount_key is None:
            raise TranscodeInputChanged
        return mount_key
