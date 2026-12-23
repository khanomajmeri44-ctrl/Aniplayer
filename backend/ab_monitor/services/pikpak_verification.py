"""Proof that a specific, original PikPak video is safely in the local library.

An opaque drive ID or a filename alone is never proof. A source-owned intake
receipt, the current cloud metadata, the byte checksum and a decoded video
frame must agree before the caller can request permanent deletion.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import parse_qs, urlsplit

from ..capabilities.netdisk import NetdiskDirectoryAccess
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from .fetch_relocations import STATE_DIR, fetch_identity
from .netdisk_files import NetdiskFile, validate_filename
from .netdisk_storage import netdisk_path


class KeepOriginal(Exception):
    """Verification did not succeed. Leave local content and cloud originals intact."""

    def __init__(self, reason: str = "conflict"):
        self.reason = reason
        super().__init__(reason)


def drive_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise KeepOriginal()
    return value


def normalized_hash(value: object) -> str:
    digest = str(value or "").strip().lower()
    return digest if re.fullmatch(r"[0-9a-f]{40}", digest) and digest.strip("0") else ""


def exact_size(value: object) -> int:
    text = str(value or "")
    return int(text) if re.fullmatch(r"[0-9]{1,18}", text) else 0


def matches_source(info_hash: str, magnet: object) -> bool:
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", info_hash):
        return False
    try:
        parsed = urlsplit(str(magnet or ""))
        sources = parse_qs(parsed.query, max_num_fields=256).get("xt", [])
    except ValueError:
        return False
    return parsed.scheme == "magnet" and any(
        xt.casefold() in {"urn:btih:" + info_hash, "urn:btmh:1220" + info_hash} for xt in sources
    )


def in_rolling_window(item: Mapping[str, Any], window: str) -> bool:
    """Only records enrolled by this project's creation path have a receipt.
    Never infer enrollment from a successful transfer or a current default.
    """
    proof = item.get("created_by_project")
    return bool(
        item.get("rolling") is True and window and item.get("rolling_epoch") == window
        and item.get("account_ref") and isinstance(proof, dict)
        and item.get("task_id") and proof.get("task_id") == item["task_id"]
        and proof.get("submitted_at") == item.get("submitted_at")
    )


def check_creation(item: Mapping[str, Any], detail: Mapping[str, Any]) -> None:
    # The API may return a pre-existing task. The authoritative creation
    # timestamp must agree with OUR successful submission, to provider precision.
    try:
        proof = item["created_by_project"]
        opened = float(proof["opened"])
        accepted = float(proof["accepted"])
        created = datetime.fromisoformat(str(detail.get("created_time") or ""))
        if (not created.tzinfo or not 0 < opened <= accepted <= opened + 180
                or not math.floor(opened) <= created.timestamp() <= accepted):
            raise KeepOriginal()
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        raise KeepOriginal() from exc


def verified_source(source: str, digest: str) -> str:
    return f"{source}:gcid:{digest}" if digest else source


def gcid_block_size(size: int) -> int:
    # PikPak's block checksum, compatible with rclone/backend/pikpak/helper.go.
    block = 256 * 1024
    while size > 512 * block and block < 2 * 1024 * 1024:
        block *= 2
    return block


def content_gcid(stream: BinaryIO, size: int, checkpoint: Callable[[], None]) -> str:
    block = gcid_block_size(size)
    digest = hashlib.sha1(usedforsecurity=False)
    remaining = size
    while remaining > 0:
        if remaining == size or (size - remaining) % (8 * 1024 * 1024) == 0:
            checkpoint()
        count = min(block, remaining)
        data = stream.read(count)
        if len(data) != count:
            raise KeepOriginal("integrity")
        digest.update(hashlib.sha1(data, usedforsecurity=False).digest())
        remaining -= count
    if stream.read(1) or size <= 0:
        raise KeepOriginal("integrity")
    return digest.hexdigest()


def decode_frame(fd: int) -> None:
    """Require actual video, excluding cover art. Never follow network/playlist references."""
    directory = "/proc/self/fd" if sys.platform.startswith("linux") else "/dev/fd"
    try:
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1",
            "-protocol_whitelist", "file", "-format_whitelist",
            "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mpegts,avi,mpeg,flv,asf,ogg,rm,mxf",
            "-i", f"{directory}/{fd}", "-map", "0:V:0", "-frames:v", "1", "-vf", "scale=2:2",
            "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
        ], pass_fds=(fd,), timeout=30, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise KeepOriginal("integrity") from exc
    if result.returncode != 0 or len(result.stdout) != 12:
        raise KeepOriginal("integrity")


def _library_path(value: object, root: Path, *, original: bool = False) -> Path:
    path = Path(str(value or ""))
    if not path.is_absolute() or not path.is_relative_to(root) or path.parent == root:
        raise KeepOriginal()
    if path.parent.resolve(strict=not original) != path.parent or path.is_symlink():
        raise KeepOriginal()
    return path


@dataclass(frozen=True)
class Video:
    file_id: str
    name: str
    size: int
    digest: str
    parents: tuple[str, ...]
    source: Path
    landed: Path
    parent_id: str
    created: str

    def check_task_window(self, task: Mapping[str, Any]) -> None:
        # Even direct task outputs can refer back to a previous cloud file.
        # A later addition to a task folder must not inherit its ownership.
        try:
            start = datetime.fromisoformat(str(task.get("created_time") or ""))
            end = datetime.fromisoformat(str(task.get("updated_time") or ""))
            created = datetime.fromisoformat(self.created)
            if not (start.tzinfo and end.tzinfo and created.tzinfo and start <= created <= end):
                raise KeepOriginal()
        except (TypeError, ValueError) as exc:
            raise KeepOriginal() from exc

    def check_metadata(self, data: Mapping[str, Any]) -> None:
        if (
            data.get("id") != self.file_id
            or data.get("kind") != "drive#file"
            or data.get("name") != self.name
            or data.get("trashed") not in (None, False)
            or str(data.get("file_type") or "").lower().startswith("folder")
            or data.get("phase") not in {None, "", "PHASE_TYPE_COMPLETE"}
            or exact_size(data.get("size")) != self.size
            or self.digest != normalized_hash(data.get("hash"))
            or (self.parents and data.get("parent_id") != self.parents[-1])
            or self.parent_id != str(data.get("parent_id") or "")
            or self.created != str(data.get("created_time") or "")
            or data.get("starred") or data.get("shared")
        ):
            raise KeepOriginal()


def saved_videos(
    files: Sequence[Mapping[str, Any]], receipts: Mapping[str, list[int]], landed: Sequence[str],
) -> list[dict[str, Any]]:
    """Capture the one-to-one intake result. Never persist CDN addresses or credentials."""
    if len(files) != len(receipts) or len(files) != len(landed):
        return []
    return [
        {"id": row.get("id"), "name": row.get("name"), "size": row.get("size"),
         "hash": normalized_hash(row.get("hash")), "parents": row.get("parents", []),
         "source": source, "landed": final,
         "parent_id": row.get("parent_id", ""), "created_time": row.get("created_time", "")}
        for row, source, final in zip(files, receipts, landed, strict=True)
        if video_extension(Path(source)) in VIDEO_EXTENSIONS
    ]


def videos_for_item(item: Mapping[str, Any], root: Path) -> list[Video]:
    file_id = drive_id(item.get("file_id"))
    rows = item.get("verified_sources")
    if not isinstance(rows, list) or not rows or len(rows) > 64:
        raise KeepOriginal()
    videos: list[Video] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("parents"), list):
            raise KeepOriginal()
        parents = tuple(drive_id(part) for part in row["parents"])
        ident = drive_id(row.get("id"))
        if ((parents and (parents[0] != file_id or len(parents) > 4 or ident in parents))
                or (not parents and (ident != file_id or len(rows) != 1))):
            raise KeepOriginal()
        name = str(row.get("name") or "")
        validate_filename(name)
        size = exact_size(row.get("size"))
        gcid = normalized_hash(row.get("hash"))
        if not gcid or size <= 0:
            raise KeepOriginal("integrity")
        source = _library_path(row.get("source"), root, original=True)
        landed = _library_path(row.get("landed"), root)
        if source.name != name or landed.name != name or video_extension(source) not in VIDEO_EXTENSIONS:
            raise KeepOriginal()
        if any(v.file_id == ident or v.landed == landed or v.source == source for v in videos):
            raise KeepOriginal()
        videos.append(Video(ident, name, size, gcid, parents, source, landed,
                            str(row.get("parent_id") or ""), str(row.get("created_time") or "")))
    return videos


@dataclass(frozen=True)
class VerifiedLocal:
    fd: int
    pinned: Path
    identity: list[int]
    logical: Path
    changed_ns: int

    def recheck(self) -> None:
        try:
            if self.logical.resolve(strict=True) != self.logical:
                raise KeepOriginal()
            for info in (os.fstat(self.fd), self.pinned.lstat(), self.logical.lstat()):
                if fetch_identity(info) != self.identity or info.st_ctime_ns != self.changed_ns:
                    raise KeepOriginal()
        except (ValueError, OSError, RuntimeError) as exc:
            raise KeepOriginal() from exc


@contextmanager
def verified_local(
    video: Video, directory: NetdiskDirectoryAccess | None, checkpoint: Callable[[], None],
) -> Iterator[VerifiedLocal]:
    """Keep the checked file pinned until the caller has issued its one request."""
    checkpoint()
    source = "pikpak:" + video.file_id
    key = NetdiskFile.receipt_key(video.source, verified_source(source, video.digest), video.size)
    receipt = video.source.parent.parent / STATE_DIR / f"{key}.json"
    with netdisk_path(receipt, directory) as record:
        expected = NetdiskFile.read_receipt(record).get("identity")
    if not isinstance(expected, list) or len(expected) != 4 or any(type(n) is not int for n in expected):
        raise KeepOriginal()
    with netdisk_path(video.landed, directory) as pinned:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(pinned, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            identity = fetch_identity(info)
            # A NAS reboot may renumber the mounted device. Inode, size, mtime,
            # exact receipt key and a full GCID match remain mandatory.
            if identity[1:] != expected[1:] or identity[2] != video.size:
                raise KeepOriginal()
            checked = VerifiedLocal(stream.fileno(), pinned, identity, video.landed, info.st_ctime_ns)
            checked.recheck()
            if content_gcid(stream, video.size, checkpoint) != video.digest:
                raise KeepOriginal("integrity")
            stream.seek(0)
            checkpoint()
            decode_frame(stream.fileno())
            checked.recheck()
            checkpoint()
            yield checked
