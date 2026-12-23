"""Torrent metadata and upload target rules, shared by all upload entry points."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from ..catalog.build import VIDEO_EXTENSIONS as VIDEO_EXTENSIONS
from ..rules.paths import DownloadPaths, ensure_under_download_root, safe_basename
from ..rules.sources import torrent_hash_from_url
from ..rules.torrent_metadata import bdecode as bdecode
from ..rules.torrent_metadata import decode_torrent_text as decode_torrent_text
from ..rules.torrent_metadata import read_torrent_metadata

SUB_EXTENSIONS = {
    ".ass",
    ".dfxp",
    ".lrc",
    ".mpl2",
    ".sami",
    ".sbv",
    ".smi",
    ".srt",
    ".ssa",
    ".sub",
    ".ttml",
    ".vtt",
}


class UploadSizeMismatchError(ValueError):
    def __init__(self, expected_size: int, upload_size: int, target_name: str):
        self.expected_size = int(expected_size)
        self.upload_size = int(upload_size)
        self.target_name = target_name
        super().__init__("上传文件大小与目标种子文件大小差异较大")


def torrent_content_entries(data: bytes) -> list[dict[str, Any]]:
    return read_torrent_metadata(data)[1]


def verified_source_torrent(data: bytes, source_url: str, source_hash: str | None) -> tuple[str, list[dict[str, Any]]]:
    identity, entries = read_torrent_metadata(data)
    advertised = (str(source_hash or "").strip().lower(), torrent_hash_from_url(source_url))
    if any(expected and expected != identity for expected in advertised):
        raise ValueError("下载到的种子标识与登记来源不一致")
    return identity, entries


def validate_torrent_destinations(
    settings: DownloadPaths, save_path: Path, entries: list[dict[str, Any]]
) -> None:
    """Reject local aliases that would let qB write to a different media file."""
    base = ensure_under_download_root(settings, save_path)
    if base.is_symlink():
        raise ValueError("种子保存目录是符号链接")
    directories: set[Path] = set()
    for entry in entries:
        relative = Path(entry["path"])
        path = base
        for index, part in enumerate(relative.parts):
            path /= part
            is_file = index == len(relative.parts) - 1
            if not is_file and path in directories:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                break
            if stat.S_ISLNK(info.st_mode) or (is_file and info.st_nlink > 1):
                raise ValueError("种子保存路径包括符号链接或硬链接")
            if (is_file and not stat.S_ISREG(info.st_mode)) or (not is_file and not stat.S_ISDIR(info.st_mode)):
                raise ValueError("种子保存路径与现有文件或目录冲突")
            if not is_file:
                directories.add(path)


def torrent_content_paths(data: bytes) -> list[str]:
    return [str(entry["path"]) for entry in torrent_content_entries(data)]


def choose_torrent_content_path(content_paths: list[str], upload_name: str) -> str:
    upload_basename = safe_basename(upload_name)
    allowed_paths = [
        path
        for path in content_paths
        if Path(path).suffix.lower() in VIDEO_EXTENSIONS or Path(path).suffix.lower() in SUB_EXTENSIONS
    ]
    if not allowed_paths:
        raise ValueError("torrent 中没有可上传的视频或字幕目标")
    exact = [path for path in allowed_paths if Path(path).name == upload_basename]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise ValueError("torrent 中存在同名文件，无法确定上传目标")
    if len(allowed_paths) == 1:
        return allowed_paths[0]
    upload_suffix = Path(upload_basename).suffix.lower()
    same_suffix = [path for path in allowed_paths if Path(path).suffix.lower() == upload_suffix]
    if len(same_suffix) == 1:
        return same_suffix[0]
    raise ValueError("torrent 包含多个文件，无法自动确定上传目标文件名")


def choose_torrent_content_entry(content_entries: list[dict[str, Any]], upload_name: str) -> dict[str, Any]:
    by_path = {str(entry.get("path") or ""): entry for entry in content_entries}
    chosen = choose_torrent_content_path(list(by_path), upload_name)
    return by_path[chosen]


def upload_size_mismatch(expected_size: int | None, upload_size: int | None) -> bool:
    expected = int(expected_size or 0)
    actual = int(upload_size or 0)
    if expected <= 0 or actual <= 0:
        return False
    diff = abs(expected - actual)
    tolerance = max(8 * 1024 * 1024, int(expected * 0.02))
    return diff > tolerance


def unique_upload_copy_target(settings: DownloadPaths, target: Path, upload_name: str) -> Path:
    base_name = safe_basename(upload_name)
    candidate = target.parent / base_name if base_name else target
    if candidate == target:
        candidate = target.with_name(f"{target.stem}.uploaded{target.suffix}")
    candidate = ensure_under_download_root(settings, candidate)
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for index in range(1, 1000):
        numbered = candidate.with_name(f"{stem} ({index}){suffix}")
        if not numbered.exists():
            return numbered
    raise ValueError("无法生成不重名的保留副本文件名")
