"""Verified download and integrity pinning for the mihomo proxy core.

Binaries come exclusively from the official MetaCubeX GitHub release over
HTTPS and must match the sha256 digest published in the GitHub release
metadata before they are installed. The accepted hash is persisted and
re-verified on every core start, so a swapped binary never runs. Manual
placement by the administrator is supported and recorded the same way.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from .settings import BINARY_SHA_KEY, BINARY_VERSION_KEY

DEFAULT_CORE_VERSION = "v1.19.32"
GITHUB_API_BASE = "https://api.github.com/repos/MetaCubeX/mihomo/releases/tags/"
GITHUB_DOWNLOAD_PREFIX = "https://github.com/"
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 128 * 1024 * 1024
_CHUNK = 1024 * 1024


class ProxyCoreInstallError(RuntimeError):
    pass


class FetchOpener(Protocol):
    def open(self, request: Any, data: bytes | None = None, timeout: float = 60) -> Any: ...


def binary_path(target_dir: Path) -> Path:
    return target_dir / "mihomo"


def _platform_asset(version: str) -> str:
    import platform

    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if system not in {"linux", "darwin"} or arch not in {"amd64", "arm64"}:
        raise ProxyCoreInstallError("当前系统没有对应的 mihomo 官方构建")
    return f"mihomo-{system}-{arch}-{version}.gz"


def _close(transport: Any) -> None:
    close = getattr(transport, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            close()


def _release_asset(opener: FetchOpener, version: str) -> dict[str, Any]:
    url = f"{GITHUB_API_BASE}{urllib.parse.quote(version)}"
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    response = None
    try:
        response = opener.open(request, timeout=30)
        raw = response.read(8 * 1024 * 1024)
    except Exception as exc:
        raise ProxyCoreInstallError("无法获取 mihomo 官方发布信息") from exc
    finally:
        _close(response)
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ProxyCoreInstallError("mihomo 官方发布信息无法解析") from exc
    assets = payload.get("assets") if isinstance(payload, dict) else None
    wanted = _platform_asset(version)
    for asset in assets if isinstance(assets, list) else []:
        if isinstance(asset, dict) and asset.get("name") == wanted:
            return asset
    raise ProxyCoreInstallError("官方发布中缺少当前平台的构建")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _probe_env() -> dict[str, str]:
    # The binary only needs runtime lookup paths; never inherit app secrets.
    keys = {"PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "WINDIR"}
    return {key: value for key, value in os.environ.items() if key in keys}


def probe_version(binary: Path) -> str:
    try:
        finished = subprocess.run(
            [str(binary), "-v"], capture_output=True, text=True, timeout=15, check=False,
            env=_probe_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProxyCoreInstallError("核心二进制无法执行") from exc
    match = re.search(r"v\d+(?:\.\d+)+", (finished.stdout or "") + (finished.stderr or ""))
    if not match:
        raise ProxyCoreInstallError("核心二进制未报告版本, 可能已损坏")
    return match.group(0)


def _download_bytes(opener: FetchOpener, url: str) -> bytes:
    if not url.startswith(GITHUB_DOWNLOAD_PREFIX) or not url.startswith("https://"):
        raise ProxyCoreInstallError("核心下载地址必须是官方 GitHub 发布")
    request = urllib.request.Request(url)
    response = None
    try:
        response = opener.open(request, timeout=300)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ProxyCoreInstallError("核心下载内容超过安全大小限制")
            chunks.append(chunk)
    except ProxyCoreInstallError:
        raise
    except Exception as exc:
        raise ProxyCoreInstallError("核心下载失败") from exc
    finally:
        _close(response)
    return b"".join(chunks)


def _atomic_install(payload: bytes, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".mihomo-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o700)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            Path(temporary).unlink()


def install_core(configuration: Any, repository: Any, *, target_dir: Path, version: str,
                 opener: FetchOpener) -> dict[str, Any]:
    if not re.fullmatch(r"v\d+(?:\.\d+)+", version or ""):
        raise ProxyCoreInstallError("核心版本号格式无效")
    asset = _release_asset(opener, version)
    digest_text = str(asset.get("digest") or "")
    match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", digest_text)
    if not match:
        raise ProxyCoreInstallError("官方发布缺少 sha256 校验值, 已拒绝安装")
    expected = match.group(1).lower()
    size = asset.get("size")
    if isinstance(size, (int, float)) and not 0 < size <= MAX_DOWNLOAD_BYTES:
        raise ProxyCoreInstallError("官方构建大小异常, 已拒绝安装")
    download_url = str(asset.get("browser_download_url") or "")
    if not download_url.startswith("https://"):
        raise ProxyCoreInstallError("官方构建下载地址无效")
    blob = _download_bytes(opener, download_url)
    if hashlib.sha256(blob).hexdigest() != expected:
        raise ProxyCoreInstallError("核心下载内容与官方校验值不一致, 已丢弃")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            decompressed = stream.read(MAX_DECOMPRESSED_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise ProxyCoreInstallError("核心压缩包无效") from exc
    if len(decompressed) > MAX_DECOMPRESSED_BYTES:
        raise ProxyCoreInstallError("核心解压后超过安全大小限制")
    target = binary_path(target_dir)
    _atomic_install(decompressed, target)
    try:
        reported = probe_version(target)
    except ProxyCoreInstallError:
        target.unlink(missing_ok=True)
        raise
    # GitHub digest 验的是 .gz 传输内容; 启动完整性门禁指纹记录解压后的二进制。
    installed_sha = sha256_file(target)
    configuration.patch_services({BINARY_VERSION_KEY: reported, BINARY_SHA_KEY: installed_sha})
    if repository is not None:
        with contextlib.suppress(Exception):
            repository.record_audit(
                f"proxy-core:{time.time_ns()}:install", None, "proxy.core.install", "proxy-core",
                {"version": reported, "sha256": installed_sha, "asset_sha256": expected, "bytes": len(decompressed)},
            )
    return {"version": reported, "sha256": installed_sha}


def verify_binary(binary: Path, expected_sha: str) -> tuple[bool, str]:
    """Return (matches, actual_sha); an empty expected hash means unrecorded."""
    actual = sha256_file(binary)
    if not expected_sha:
        return True, actual
    return actual == expected_sha.lower(), actual


def record_manual_binary(configuration: Any, repository: Any, target_dir: Path) -> dict[str, Any]:
    """Record an administrator-placed binary so future starts verify it."""
    binary = binary_path(target_dir)
    if not binary.exists():
        raise ProxyCoreInstallError("未发现手动放置的核心二进制")
    reported = probe_version(binary)
    actual = sha256_file(binary)
    configuration.patch_services({BINARY_VERSION_KEY: reported, BINARY_SHA_KEY: actual})
    if repository is not None:
        with contextlib.suppress(Exception):
            repository.record_audit(
                f"proxy-core:{time.time_ns()}:record-manual", None, "proxy.core.record_manual",
                "proxy-core", {"version": reported, "sha256": actual},
            )
    return {"version": reported, "sha256": actual}
