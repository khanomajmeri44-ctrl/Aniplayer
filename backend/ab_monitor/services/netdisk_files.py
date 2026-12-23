"""Source-owned staging and no-replace publication for netdisk retrievals."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO

from ..capabilities.netdisk import NetdiskDirectoryAccess
from ..matroska_text import media_container_is_truncated
from ..persistence.exclusive import rename_exclusive
from ..persistence.files import atomic_write_json, fsync_directory
from .fetch_relocations import STATE_DIR, fetch_identity, find_fetch_move
from .netdisk_storage import netdisk_directory, netdisk_path

_PRIVATE_OPEN = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def check_flattened_names(names: list[str]) -> None:
    seen: set[str] = set()
    for name in names:
        validate_filename(name)
        key = name.casefold()
        if key in seen:
            raise ValueError("网盘目录存在重名文件，无法安全取回到同一目录")
        seen.add(key)


def validate_filename(name: str) -> None:
    if not name or name in {".", ".."} or any(char in name for char in "/\\\x00"):
        raise ValueError("网盘文件名无效")


def ensure_output_directory(directory: Path, access: NetdiskDirectoryAccess | None = None) -> None:
    with netdisk_directory(directory, access, create=True):
        pass


def strong_etag(raw: Any) -> str:
    value = str(raw or "").strip()
    return value if len(value) <= 256 and re.fullmatch(r'"[^"\r\n]*"', value) else ""


def _length(headers: Mapping[str, Any]) -> int:
    raw = headers.get("Content-Length")
    if raw is None:
        return 0
    value = str(raw).strip()
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise ValueError("网盘响应包含无效文件长度")
    return int(value)


class NetdiskFile:
    def __init__(
        self, target: Path, source: str, expected: int, *, directory: NetdiskDirectoryAccess | None = None,
        verify_content: Callable[[BinaryIO, int], None] | None = None,
    ):
        # Content-verified sources must include the expected digest in their
        # source key. Only these streams may resume without a strong ETag.
        self._verify_content = verify_content
        validate_filename(target.name)
        ensure_output_directory(target.parent, directory)
        self.directory = directory
        self.target = target
        self.expected = max(0, expected)
        key = self.receipt_key(target, source, self.expected)
        self.part = target.with_name(f".aniplayer-fetch-{key}.part")
        self.receipt = target.parent.parent / STATE_DIR / f"{key}.json"
        ensure_output_directory(self.receipt.parent, directory)

    @staticmethod
    def receipt_key(target: Path, source: str, expected: int) -> str:
        encoded = json.dumps([str(target.parent.resolve()), target.name, source, expected], ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest()

    def _receipt(self) -> dict[str, Any]:
        with netdisk_path(self.receipt, self.directory) as receipt:
            return self.read_receipt(receipt)

    @staticmethod
    def read_receipt(receipt: Path) -> dict[str, Any]:
        try:
            fd = os.open(receipt, os.O_RDONLY | _PRIVATE_OPEN)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as stream:
            fetch_identity(os.fstat(stream.fileno()))
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("网盘取回记录格式无效")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}

    def _completed_file(self) -> tuple[Path, list[int]] | None:
        expected = self._receipt().get("identity")
        try:
            with netdisk_path(self.target, self.directory) as target:
                identity = fetch_identity(target.lstat())
        except FileNotFoundError:
            identity = None
        if identity is not None and expected == identity:
            return self.target, identity
        if isinstance(expected, list):
            moved = find_fetch_move(self.target, expected, directory=self.directory)
            if moved is not None:
                return moved, expected
        if identity is not None:
            raise ValueError(f"目标文件 {self.target.name} 已存在，无法确认属于本次取回")
        return None

    def completed_path(self) -> Path | None:
        completed = self._completed_file()
        return completed[0] if completed is not None else None

    def completed_size(self) -> int | None:
        completed = self._completed_file()
        return completed[1][2] if completed is not None else None

    def collect_completion(self, receipts: dict[str, list[int]]) -> str:
        completed = self._completed_file()
        if completed is None:
            raise ValueError("网盘取回文件缺少可验证的完成记录")
        path, identity = completed
        receipts[str(self.target)] = identity
        return str(path)

    @staticmethod
    def _identity(path: Path) -> list[int] | None:
        try:
            return fetch_identity(path.lstat())
        except FileNotFoundError:
            return None

    def _part_identity(self) -> list[int] | None:
        with netdisk_path(self.part, self.directory) as part:
            return self._identity(part)

    def _verified_partial(self, receipt: Mapping[str, Any], part: Path | None = None) -> list[int] | None:
        identity = self._part_identity() if part is None else self._identity(part)
        if identity is not None and identity != receipt.get("partial_identity"):
            raise ValueError("无法确认网盘暂存文件属于本次取回，已保留暂存文件")
        return identity

    def request_range(self) -> tuple[int, str]:
        receipt = self._receipt()
        identity = self._verified_partial(receipt)
        etag = strong_etag(receipt.get("etag"))
        if (identity is None or not identity[2] or (not etag and not self._verify_content)
                or (self.expected and identity[2] >= self.expected)):
            return 0, ""
        return identity[2], etag

    def _prepared_identity(self, part: Path | None = None, receipt_path: Path | None = None) -> list[int] | None:
        receipt = (self._receipt() if receipt_path is None else self.read_receipt(receipt_path)).get("identity")
        if not receipt:
            return None
        identity = self._part_identity() if part is None else self._identity(part)
        if identity is not None and receipt != identity:
            raise ValueError("待发布的网盘暂存文件已经改变")
        return identity

    def prepared_size(self) -> int | None:
        identity = self._prepared_identity()
        return identity[2] if identity is not None else None

    def recover_publication(self) -> int | None:
        with self._write_paths() as (part, receipt):
            identity = self._prepared_identity(part, receipt)
            if identity is None:
                return None
            self._publish(part, identity)
        self._confirm_publication(part)
        return identity[2]

    def response_size(self, status: int, headers: Mapping[str, Any], offset: int, validator: str) -> tuple[int, int]:
        length = _length(headers)
        if status == 206:
            match = re.fullmatch(r"bytes (\d{1,19})-(\d{1,19})/(\d{1,19})", str(headers.get("Content-Range") or ""))
            if (not match or not offset or (not validator and not self._verify_content)
                    or (validator and strong_etag(headers.get("ETag")) != validator)):
                raise ValueError("网盘续传响应与暂存文件不一致")
            start, end, total = map(int, match.groups())
            if start != offset or end != total - 1 or total <= offset or (length and length != total - offset):
                raise ValueError("网盘续传范围与请求不一致")
        elif status == 200:
            offset, total = 0, length
        else:
            raise ValueError("网盘响应状态不支持文件取回")
        if self.expected and total and self.expected != total:
            raise ValueError("网盘响应长度与文件清单不一致")
        return offset, self.expected or total

    def _checkpoint(self, stream: BinaryIO, etag: str, part: Path, receipt: Path) -> list[int]:
        stream.flush()
        os.fsync(stream.fileno())
        info = os.fstat(stream.fileno())
        identity = self._identity(part)
        if not info.st_nlink or identity is None or identity != fetch_identity(info):
            raise ValueError("网盘暂存文件在取回时已经改变")
        atomic_write_json(receipt, {"etag": etag, "partial_identity": identity}, mode=0o600)
        return identity

    @contextmanager
    def _write_paths(self) -> Iterator[tuple[Path, Path]]:
        with (
            netdisk_path(self.part, self.directory) as part,
            netdisk_path(self.receipt, self.directory) as receipt,
        ):
            pinned = part != self.part
            if pinned != (receipt != self.receipt) or (
                pinned and part.parent.stat().st_dev != receipt.parent.stat().st_dev
            ):
                raise ValueError("网盘暂存文件与续传记录的存储已变化")
            yield part, receipt

    @contextmanager
    def open_part(self, offset: int, headers: Mapping[str, Any]) -> Iterator[BinaryIO]:
        with self._write_paths() as (part, receipt), self._open_part(part, receipt, offset, headers) as stream:
            yield stream

    @contextmanager
    def _open_part(self, part: Path, receipt_path: Path, offset: int, headers: Mapping[str, Any]) -> Iterator[BinaryIO]:
        receipt = self.read_receipt(receipt_path)
        before = self._verified_partial(receipt, part)
        etag = strong_etag(headers.get("ETag"))
        validated = bool(etag and etag == receipt.get("etag")) or bool(self._verify_content and not receipt.get("etag"))
        if offset and (before is None or before[2] != offset or not validated):
            raise ValueError("网盘暂存文件与续传响应不一致")
        flags = os.O_WRONLY | _PRIVATE_OPEN
        if before is None:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(part, flags, 0o600)
        with os.fdopen(fd, "wb") as stream:
            identity = fetch_identity(os.fstat(stream.fileno()))
            if identity != self._identity(part) or (before is not None and identity != before):
                raise ValueError("网盘暂存文件在取回前已经改变")
            if not offset:
                stream.truncate(0)
            stream.seek(offset)
            try:
                yield stream
            except BaseException:
                # Keep a resumable record after an ordinary interruption without masking it.
                with suppress(OSError, ValueError):
                    self._checkpoint(stream, etag, part, receipt_path)
                raise
            else:
                checkpointed = self._checkpoint(stream, etag, part, receipt_path)
                if part != self.part and self._part_identity() != checkpointed:
                    raise ValueError("网盘取回暂存文件已变化，已保留续传记录")

    def discard_part(self) -> None:
        with suppress(ValueError), self._write_paths() as (part, receipt):
            if self._verified_partial(self.read_receipt(receipt), part) is not None:
                part.unlink()
                receipt.unlink(missing_ok=True)

    def _publish(self, part: Path, identity: list[int]) -> None:
        target = part.with_name(self.target.name)
        if self._identity(part) != identity:
            raise ValueError("待发布的网盘暂存文件已经改变")
        rename_exclusive(part, target, allow_link=True)
        if fetch_identity(target.lstat()) != identity:
            raise ValueError("网盘暂存文件发布后身份不一致")
        fsync_directory(target.parent)

    def _confirm_publication(self, part: Path) -> None:
        if part != self.part and self._completed_file() is None:
            raise ValueError("网盘取回文件在发布后已变化")

    def publish(self, total: int) -> int:
        with self._write_paths() as (part, receipt):
            identity = self._verified_partial(self.read_receipt(receipt), part)
            if identity is None:
                raise ValueError("待发布的网盘暂存文件不存在")
            if identity[2] <= 0 or (total > 0 and identity[2] != total):
                raise OSError(f"{self.target.name} 大小校验失败（本地 {identity[2]} / 网盘 {total} 字节）")
            # A source without a Content-Length still needs container validation.
            with part.open("rb", buffering=0) as handle:
                if fetch_identity(os.fstat(handle.fileno())) != identity:
                    raise ValueError("待发布的网盘暂存文件已经改变")
                if self._verify_content:
                    self._verify_content(handle, identity[2])
                    handle.seek(0)
                    if fetch_identity(os.fstat(handle.fileno())) != identity:
                        raise ValueError("网盘暂存文件在校验时已改变")
                if media_container_is_truncated(handle, self.target.suffix):
                    raise OSError(f"{self.target.name} 容器校验失败（源文件不完整）")
            atomic_write_json(receipt, {"identity": identity}, mode=0o600)
            self._publish(part, identity)
        self._confirm_publication(part)
        return identity[2]
