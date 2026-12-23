"""Validate media-root settings against the target storage and remaining roots."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..rules.torrent_deletion import qb_media_path


def _smb_settings(values: dict[str, Any]) -> dict[str, Any]:
    server = str(values.get("smb_server") or "").strip()
    share = str(values.get("smb_share") or "").strip().strip("/")
    vers = str(values.get("smb_vers") or "").strip()
    # These fields are passed to the systemd mount helper as configuration.
    if (not server or not share or any(ch in server for ch in "/ ")
            or any(ord(ch) < 0x20 for ch in server + share)
            or (vers and not re.fullmatch(r"auto|[123](\.[01])?", vers))):
        raise ValueError("SMB 服务器、共享名或协议版本无效")
    return {"smb_server": server, "smb_share": share, "smb_vers": vers, "mount_type": "smb"}


def _local_directory(
    values: dict[str, Any],
    roots: list[dict[str, Any]],
    current: dict[str, Any],
    primary: bool,
    canonical_directory: Callable[[str], Path],
) -> Path:
    source = str(values.get("host_path") or "")
    if not values.get("enabled", True) and current.get("host_path") == source:
        # A disconnected secondary directory can still be paused.
        return Path(source)
    host = canonical_directory(source)
    if not os.access(host, os.R_OK | os.X_OK):
        raise ValueError("媒体目录不可读取")
    if primary and not os.access(host, os.W_OK):
        raise ValueError("主媒体目录不可写入")
    for root in roots:
        if root["id"] == current.get("id"):
            continue
        other = Path(str(root["host_path"])).resolve()
        if host.is_relative_to(other) or other.is_relative_to(host):
            raise ValueError("扫描目录不能与现有目录重叠")
    return host


def validate_media_root_values(
    values: dict[str, Any],
    roots: list[dict[str, Any]],
    *,
    root_id: int | None,
    canonical_directory: Callable[[str], Path],
    smb_mount_key: Callable[[dict[str, Any]], str | None],
    smb_writable: Callable[[dict[str, Any]], bool] | None,
) -> dict[str, Any]:
    current = next((root for root in roots if root["id"] == root_id), {})
    primary = bool(values.get("is_primary") or current.get("is_primary")
                   or (root_id is None and not any(root["is_primary"] for root in roots)))
    enabled = values.get("enabled", True)
    downloader = str(values.get("downloader_path") or "").strip().rstrip("/")
    configured = qb_media_path(downloader)
    if primary and not enabled:
        raise ValueError("主目录必须启用扫描")
    if primary and configured is None:
        raise ValueError("主目录必须配置绝对 qB 容器路径")

    old_path = qb_media_path(current.get("downloader_path"))
    changed = configured != old_path or (configured is None and downloader != (current.get("downloader_path") or ""))
    promotion = primary and not current.get("is_primary")
    claims_path = not current.get("enabled") or changed or promotion
    if claims_path and downloader and configured is None:
        raise ValueError("qB 容器路径无效，请填写绝对路径")
    if claims_path and configured is not None and enabled and any(
        root["id"] != root_id and root["enabled"] and qb_media_path(root.get("downloader_path")) == configured
        for root in roots
    ):
        raise ValueError("qB 容器路径已被另一个启用的媒体目录使用")

    checked = dict(values, downloader_path=downloader, is_primary=primary)
    if str(values.get("mount_type") or "local") == "smb":
        checked.update(_smb_settings(values))
        if current and primary and (promotion or changed):
            if smb_mount_key(checked) is None:
                raise ValueError("无法确认主媒体目录的 SMB 挂载，请检查连接与共享")
            if (not os.access(str(checked["host_path"]), os.R_OK | os.W_OK | os.X_OK)
                    or (smb_writable is not None and not smb_writable(checked))):
                raise ValueError("主媒体目录不可写入")
    else:
        checked["host_path"] = str(_local_directory(values, roots, current, primary, canonical_directory))

    sources = list(dict.fromkeys(values.get("source_priority") or ["bangumi", "tmdb"]))
    if not sources or any(source not in {"bangumi", "tmdb"} for source in sources):
        raise ValueError("刮削来源优先级无效")
    ignores = [str(pattern).strip() for pattern in values.get("ignore_patterns") or [] if str(pattern).strip()]
    if any("\x00" in pattern or len(pattern) > 240 for pattern in ignores):
        raise ValueError("忽略规则无效")
    checked.update(source_priority=sources, ignore_patterns=ignores)
    return checked
