from __future__ import annotations

import re
import urllib.parse
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from .torrent_deletion import qb_media_path

QB_ALIAS_DIRNAME = ".qb-aliases"
_LEGACY_DOWNLOAD_ROOT = PurePosixPath("/downloads")
DownloadMounts = dict[PurePosixPath, Path | None]


class DownloadRoot(Protocol):
    @property
    def downloads_host(self) -> Path: ...


class DownloadPaths(DownloadRoot, Protocol):
    @property
    def downloads_host(self) -> Path: ...
    @property
    def path_aliases(self) -> dict[str, str]: ...


class PathAccess(Protocol):
    def resolve(self, path: Path, *, strict: bool = False) -> Path: ...
    def exists(self, path: Path) -> bool: ...
    def is_symlink(self, path: Path) -> bool: ...


class LocalPathAccess:
    def resolve(self, path: Path, *, strict: bool = False) -> Path:
        return path.resolve(strict=strict)

    def exists(self, path: Path) -> bool:
        return path.exists()

    def is_symlink(self, path: Path) -> bool:
        return path.is_symlink()


def ab_safe_path_segment(value: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value or "")
    text = text.replace("\ufffd", " ")
    text = "".join(" " if 0xE000 <= ord(ch) <= 0xF8FF else ch for ch in text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text or "Unknown"


def download_container_root(settings: DownloadPaths, path: PurePosixPath) -> PurePosixPath | None:
    """Use the configured primary mount and support existing /downloads tasks."""
    configured = qb_media_path(getattr(settings, "downloader_path", None))
    if configured is not None and configured.parts != ("/",) and path.is_relative_to(configured):
        return configured
    return _LEGACY_DOWNLOAD_ROOT if path.is_relative_to(_LEGACY_DOWNLOAD_ROOT) else None


def registered_download_mounts(roots: Iterable[dict[str, Any]]) -> DownloadMounts:
    """Use each registered container prefix, keeping paused roots as fallbacks."""
    candidates: dict[PurePosixPath, list[tuple[Path, bool]]] = defaultdict(list)
    for root in roots:
        prefix = qb_media_path(root.get("downloader_path"))
        host = Path(str(root.get("host_path") or ""))
        if prefix is not None and prefix != PurePosixPath("/") and host.is_absolute():
            candidates[prefix].append((host, bool(root.get("enabled", True))))
    mounts: DownloadMounts = {}
    for prefix, entries in candidates.items():
        hosts = {host for host, enabled in entries if enabled} or {host for host, _ in entries}
        mounts[prefix] = next(iter(hosts)) if len(hosts) == 1 else None
    return mounts


def _download_mount(
    settings: DownloadPaths, path: PurePosixPath, mounts: DownloadMounts,
) -> tuple[PurePosixPath, Path | None] | None:
    primary = qb_media_path(getattr(settings, "downloader_path", None))
    registered = max((prefix for prefix in mounts if path.is_relative_to(prefix)),
                     key=lambda prefix: len(prefix.parts), default=None)
    if (primary is not None and primary != PurePosixPath("/") and path.is_relative_to(primary)
            and (registered is None or len(primary.parts) >= len(registered.parts))):
        return primary, settings.downloads_host
    if registered is not None:
        return registered, mounts[registered]
    if path.is_relative_to(_LEGACY_DOWNLOAD_ROOT):
        return _LEGACY_DOWNLOAD_ROOT, settings.downloads_host
    return None


def host_path_from_container(settings: DownloadPaths, path_value: str | None) -> Path | None:
    return _host_path_from_container(settings, path_value, getattr(settings, "media_download_mounts", {}))


def _host_path_from_container(
    settings: DownloadPaths, path_value: str | None, mounts: DownloadMounts,
) -> Path | None:
    if not path_value:
        return None
    aliased = False
    for alias, target in sorted(settings.path_aliases.items(), key=lambda item: len(item[0]), reverse=True):
        if path_value == alias:
            path_value = target
            aliased = True
            break
        if path_value.startswith(alias.rstrip("/") + "/"):
            path_value = target.rstrip("/") + path_value[len(alias.rstrip("/")) :]
            aliased = True
            break
    container_path = qb_media_path(path_value)
    if container_path is None:
        return Path(path_value)
    if aliased:
        # Alias destinations are host paths except for the existing /downloads spelling.
        if not container_path.is_relative_to(_LEGACY_DOWNLOAD_ROOT):
            return Path(path_value)
        base = _LEGACY_DOWNLOAD_ROOT
        legacy_mount = _download_mount(settings, base, mounts)
        host = legacy_mount[1] if legacy_mount is not None else settings.downloads_host
    else:
        mount = _download_mount(settings, container_path, mounts)
        if mount is None:
            return Path(path_value)
        base, host = mount
    if host is None:
        return None
    candidate = host / container_path.relative_to(base)
    if base / QB_ALIAS_DIRNAME in container_path.parents:
        try:
            resolved = candidate.resolve()
            if resolved.is_relative_to(host.resolve()):
                return resolved
        except (OSError, RuntimeError):
            pass
    return candidate


def save_path_key(settings: DownloadPaths, value: Any, *, mounts: DownloadMounts | None = None) -> str:
    """Canonical key for comparing an AB save path with a qB task save path.

    Non-ASCII title folders are written to qB through a ``.qb-aliases``
    symlink, so raw strings differ from the subscription's save_path even
    though they point at the same folder.
    """
    path = qb_media_path(value)
    if path is None:
        return ""
    if mounts is None:
        mounts = getattr(settings, "media_download_mounts", {})
    host = _host_path_from_container(settings, str(path), mounts)
    return str(host) if host is not None else ""


def save_path_matches(settings: DownloadPaths, left: Any, right: Any) -> bool:
    left_path, right_path = qb_media_path(left), qb_media_path(right)
    if left_path is None or right_path is None:
        return False
    if left_path == right_path:
        return True
    left_text, right_text = str(left_path), str(right_path)
    mounts: DownloadMounts = getattr(settings, "media_download_mounts", {})
    left_key = save_path_key(settings, left_text, mounts=mounts)
    right_key = save_path_key(settings, right_text, mounts=mounts)
    if left_key and left_key == right_key:
        return True
    # An alias may be a bind mount, which keeps its own resolved pathname.
    if not left_key or not right_key:
        return False
    aliases = []
    for path in (left_path, right_path):
        mount = _download_mount(settings, path, mounts)
        if mount is not None:
            base, host = mount
            if host is not None and base / QB_ALIAS_DIRNAME in path.parents:
                aliases.append(host)
    if not aliases:
        return False
    try:
        left_host, right_host = Path(left_key).resolve(), Path(right_key).resolve()
        return (
            any(left_host.is_relative_to(root) and right_host.is_relative_to(root)
                for root in (host.resolve() for host in aliases))
            and left_host.samefile(right_host)
        )
    except (OSError, RuntimeError, ValueError):
        return False


def qb_file_entries(
    settings: DownloadPaths,
    torrent: dict[str, Any],
    files: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Expand a multi-file qB task without trusting NAS preallocation as completion."""
    save_path = qb_media_path(torrent.get("save_path"))
    if save_path is None:
        return []
    mounts: DownloadMounts = getattr(settings, "media_download_mounts", {})
    expanded: list[dict[str, Any]] = []
    for row in files:
        raw_name = row.get("name")
        if not isinstance(raw_name, str) or "\0" in raw_name:
            continue
        relative = PurePosixPath(raw_name.replace("\\", "/"))
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            continue
        try:
            size = max(0, int(row.get("size") or 0))
            progress = max(0.0, min(1.0, float(row.get("progress") or 0)))
        except (TypeError, ValueError):
            continue
        container_path = str(save_path / relative)
        host_path = _host_path_from_container(settings, container_path, mounts)
        if host_path is None:
            continue
        child = dict(torrent)
        child.update(
            {
                "name": relative.name,
                "content_path": container_path,
                "size": size,
                "completed": int(size * progress),
                "progress": progress,
                "availability": row.get("availability", torrent.get("availability")),
                "priority": row.get("priority"),
                "file_index": row.get("index"),
                "parent_name": torrent.get("name"),
                "parent_hash": torrent.get("hash"),
                "_host_path": str(host_path),
                "_qb_file": True,
            }
        )
        expanded.append(child)
    return expanded


def ensure_under_download_root(settings: DownloadRoot, target: Path, *, files: PathAccess | None = None) -> Path:
    access = files if files is not None else LocalPathAccess()
    root = access.resolve(settings.downloads_host)
    if access.exists(target) and access.is_symlink(target):
        raise ValueError("目标文件是符号链接，拒绝写入")
    resolved_parent = access.resolve(target.parent)
    resolved = resolved_parent / target.name
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("目标路径不在下载目录内") from exc
    return resolved


def safe_basename(filename: str) -> str:
    name = Path(urllib.parse.unquote(filename or "")).name.strip()
    name = name.replace("\x00", "")
    if not name or name in {".", ".."}:
        raise ValueError("文件名无效")
    return name


def ensure_under_directory(root: Path, target: Path, message: str, *, files: PathAccess | None = None) -> Path:
    access = files if files is not None else LocalPathAccess()
    resolved_root = access.resolve(root)
    resolved_parent = access.resolve(target.parent)
    resolved = resolved_parent / target.name
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(message) from exc
    return resolved
