"""Durable file locations for collections moved within a media root."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

from ..capabilities.netdisk import NetdiskDirectoryAccess
from ..persistence.exclusive import rename_exclusive
from ..persistence.files import atomic_write_json, fsync_directory
from .netdisk_storage import netdisk_directory, netdisk_path

STATE_DIR = ".aniplayer-fetch-state"
_PRIVATE_OPEN = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def fetch_identity(info: os.stat_result) -> list[int]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("网盘取回路径不是独占的普通文件")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def directory_identity(
    path: Path | str, *, dir_fd: int | None = None, directory: NetdiskDirectoryAccess | None = None,
) -> tuple[int, int]:
    if directory is None:
        info = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    else:
        with netdisk_directory(Path(path), directory) as pinned:
            info = pinned.stat(follow_symlinks=pinned != Path(path))
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("合集目录已改变")
    return info.st_dev, info.st_ino


def require_directory(path: Path, identity: tuple[int, int]) -> None:
    if directory_identity(path) != identity:
        raise ValueError("合集目录已改变")


@contextlib.contextmanager
def open_checked_directory(path: Path, expected: tuple[int, int]) -> Iterator[int]:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if os.stat not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks:
        raise OSError("当前平台不支持通过目录句柄安全拆分合集")
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected:
            raise ValueError("合集目录已改变")
        yield fd
    finally:
        os.close(fd)


def _record_path(source: Path) -> Path:
    root = source.parent.parent
    key = hashlib.sha256(os.fsencode(source)).hexdigest()
    return root / STATE_DIR / f"move-{key}.json"


def _write_record(record: Path, value: dict[str, object], directory: NetdiskDirectoryAccess | None) -> None:
    if record.parent.is_symlink():
        raise ValueError("网盘取回记录目录不能是符号链接")
    with netdisk_path(record, directory, create_parent=True, mode=0o700) as pinned:
        atomic_write_json(pinned, value, mode=0o600)


def _read_record(record: Path, directory: NetdiskDirectoryAccess | None) -> dict[str, object] | None:
    if record.parent.is_symlink():
        raise ValueError("网盘取回记录目录不能是符号链接")
    try:
        with netdisk_path(record, directory) as pinned:
            fd = os.open(pinned, os.O_RDONLY | _PRIVATE_OPEN)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        fetch_identity(os.fstat(stream.fileno()))
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("网盘迁移记录格式无效")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("网盘迁移记录格式无效")
    return value


def _target_record(source: Path, target: Path) -> Path:
    key = hashlib.sha256(os.fsencode(source) + b"\0" + os.fsencode(target.name)).hexdigest()
    return target.parent / STATE_DIR / f"split-{key}.json"


def _pending_target_name(record: dict[str, object] | None, source_identity: tuple[int, int]) -> str | None:
    if record is None or record.get("source") != list(source_identity) or "stage" not in record:
        return None
    name = record["stage"]
    if not isinstance(name, str) or re.fullmatch(r"dir-[0-9a-f]{24}", name) is None:
        raise ValueError("合集暂存目录记录格式无效")
    return name


def publish_fetch_target(
    source: Path, target: Path, source_identity: tuple[int, int], root_identity: tuple[int, int],
    checkpoint: Callable[[], None] | None, *, directory: NetdiskDirectoryAccess | None = None,
) -> tuple[int, int]:
    """Make the final directory visible only after its identity is recorded."""
    root = target.parent
    state = root / STATE_DIR
    record_path = _target_record(source, target)
    with open_checked_directory(root, root_identity) as root_fd:
        with contextlib.suppress(FileExistsError):
            os.mkdir(STATE_DIR, mode=0o700, dir_fd=root_fd)
        state_identity = directory_identity(STATE_DIR, dir_fd=root_fd)
        if directory is not None and directory_identity(state, directory=directory) != state_identity:
            raise ValueError("合集状态目录已改变")
        with open_checked_directory(state, state_identity) as state_fd:
            record = _read_record(record_path, directory)
            stage_name = _pending_target_name(record, source_identity)
            identity = None
            if stage_name is not None and record is not None:
                try:
                    identity = directory_identity(stage_name, dir_fd=state_fd)
                except FileNotFoundError:
                    stage_name = None
                else:
                    if record.get("target") != list(identity):
                        raise ValueError("合集暂存目录在重试前已改变")
            if stage_name is None:
                stage_name = f"dir-{secrets.token_hex(12)}"
                os.mkdir(stage_name, dir_fd=state_fd)
                identity = directory_identity(stage_name, dir_fd=state_fd)
                require_directory(state, state_identity)
                _write_record(record_path, {
                    "source": list(source_identity), "target": list(identity), "stage": stage_name,
                }, directory)
            assert identity is not None
            if checkpoint is not None:
                checkpoint()
            require_directory(root, root_identity)
            require_directory(source, source_identity)
            stage = state / stage_name
            with open_checked_directory(stage, identity) as stage_fd:
                if os.listdir(stage_fd):
                    raise ValueError("合集暂存目录包含其他文件")
                if directory_identity(stage_name, dir_fd=state_fd) != identity:
                    raise ValueError("合集暂存目录在发布前已改变")
                rename_exclusive(stage, target, directory_fds=(state_fd, root_fd))
            require_directory(target, identity)
            fsync_directory(root)
            fsync_directory(state)
            return identity


def matches_fetch_target(
    source: Path, target: Path, source_identity: tuple[int, int], target_identity: tuple[int, int],
    *, directory: NetdiskDirectoryAccess | None = None,
) -> bool:
    record = _read_record(_target_record(source, target), directory)
    if record is None:
        return False
    if record.get("source") != list(source_identity) or record.get("target") != list(target_identity):
        raise ValueError("合集目标目录在重试前已改变")
    return True


def record_fetch_move(
    source: Path, destination: Path, identity: list[int], *, directory: NetdiskDirectoryAccess | None = None,
) -> None:
    _write_record(_record_path(source), {"directory": destination.parent.name, "identity": identity}, directory)


def find_fetch_move(
    source: Path, expected: list[int] | None = None, *, directory: NetdiskDirectoryAccess | None = None,
) -> Path | None:
    source = source.parent.resolve() / source.name
    value = _read_record(_record_path(source), directory)
    if value is None:
        return None
    name = value.get("directory")
    if not isinstance(name, str):
        raise ValueError("网盘迁移记录格式无效")
    if name in {"", ".", "..", STATE_DIR} or any(character in name for character in "/\\\x00"):
        raise ValueError("网盘迁移记录的目录无效")
    identity = value.get("identity")
    if expected is not None and identity != expected:
        return None
    destination = source.parent.parent / name / source.name
    if destination.parent.is_symlink():
        raise ValueError("网盘迁移目标目录已改变")
    try:
        with netdisk_path(destination, directory) as pinned:
            actual = fetch_identity(pinned.lstat())
    except FileNotFoundError:
        return None
    if identity != actual:
        raise ValueError("网盘迁移目标文件已改变，已保留现有文件")
    return destination
