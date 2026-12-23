"""Read original BitTorrent identifiers and validate local file layouts."""

from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_INVALID = "torrent 元数据格式无效"


def _dictionary_entries(data: bytes, index: int, depth: int) -> Iterator[tuple[bytes, Any, int, int]]:
    seen: set[bytes] = set()
    while data[index:index + 1] != b"e":
        key, start = _bdecode(data, index, depth + 1)
        if not isinstance(key, bytes) or key in seen:
            raise ValueError(_INVALID)
        seen.add(key)
        value, end = _bdecode(data, start, depth + 1)
        yield key, value, start, end
        index = end


def _bdecode(data: bytes, index: int, depth: int) -> tuple[Any, int]:
    if depth > 64:
        raise ValueError(_INVALID)
    marker = data[index:index + 1]
    if marker == b"i":
        end = data.find(b"e", index + 1, index + 22)
        raw = data[index + 1:end]
        if end < 0 or re.fullmatch(rb"(?:0|-?[1-9][0-9]*)", raw) is None:
            raise ValueError(_INVALID)
        return int(raw), end + 1
    if marker == b"l":
        values = []
        index += 1
        while data[index:index + 1] != b"e":
            value, index = _bdecode(data, index, depth + 1)
            values.append(value)
        return values, index + 1
    if marker == b"d":
        dictionary = {}
        end = index + 1
        for key, value, _, next_index in _dictionary_entries(data, end, depth):
            dictionary[key] = value
            end = next_index
        return dictionary, end + 1
    if marker.isdigit():
        colon = data.find(b":", index, index + 13)
        raw = data[index:colon]
        if colon < 0 or re.fullmatch(rb"(?:0|[1-9][0-9]*)", raw) is None:
            raise ValueError(_INVALID)
        end = colon + 1 + int(raw)
        if end > len(data):
            raise ValueError(_INVALID)
        return data[colon + 1:end], end
    raise ValueError(_INVALID)


def bdecode(data: bytes, index: int = 0) -> tuple[Any, int]:
    if index < 0:
        raise ValueError(_INVALID)
    return _bdecode(data, index, 0)


