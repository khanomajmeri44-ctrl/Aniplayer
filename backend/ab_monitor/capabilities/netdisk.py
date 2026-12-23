"""Ports for netdisk retrieval: configuration, paths and dedicated credentials."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.request import Request

from ..jobs.ports import JobCapabilities
from .configuration import ConfigurationWrite

NetdiskDirectoryAccess = Callable[[Path, bool, int], AbstractContextManager[Path]]


class LockLocation(Protocol):
    @property
    def path(self) -> Path: ...


class NetdiskCacheState(LockLocation, Protocol):
    """State store the netdisk services use: lock file location + cancel channel."""

    def get_cache_entry(self, namespace: str, key: str) -> dict[str, object] | None: ...
    def set_cache(self, namespace: str, key: str, value: object, *, ts: float | None = None) -> None: ...
    def delete_cache_entry(self, namespace: str, key: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class QuarkCapabilities:
    configuration: ConfigurationWrite
    openlist_password: Callable[[], str]
    safe_segment: Callable[[str], str]
    download_root: Callable[[], str]
    # 网盘取回的落盘根: 必须是 AniPlayer 进程自身可达且位于媒体库扫描范围
    # 内的路径(媒体根 host_path)。download_root 是下载器(qB 容器)视角,
    # AniPlayer 容器未必挂载——2026-10-12 生产实证 108 个文件写进容器可写层
    # 随重建丢失。None/缺失时 run_netdisk_fetch_job 回退 download_root。
    fetch_output_root: Callable[[], str] | None = None
    fetch_directory: NetdiskDirectoryAccess | None = None


def primary_media_root_host_path(roots: list[dict[str, Any]] | None) -> str:
    """启用媒体根(primary 优先)的 host_path; 无可用根返回空串。"""
    usable = [
        root for root in (roots or [])
        if isinstance(root, dict) and root.get("enabled") and str(root.get("host_path") or "").strip()
    ]
    usable.sort(key=lambda root: (not root.get("is_primary"), int(root.get("id") or 0)))
    return str(usable[0]["host_path"]).rstrip("/") if usable else ""


class QuarkRuntime(Protocol):
    @property
    def quark(self) -> QuarkCapabilities: ...
    @property
    def repository(self) -> NetdiskCacheState: ...
    @property
    def jobs(self) -> JobCapabilities | None: ...


class NetdiskState(Protocol):
    def get_cache_entry(self, namespace: str, key: str) -> dict[str, object] | None: ...
    def set_cache(self, namespace: str, key: str, value: object, *, ts: float | None = None) -> None: ...


class NetdiskResponse(Protocol):
    def read(self, size: int = -1) -> bytes: ...
    def __enter__(self) -> NetdiskResponse: ...
    def __exit__(self, *args: object) -> object: ...


@dataclass(frozen=True, slots=True)
class PikPakCapabilities:
    configuration: ConfigurationWrite
    proxy_ready: Callable[[], bool]
    open_response: Callable[[Request, float], NetdiskResponse]
    today: Callable[[], str]
    safe_segment: Callable[[str], str]
    download_root: Callable[[], str]
    torrents: Callable[[], list[dict[str, Any]]]
    magnet: Callable[[str, str | None, str | None], str | None]
    # 取回落点: 与 QuarkCapabilities.fetch_output_root 同理(媒体根 host_path)。
    fetch_output_root: Callable[[], str] | None = None
    fetch_directory: NetdiskDirectoryAccess | None = None


class PikPakRuntime(Protocol):
    @property
    def pikpak(self) -> PikPakCapabilities: ...
    @property
    def repository(self) -> NetdiskState: ...
    @property
    def jobs(self) -> JobCapabilities | None: ...
