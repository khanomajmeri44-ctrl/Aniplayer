"""File discovery and storage identity checks for persistent media-root scans."""
from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from ..media_storage import MEDIA_STORAGE_GUARD
from ..rules.folder_identity import is_hardsub_staging
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..rules.smb_locations import SMB_FILESYSTEMS, SmbLocation

_DEFAULT_IGNORES = {
    ".abopt-journals", ".ab-upload-journals", ".ab-media-locks", ".qp-aliases",
    ".transcode", "transcode-cache", "@eadir", "$recycle.bin", "#recycle", ".snapshot",
}


def regular_scan_file(path: Path, root: Path) -> os.stat_result | None:
    """Read metadata without following the leaf or accepting a retargeted parent."""
    try:
        if not path.parent.is_relative_to(root) or path.parent.resolve(strict=True) != path.parent:
            return None
    except FileNotFoundError:
        return None
    return _regular_file_stat(path)


def _regular_file_stat(path: Path) -> os.stat_result | None:
    try:
        info = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    return info if stat.S_ISREG(info.st_mode) else None


def _ignore(path: Path, root: Path, patterns: list[str]) -> bool:
    parts = path.relative_to(root).parts
    if any(part.casefold() in _DEFAULT_IGNORES or part.startswith(".") for part in parts):
        return True
    relative = "/".join(parts)
    return any(fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(path.name, pattern) for pattern in patterns)


def _raise_scan_error(error: OSError) -> None:
    # os.walk otherwise returns an incomplete list as if the skipped tree were empty.
    raise error


def scan_file_stamp(relative: str, observed: os.stat_result) -> str:
    version = (observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns, observed.st_ctime_ns)
    return scan_version_stamp(relative, version)


def scan_version_stamp(relative: str, version: tuple[int, int, int, int, int]) -> str:
    return "\0".join(map(str, (relative, *version)))


def scan_file_fingerprint(relative: str, observed: os.stat_result) -> str:
    return hashlib.sha1(scan_file_stamp(relative, observed).encode("utf-8", "surrogateescape")).hexdigest()


def scan_listing_fingerprint(stamps: Iterable[str]) -> str:
    rows = sorted(stamps)
    digest = hashlib.sha1("\0".join(rows).encode("utf-8", "surrogateescape")).hexdigest()
    return f"{len(rows)}:{digest}"


def discover_video_stats(
    root: Path, depth: int, patterns: list[str], canceled: Callable[[], bool],
    *, start: Path | None = None, excluded: frozenset[Path] = frozenset(),
) -> Iterator[tuple[Path, os.stat_result]]:
    for current, dirs, files in os.walk(start or root, followlinks=False, onerror=_raise_scan_error):
        if canceled():
            raise InterruptedError("扫描已取消")
        directory = Path(current)
        if directory.resolve(strict=True) != directory:
            raise OSError("扫描期间媒体目录已变更")
        relative_depth = len(directory.relative_to(root).parts)
        dirs[:] = [
            name for name in dirs
            if relative_depth < depth and not _ignore(directory / name, root, patterns)
            and directory / name not in excluded
            and not (directory / name).is_symlink()
        ]
        for name in files:
            path = directory / name
            if (video_extension(path) not in VIDEO_EXTENSIONS or is_hardsub_staging(path.name)
                    or _ignore(path, root, patterns)):
                continue
            observed = _regular_file_stat(path)
            if observed is not None:
                yield path, observed


def discover_videos(root: Path, depth: int, patterns: list[str], canceled: Callable[[], bool]) -> list[Path]:
    return [path for path, _ in discover_video_stats(root, depth, patterns, canceled)]


def traversable_scan_directory(path: Path, root: Path, depth: int, patterns: list[str]) -> bool:
    if path == root or not path.is_relative_to(root) or len(path.relative_to(root).parts) > depth:
        return False
    return all(
        not _ignore(parent, root, patterns)
        for parent in (path, *path.parents) if parent != root and parent.is_relative_to(root)
    )


def scan_mount_key(mount: dict[str, str], *, include_bind_root: bool = False) -> str:
    # Persist endpoint identity without the per-mount device/inode or source strings.
    description = "\0".join(mount[key] for key in ("path", "filesystem", "source"))
    if include_bind_root and mount.get("mount_root"):
        description += "\0" + mount["mount_root"]
    return hashlib.sha256(description.encode("utf-8", "surrogateescape")).hexdigest()


@dataclass(frozen=True)
class ScanStorage:
    device: int
    inode: int
    mount_key: str
    linux_mount_id: str = ""

    def require_same_root(self, root: Path) -> None:
        try:
            info = root.stat(follow_symlinks=False)
        except OSError as exc:
            raise OSError("扫描期间媒体挂载已变更") from exc
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (self.device, self.inode):
            raise OSError("扫描期间媒体挂载已变更")

    @classmethod
    def for_mount(cls, directory: Path, mount_key: str, *, linux_mount_id: str = "") -> ScanStorage:
        if linux_mount_id:
            info = MEDIA_STORAGE_GUARD.stat_mount_root(directory, linux_mount_id)
        else:
            info = directory.stat(follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("媒体扫描目录已变更")
        return cls(info.st_dev, info.st_ino, mount_key, linux_mount_id)

    @classmethod
    def capture(
        cls, root: Path, smb: bool, mounts: list[dict[str, str]], *, smb_config: tuple[str, str],
    ) -> ScanStorage:
        if smb:
            matches = [row for row in mounts if row["path"] == str(root) and row["filesystem"] in SMB_FILESYSTEMS]
        else:
            matches = [row for row in mounts if root.is_relative_to(row["path"])]
        mount = max(matches, key=lambda row: len(Path(row["path"]).parts), default=None)
        if mount is None:
            raise OSError("SMB 媒体目录尚未挂载" if smb else "无法确认媒体目录所属挂载")
        # Legacy rows without SMB configuration retain the mount continuity check.
        if smb and any(smb_config):
            expected = SmbLocation.from_fields(*smb_config)
            if expected is None or not expected.matches_mount(mount["source"], mount.get("mount_root", "")):
                raise OSError("SMB 挂载来源与配置不一致")
        return cls.for_mount(root, scan_mount_key(mount), linux_mount_id=mount.get("mount_id", "") if smb else "")