def decode_torrent_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, (bytes, bytearray)):
        return str(value or "")
    raw = bytes(value)
    for encoding in ("utf-8", "gb18030", "shift_jis"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace")


def _component(raw: Any) -> str:
    name = decode_torrent_text(raw) if isinstance(raw, bytes) else ""
    if (not name.strip() or name in {".", ".."} or "/" in name or "\\" in name
            or re.match(r"^[A-Za-z]:", name) or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ValueError("torrent 包含无效文件路径")
    return name


def _file_size(info: dict[bytes, Any]) -> int:
    size = info.get(b"length")
    if not isinstance(size, int) or size < 0:
        raise ValueError("torrent 包含无效文件大小")
    attributes = info.get(b"attr")
    if b"symlink path" in info or (isinstance(attributes, bytes) and b"l" in attributes):
        raise ValueError("torrent 包含不支持的链接路径")
    return size


def _file_parts(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("torrent 包含无效文件路径")
    return tuple(_component(part) for part in raw)


def _legacy_files(info: dict[bytes, Any], name: str) -> dict[tuple[str, ...], int]:
    if b"files" not in info:
        return {(name,): _file_size(info)}
    files = info[b"files"]
    if not isinstance(files, list) or not files or b"length" in info:
        raise ValueError("torrent 包含无效文件列表")
    entries: dict[tuple[str, ...], int] = {}
    alternate_entries: dict[tuple[str, ...], int] = {}
    for item in files:
        if not isinstance(item, dict):
            raise ValueError("torrent 包含无效文件列表")
        plain = _file_parts(item[b"path"]) if b"path" in item else None
        parts = _file_parts(item[b"path.utf-8"]) if b"path.utf-8" in item else plain
        if parts is None:
            raise ValueError("torrent 包含无效文件路径")
        path = (name, *parts)
        size = _file_size(item)
        attributes = item.get(b"attr")
        if isinstance(attributes, bytes) and b"p" in attributes:
            continue
        alternate_path = (name, *(plain if plain is not None else parts))
        if path in entries or alternate_path in alternate_entries:
            raise ValueError("torrent 包含重复文件路径")
        entries[path] = size
        alternate_entries[alternate_path] = size
    _validate_layout(entries)
    _validate_layout(alternate_entries)
    return entries


def _validate_layout(entries: dict[tuple[str, ...], int]) -> None:
    if not entries or any(path[:i] in entries for path in entries for i in range(1, len(path))):
        raise ValueError("torrent 文件和目录路径冲突")


def _v2_files(tree: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], int]]:
    if not isinstance(tree, dict) or not tree:
        raise ValueError("torrent 包含无效文件树")
    if b"" in tree:
        if not path or len(tree) != 1 or not isinstance(tree[b""], dict):
            raise ValueError("torrent 包含无效文件树")
        yield path, _file_size(tree[b""])
        return
    for component, children in sorted(tree.items()):
        yield from _v2_files(children, (*path, _component(component)))


@dataclass(frozen=True)
class TorrentMetadata:
    v1_hash: str | None
    v2_hash: str | None
    entries: list[dict[str, Any]]

    @property
    def qb_id(self) -> str:
        # Libtorrent uses the first 20 bytes of the v2 digest when available.
        if self.v2_hash is not None:
            return self.v2_hash[:40]
        assert self.v1_hash is not None
        return self.v1_hash


def inspect_torrent_metadata(data: bytes) -> TorrentMetadata:
    if not data.startswith(b"d"):
        raise ValueError(_INVALID)
    end = 1
    info = None
    encoded_info = None
    for key, value, start, end in _dictionary_entries(data, 1, 0):
        if key == b"info" and isinstance(value, dict):
            info = value
            encoded_info = memoryview(data)[start:end]
    if end + 1 != len(data):
        raise ValueError(_INVALID)
    if info is None or encoded_info is None:
        raise ValueError("torrent 缺少 info 字段")

    plain = _component(info[b"name"]) if b"name" in info else None
    name = _component(info[b"name.utf-8"]) if b"name.utf-8" in info else plain
    if name is None:
        raise ValueError("torrent 缺少文件名")
    version = info.get(b"meta version")
    if version is not None and version != 2:
        raise ValueError("torrent 包含不支持的元数据版本")

    has_v1 = version is None or b"pieces" in info
    v1_hash = None
    v2_hash = None
    entries = {}
    if has_v1:
        if version == 2 and not isinstance(info[b"pieces"], bytes):
            raise ValueError("torrent 包含无效的 v1 分片字段")
        entries = _legacy_files(info, name)
        v1_hash = hashlib.sha1(encoded_info, usedforsecurity=False).hexdigest()
    if version == 2:
        v2_entries = list(_v2_files(info.get(b"file tree")))
        if has_v1:
            # In hybrid torrents a single file is rooted at the file tree, while
            # v1 uses the name field for the single file or the enclosing folder.
            prefix = (name,) if b"files" in info else ()
            if list(entries.items()) != [(prefix + path, size) for path, size in v2_entries]:
                raise ValueError("混合种子的 v1 与 v2 文件路径或大小不一致")
        else:
            if b"files" in info or b"length" in info:
                raise ValueError("torrent 的纯 v2 文件树包含混合布局")
            entries = dict(v2_entries)
            if len(entries) != len(v2_entries):
                raise ValueError("torrent 包含重复文件路径")
            _validate_layout(entries)
        v2_hash = hashlib.sha256(encoded_info).hexdigest()
    return TorrentMetadata(
        v1_hash, v2_hash, [{"path": str(Path(*path)), "size": size} for path, size in entries.items()]
    )


def verify_torrent_source(data: bytes, *expected_hashes: str | None) -> TorrentMetadata:
    metadata = inspect_torrent_metadata(data)
    identities = {metadata.qb_id, metadata.v1_hash, metadata.v2_hash}
    if any(expected and expected.strip().lower() not in identities for expected in expected_hashes):
        raise ValueError("下载到的种子标识与登记来源不一致")
    return metadata


@dataclass(frozen=True)
class MagnetSource:
    url: str
    qb_id: str
    identifiers: frozenset[str]


def inspect_magnet_source(url: str, *expected_hashes: str | None) -> MagnetSource:
    if url[:8].lower() != "magnet:?" or "#" in url or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError("下载来源不是有效的磁力链接")
    parameters = url[8:].split("&")
    if len(parameters) > 128:
        raise ValueError("磁力链接包含过多参数")

    v1: set[str] = set()
    v2: set[str] = set()
    fields: list[str] = []
    for parameter in filter(None, parameters):
        name, equals, raw = parameter.partition("=")
        if not name or not equals:
            raise ValueError("磁力链接包含无效参数")
        # libtorrent recognizes exact topics regardless of case or numeric suffix.
        # Submit them in one canonical form so both parsers see the same topics.
        topic = urllib.parse.unquote(name, errors="strict")
        if not re.fullmatch(r"xt(?:\.[0-9]*)?", topic, re.IGNORECASE | re.ASCII):
            fields.append(parameter)
            continue
        if re.search(r"%(?![a-fA-F0-9]{2})", raw):
            raise ValueError("磁力链接包含无效的种子标识")
        value = urllib.parse.unquote(raw, errors="strict").lower()
        if value.startswith("urn:btih:"):
            digest = value.removeprefix("urn:btih:")
            if re.fullmatch(r"[a-z2-7]{32}", digest):
                digest = base64.b32decode(digest.upper()).hex()
            if not re.fullmatch(r"[a-f0-9]{40}", digest) or digest == "0" * 40:
                raise ValueError("磁力链接包含无效的 BitTorrent v1 标识")
            v1.add(digest)
            fields.append(f"xt=urn:btih:{digest}")
        elif value.startswith("urn:btmh:"):
            sha256_multihash = value.removeprefix("urn:btmh:")
            if not re.fullmatch(r"1220[a-f0-9]{64}", sha256_multihash) or sha256_multihash[4:] == "0" * 64:
                raise ValueError("磁力链接包含无效的 BitTorrent v2 标识")
            v2.add(sha256_multihash[4:])
            fields.append(f"xt=urn:btmh:{sha256_multihash}")
    if len(v1) > 1 or len(v2) > 1 or not (v1 or v2):
        raise ValueError("磁力链接缺少唯一的种子标识")
    qb_id = next(iter(v2))[:40] if v2 else next(iter(v1))
    identifiers = frozenset(v1 | v2 | {qb_id})
    if any(expected and expected.strip().lower() not in identifiers for expected in expected_hashes):
        raise ValueError("磁力链接的种子标识与登记来源不一致")
    return MagnetSource("magnet:?" + "&".join(fields), qb_id, identifiers)


def verify_magnet_source(url: str, *expected_hashes: str | None) -> str:
    return inspect_magnet_source(url, *expected_hashes).qb_id


def index_qb_tasks(tasks: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Index live qB task IDs and their verified magnet aliases, marking conflicts."""
    index: dict[str, dict[str, Any] | None] = {}
    for task in tasks:
        qb_id = str(task.get("hash") or "").strip().lower()
        if not qb_id:
            continue
        aliases = frozenset({qb_id})
        magnet = task.get("magnet_uri")
        if isinstance(magnet, str) and magnet:
            with suppress(ValueError):
                aliases = inspect_magnet_source(magnet, qb_id).identifiers
        for alias in aliases:
            if alias not in index:
                index[alias] = task
                continue
            previous = index[alias]
            if previous is not None and any(
                previous.get(key) != task.get(key) for key in ("hash", "save_path", "added_on")
            ):
                index[alias] = None
    return index


def lookup_qb_task(index: dict[str, dict[str, Any] | None], info_hash: str) -> dict[str, Any] | None:
    if info_hash in index and index[info_hash] is None:
        raise ValueError("种子标识对应多个 qB 任务，请先核对任务归属")
    return index.get(info_hash)


def read_torrent_metadata(data: bytes) -> tuple[str, list[dict[str, Any]]]:
    metadata = inspect_torrent_metadata(data)
    if metadata.v1_hash is None:
        raise ValueError("上传做种需要兼容 BitTorrent v1 的种子")
    return metadata.v1_hash, metadata.entries
