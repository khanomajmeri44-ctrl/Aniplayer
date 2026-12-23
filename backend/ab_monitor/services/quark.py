"""Quark net-disk integration for the agent (official skill CLI as the driver).

网盘取回链路: agent 从资源页发现 pan.quark.cn 分享链接后, 通过本服务
1) saveas 把分享内容转存进用户网盘; 2) browse 转存目录定位视频文件;
3) download 以 SVIP 直链拉取到本地下载目录。全部操作经由官方 skill CLI
(签名/令牌刷新由 CLI 维护), 后端只做编排与进度落账。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from ..capabilities.netdisk import NetdiskDirectoryAccess, QuarkRuntime
from ..jobs import DedupePolicy, JobActor, JobSubmission, resolve_job_capabilities
from ..jobs.execution import ExecutionCanceled, ExecutionLost, StopSignal, check_stop
from ..jobs.ports import DomainJobCapabilities
from .netdisk_files import NetdiskFile, check_flattened_names, ensure_output_directory, strong_etag, validate_filename
from .netdisk_locks import netdisk_output_lock
from .netdisk_storage import netdisk_directory
from .quark_file_selection import file_selectors, selected_videos
from .quark_webdav_conditions import exact_netdisk_path, require_version_etag, resource_version

_NETDISK_OP_LOCKS_GUARD = threading.Lock()
_NETDISK_OP_LOCKS: dict[str, threading.Lock] = {}


class FetchProgress(TypedDict):
    done: int
    total: int
    name: str
    bytes_done: int
    bytes_total: int
    speed_bps: float
    eta_seconds: int | None
    sample_at: float
    sample_bytes: int


LOG = logging.getLogger("ab_monitor.quark")

SIGN_KEY = os.environ.get("ANIPLAYER_QUARK_SIGN_KEY", "")
AGENT_CLIENT_ID = os.environ.get("ANIPLAYER_QUARK_AGENT_CLIENT_ID", "")

# QuarkTV login (QR scanned with the Quark App) - constants mirror the
# official OpenList quark_uc_tv driver.
TV_API = "https://open-api-drive.quark.cn"
TV_CODE_API = "http://api.extscreen.com/quarkdrive"
TV_CLIENT_ID = os.environ.get("ANIPLAYER_QUARK_TV_CLIENT_ID", "")
TV_SIGN_KEY = os.environ.get("ANIPLAYER_QUARK_TV_SIGN_KEY", "")
TV_APP_VER = "1.8.2.2"
TV_CHANNEL = "GENERAL"
TV_DEVICE_BRAND = "Xiaomi"
TV_PLATFORM = "tv"
TV_DEVICE_NAME = "M2004J7AC"
TV_DEVICE_MODEL = "M2004J7AC"
TV_BUILD_DEVICE = "M2004J7AC"
TV_DEVICE_GPU = "Adreno (TM) 550"
TV_ACTIVITY_RECT = "{}"
TV_UA = "Mozilla/5.0 (Linux; U; Android 13; zh-cn; M2004J7AC Build/UKQ1.231108.001) AppleWebKit/533.1 (KHTML, like Gecko) Mobile Safari/533.1"

QUARK_SHARE_MARKERS = ("pan.quark.cn/s/", "pan.quark.cn")

# CLI flags whose values are credentials or one-time authorization codes.
_SENSITIVE_CLI_FLAGS = {"--token", "--cookie", "--password", "--secret", "--refresh-token"}


def _redacted_cli_args(args: list[str]) -> list[str]:
    """Mask credential values before command lines reach application logs."""

    redacted: list[str] = []
    hidden_next = False
    for arg in args:
        if hidden_next:
            redacted.append("***")
            hidden_next = False
            continue
        name, separator, _value = arg.partition("=")
        if name in _SENSITIVE_CLI_FLAGS:
            redacted.append(f"{name}=***" if separator else arg)
            hidden_next = not separator
            continue
        redacted.append(arg)
    return redacted


def services_key(runtime: QuarkRuntime, key: str) -> str:
    """Read one services.* settings value (helper for TV login flow)."""
    try:
        services = runtime.quark.configuration.private_payload().get("services") or {}
        return str((services or {}).get(key) or "")
    except Exception:
        return ""


class QuarkCliError(Exception):
    """Business-level failure reported by the Quark CLI (msg is user-facing)."""


class FileDownloadAborted(Exception):
    """单个文件被用户/Agent 取消: 半截文件已删, 任务里其余文件继续。"""


class IncompleteDownloadError(ConnectionError):
    """网盘流提前结束/大小不符: .part 保留以便 Range 续传, 绝不落终名。"""


@dataclass(frozen=True)
class QuarkSettings:
    enabled: bool = False
    skill_dir: str = "/opt/ab-bangumi-monitor/quark-skill"
    node_path: str = "/usr/bin/node"
    timeout_seconds: int = 2 * 3600
    webdav_base: str = ""
    webdav_user: str = ""
    webdav_password: str = ""
    web_cookie: str = ""
    openlist_admin_password: str = ""
    openlist_admin_username: str = "admin"
    openlist_base: str = "http://127.0.0.1:5244"
    agent_access_token: str = ""
    agent_refresh_token: str = ""
    agent_device_id: str = ""
    tv_refresh_token: str = ""
    tv_device_id: str = ""
    tv_query_token: str = ""


class QuarkCliService:
    namespace = "quark_drive"
    job_type = "quark_fetch"
    netdisk_job_type = "quark_netdisk_fetch"

    def __init__(self, runtime: QuarkRuntime, *, clock: Callable[[], float] = time.time):
        self.runtime = runtime
        self.capabilities = runtime.quark
        self._fetch_directory = getattr(self.capabilities, "fetch_directory", None)
        self.repository = runtime.repository
        self._jobs: DomainJobCapabilities | None = None
        self.clock = clock
        self._webdav_repair_lock = threading.Lock()
        self._webdav_repair_at = 0.0
        self._webdav_repair_error = ""

    @property
    def jobs(self) -> DomainJobCapabilities:
        """Job domain service (resolved lazily; tests may never touch it)."""
        if self._jobs is None:
            self._jobs = resolve_job_capabilities(self.runtime).quark
        return self._jobs

    def settings(self) -> QuarkSettings:
        services = dict(self.capabilities.configuration.private_payload().get("services") or {})
        if not isinstance(services, dict):
            services = {}
        # Dedicated credential provider reads the private key file; credentials
        # are transient and never written into the configuration payload.
        services["quark_openlist_admin_password"] = self.capabilities.openlist_password()
        skill_dir = str(services.get("quark_skill_dir") or "/opt/ab-bangumi-monitor/quark-skill")
        node_path = str(services.get("quark_node_path") or "/usr/bin/node")
        return QuarkSettings(
            enabled=bool(services.get("quark_enabled", False)),
            skill_dir=skill_dir,
            node_path=node_path,
            webdav_base=str(services.get("quark_webdav_base") or ""),
            webdav_user=str(services.get("quark_webdav_user") or ""),
            webdav_password=str(services.get("quark_webdav_password") or ""),
            web_cookie=str(services.get("quark_web_cookie") or ""),
            openlist_admin_password=str(services.get("quark_openlist_admin_password") or ""),
            openlist_admin_username=str(services.get("quark_openlist_admin_username") or "admin"),
            openlist_base=str(services.get("quark_openlist_base") or "http://127.0.0.1:5244").rstrip("/"),
            agent_access_token=str(services.get("quark_agent_access_token") or ""),
            agent_refresh_token=str(services.get("quark_agent_refresh_token") or ""),
            agent_device_id=str(services.get("quark_agent_device_id") or ""),
            tv_refresh_token=str(services.get("quark_tv_refresh_token") or ""),
            tv_device_id=str(services.get("quark_tv_device_id") or ""),
            tv_query_token=str(services.get("quark_tv_query_token") or ""),
        )

    # ------------------------------------------------------------------- cli

    def _run_cli(self, args: list[str], *, timeout_seconds: int, runtime_dir: str | None = None, stop: StopSignal | None = None) -> list[dict[str, Any]]:
        cfg = self.settings()
        if not cfg.enabled:
            raise QuarkCliError("夸克网盘功能未启用")
        cli_path = Path(cfg.skill_dir) / "scripts" / "quark-drive.cjs"
        if not cli_path.exists():
            raise QuarkCliError("夸克网盘 CLI 未安装")
        env = {**os.environ, "CLAUDECODE": "1", "HOME": os.environ.get("HOME", "/tmp")}
        if runtime_dir:
            env["OPENCLAW_RUNTIME_DIR"] = runtime_dir
        command = [cfg.node_path, str(cli_path), *args]
        LOG.info("quark cli exec args=%s", shlex.join(_redacted_cli_args(args))[:200])
        check_stop(stop)
        process = subprocess.Popen(
            command, cwd=cfg.skill_dir, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=(os.name == "posix"),
        )
        deadline = time.monotonic() + max(60, timeout_seconds)
        try:
            while True:
                check_stop(stop)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise QuarkCliError("夸克网盘命令超时，请稍后重试")
                try:
                    stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                    check_stop(stop)
                    break
                except subprocess.TimeoutExpired:
                    continue
            completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        finally:
            if process.poll() is None:
                if os.name == "posix":
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
                try:
                    process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    if os.name == "posix":
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    process.communicate()
        events: list[dict[str, Any]] = []
        for line in (completed.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        result = next((event for event in reversed(events) if event.get("type") == "result"), None)
        if result is None:
            detail = (completed.stderr or completed.stdout or "").strip()[:180]
            raise QuarkCliError(f"夸克网盘命令无返回：{detail or '未知错误'}")
        if int(result.get("code") or 0) != 0:
            raise QuarkCliError(str(result.get("msg") or "夸克网盘命令失败"))
        return events

    # -------------------------------------------------------------- operations

    def save_share(self, url: str, *, stop: StopSignal | None = None) -> dict[str, Any]:
        """Save a shared link into the account drive; returns save info."""
        events = self._run_cli(["saveas", "--url", url], timeout_seconds=900, stop=stop)
        result = next(event for event in reversed(events) if event.get("type") == "result")
        return dict(result.get("data") or {})

    def list_dir(self, parent_fid: str, *, stop: StopSignal | None = None) -> list[dict[str, Any]]:
        events = self._run_cli(["browse", "--parent-fid", parent_fid, "--all"], timeout_seconds=300, stop=stop)
        files: list[dict[str, Any]] = []
        for event in events:
            if event.get("type") != "result":
                continue
            data = event.get("data")
            if isinstance(data, dict) and isinstance(data.get("file_list"), list):
                files.extend(row for row in data["file_list"] if isinstance(row, dict))
        return files

    def download_files(
        self, files: list[dict[str, Any]], output_dir: str, *, stop: StopSignal | None = None,
        receipts: dict[str, list[int]] | None = None,
    ) -> list[dict[str, Any]]:
        names = [str(row.get("file_name") or row.get("filename") or row.get("name") or "") for row in files]
        check_flattened_names(names)
        results = []
        for row, name in zip(files, names, strict=True):
            check_stop(stop)
            fid, expected = str(row["fid"]), int(float(row["size"]))
            transfer = NetdiskFile(Path(output_dir) / name, f"quark-cli:{fid}", expected, directory=self._fetch_directory)
            completed_path = transfer.completed_path()
            if completed_path is None and transfer.recover_publication() is None:
                with tempfile.TemporaryDirectory(prefix="aniplayer-quark-") as staging:
                    self._run_cli(
                        ["download", "--fid", fid, "--output-dir", staging],
                        timeout_seconds=self.settings().timeout_seconds,
                        runtime_dir=staging,
                        stop=stop,
                    )
                    check_stop(stop)
                    candidate = Path(staging) / name
                    if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size != expected:
                        raise IncompleteDownloadError(f"{name} 取回文件与网盘清单不一致")
                    with candidate.open("rb") as source, transfer.open_part(0, {}) as stage:
                        while chunk := source.read(1024 * 1024):
                            check_stop(stop)
                            stage.write(chunk)
                    check_stop(stop)
                    transfer.publish(expected)
            path = (transfer.collect_completion(receipts) if receipts is not None
                    else str(completed_path or transfer.target))
            results.append({"fid": fid, "path": path})
        return results

    # ------------------------------------------------------------- fetch flow

    def fetch_share_to_dir(
        self, url: str, output_dir: str, *, stop: StopSignal | None = None,
        receipts: dict[str, list[int]] | None = None,
    ) -> dict[str, Any]:
        """Full retrieval: locate (or save) the share content, download videos."""
        # Re-saving the same share would duplicate the whole folder in the
        # drive, so reuse the previously saved directory whenever it exists.
        check_stop(stop)
        saved = self._saved_dir(url, stop=stop)
        save_path = saved.get("name") or ""
        if not saved.get("fid"):
            check_stop(stop)
            save_info = self.save_share(url, stop=stop)
            save_path = str(save_info.get("save_path") or "") or save_path
            saved = {"fid": str(((save_info.get("save_as") or {}).get("to_pdir_fid")) or ""), "name": save_path.rsplit("/", 1)[-1]}

        # Preferred path: the OpenList WebDAV bridge mirrors the drive tree,
        # carries no 50MB/file cap and streams at account (SVIP) speed.
        check_stop(stop)
        if self._webdav_ready():
            remote_dir = self._webdav_find_dir(save_path)
            if remote_dir:
                videos = self._webdav_collect_videos(remote_dir, stop=stop)
                if videos:
                    self._ensure_disk_space(output_dir, videos)
                    targets = []
                    # 不再只取前 24 个: 取回分享的目的就是整套内容, 静默截断
                    # 会让任务显示成功但片库缺集。逐文件大小校验 + 重试,
                    # 半截流不会以成品名落盘。
                    for video in videos:
                        check_stop(stop)
                        remote = str(video["remote"])
                        expected = int(float(video.get("size") or 0))
                        etag = strong_etag(video.get("etag"))
                        path = self._download_verified_with_retry(remote, output_dir, expected, stop=stop, expected_etag=etag)
                        check_stop(stop)
                        if receipts is not None:
                            transfer = self._webdav_transfer(remote, output_dir, expected, etag)
                            path = transfer.collect_completion(receipts)
                        targets.append(path)
                    remaining = max(0, len(videos) - len(targets))
                    return {
                        "save_path": save_path,
                        "files_total": len(videos),
                        "files_downloaded": len(targets),
                        "files_remaining": remaining,
                        "webdav_files": targets,
                        "large_files_in_drive": 0,
                        "output_dir": output_dir,
                    }

        # CLI fallback: the open API caps download URLs at 50MB per file, so
        # only small files (subtitles etc.) come back this way.
        videos = self._collect_video_files(saved.get("fid", ""), stop=stop) if saved.get("fid") else []
        if not videos:
            raise ValueError("分享链接中没有找到视频文件")
        videos.sort(key=lambda row: -float(row.get("size") or 0))
        small_files = [
            row for row in videos
            if row.get("fid") and 0 < float(row.get("size") or 0) <= 50 * 1024 * 1024
        ]
        downloaded = self.download_files(small_files, output_dir, stop=stop, receipts=receipts) if small_files else []
        remaining = max(0, len(videos) - len(downloaded))
        return {
            "save_path": save_path,
            "files_total": len(videos),
            "files_downloaded": len(downloaded),
            "files_remaining": remaining,
            "webdav_files": [],
            "files": [item["path"] for item in downloaded],
            "large_files_in_drive": remaining,
            "output_dir": output_dir,
        }

    def _webdav_transfer(
        self, remote_path: str, output_dir: str, expected: int, expected_etag: str = ""
    ) -> NetdiskFile:
        name = remote_path.rstrip("/").rsplit("/", 1)[-1]
        try:
            validate_filename(name)
        except ValueError as exc:
            raise QuarkCliError(str(exc)) from exc
        cfg = self.settings()
        source = json.dumps(["quark-webdav", cfg.webdav_base, cfg.webdav_user, remote_path, expected_etag])
        return NetdiskFile(Path(output_dir) / name, source, expected, directory=self._fetch_directory)

    def _missing_bytes(self, files: list[dict[str, Any]], output_dir: str) -> int:
        """Count remaining bytes only from this source's own transfer."""
        need = 0
        for video in files:
            expected = int(float(video.get("size") or 0))
            if expected <= 0:
                continue
            transfer = self._webdav_transfer(
                str(video["remote"]), output_dir, expected, strong_etag(video.get("etag")),
            )
            if transfer.completed_size() is None and transfer.prepared_size() is None:
                offset, _ = transfer.request_range()
                need += expected - offset
        return need

    def _ensure_disk_space(self, output_dir: str, videos: list[dict[str, Any]]) -> None:
        """Fail before writing when the target volume cannot hold the remaining bytes.

        历史事故: 盘满/中断的取回留下大量截断文件却继续上报进度。提前用
        「远端大小 - 已有 .part/成品」估算所需空间, 预留 1 GiB 余量。
        """
        check_flattened_names([str(row["remote"]).rstrip("/").rsplit("/", 1)[-1] for row in videos])
        need = self._missing_bytes(videos, output_dir)
        if need <= 0:
            return
        try:
            with netdisk_directory(Path(output_dir), self._fetch_directory, create=True) as pinned:
                free = shutil.disk_usage(pinned).free
        except OSError:
            return
        margin = 1024 * 1024 * 1024
        if free < need + margin:
            raise QuarkCliError(
                f"目标磁盘空间不足：本次还需 {need / 1e9:.1f} GB，"
                f"剩余 {free / 1e9:.1f} GB（需预留 1 GB）"
            )

    def _download_verified_with_retry(self, remote_path: str, output_dir: str, expected: int, *,
                                      stop: StopSignal | None = None,
                                      should_abort: Callable[[], bool] | None = None,
                                      attempts: int = 3, expected_etag: str = "") -> str:
        """下载单文件并在每次尝试后校验大小; 截断/断连重试, .part 续传。"""
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            if stop is not None and stop.is_set():
                raise InterruptedError("网盘取回已中断")
            try:
                path = self._webdav_download(
                    remote_path, output_dir, expected_size=expected, stop=stop, should_abort=should_abort,
                    expected_etag=expected_etag,
                )
                if expected > 0:
                    actual = os.path.getsize(path) if os.path.exists(path) else 0
                    if actual != expected:
                        raise IncompleteDownloadError(
                            f"{remote_path.rsplit('/', 1)[-1]} 大小校验失败（本地 {actual} / 网盘 {expected} 字节）"
                        )
                return path
            except (FileDownloadAborted, InterruptedError):
                raise
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    time.sleep(3 * (attempt + 1))
        assert last_error is not None
        raise last_error

    def _saved_dir(self, url: str, *, stop: StopSignal | None = None) -> dict[str, str]:
        """fid + name of the folder an earlier save of this share landed in."""
        try:
            events = self._run_cli(["get-share-saved-dir", "--url", url], timeout_seconds=120, stop=stop)
        except (QuarkCliError, ValueError):
            return {}
        result = next((event for event in reversed(events) if event.get("type") == "result"), None)
        data = (result or {}).get("data") or {}
        return {"fid": str(data.get("pdir_fid") or ""), "name": str(data.get("pdir_name") or "")}

    def _collect_video_files(self, fid: str, depth: int = 0, *, stop: StopSignal | None = None) -> list[dict[str, Any]]:
        """Videos under a drive folder (CLI path), recursing into subfolders."""
        videos: list[dict[str, Any]] = []
        folders: list[str] = []
        check_stop(stop)
        for row in self.list_dir(fid, stop=stop):
            check_stop(stop)
            if str(row.get("file_type")) == "0" or (not row.get("size") and not row.get("format_type")):
                if row.get("fid") and depth < 3:
                    folders.append(str(row["fid"]))
                continue
            if str(row.get("format_type") or "").startswith("video/") or str(row.get("category") or "") == "1":
                videos.append(row)
        # 与 WebDAV 采集一致: 子目录全部递归, 不再按「顶层视频 < 64」或
        # 「最多 8 个子目录」静默截断合集(会漏集)。
        if depth < 3:
            for folder_fid in folders:
                check_stop(stop)
                videos.extend(self._collect_video_files(folder_fid, depth + 1, stop=stop))
        return videos

    @staticmethod
    def _is_video_attachment(name: str) -> bool:
        """合集里的非正片视频附件(NCOP/NCED 无字幕曲/菜单类)。

        「只取正片」过滤用: NCOP/NCED 是合集附带的无字幕 OP/ED 视频(VCB 等
        压制组惯例, 形如 [NCOP01]、NCOP1-13、NCED01); 扫图/CD 本来就不是视频、
        已被扩展名挡掉。排除命名明确的菜单、样片、PV 和 NC 附件, 电影/OVA/
        特典视频(无集号)一律保留, 避免误杀正片。
        """
        from ..rules.video_extras import video_extra
        return video_extra(name)

    def _webdav_collect_videos(self, remote_dir: str, depth: int = 0, *, stop: StopSignal | None = None,
                               main_only: bool = False) -> list[dict[str, Any]]:
        """Recursively list video files under an OpenList directory.

        A row is a directory when the server says so (no content length and
        no content type); files that are not videos are skipped, never
        descended into. ``main_only`` skips NCOP/NCED-style attachments so a
        取回 can搬正片 only (用户指定「只下载正片」)。
        """
        videos: list[dict[str, Any]] = []
        folders: list[str] = []
        check_stop(stop)
        for row in self._webdav_list_dir(remote_dir):
            check_stop(stop)
            name = row.get("filename")
            if not isinstance(name, str) or not name or "/" in name:
                continue
            path = remote_dir.rstrip("/") + "/" + name
            if not exact_netdisk_path(path):
                continue
            size = float(row.get("size") or 0)
            fmt = str(row.get("format_type") or "")
            if not size and not fmt:
                if depth < 3:
                    folders.append(path)
                continue
            if fmt.startswith("video/") or name.rstrip().lower().endswith(
                (".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv")
            ):
                if main_only and self._is_video_attachment(name):
                    continue
                entry: dict[str, Any] = {"remote": path, "filename": name, "size": size}
                if etag := strong_etag(row.get("etag")):
                    entry["etag"] = etag
                videos.append(entry)
        # 合集目录里的子目录必须全部递归: 旧实现只在「顶层视频 < 64 个」时
        # 才下钻, 且最多 8 个子目录, 大盘合集会被静默截断(漏集)。深度限制
        # 仍保留, 防止异常目录树无限展开。
        if depth < 3:
            for folder in folders:
                check_stop(stop)
                videos.extend(self._webdav_collect_videos(folder, depth + 1, stop=stop, main_only=main_only))
        return videos

    # ------------------------------------------------------------- webdav

    def _webdav_ready(self) -> bool:
        cfg = self.settings()
        return bool(cfg.webdav_base and cfg.webdav_user and cfg.webdav_password)

    def _openlist_root_base(self) -> bool:
        """True when the WebDAV base is the OpenList root, not a Quark mount.

        ``/dav`` lists storage mounts (``quark-tv``), not the Quark netdisk;
        watching its children 404 is a mount failure, not a missing folder.
        """
        path = urllib.parse.urlsplit(self.settings().webdav_base).path.rstrip("/")
        return path in {"", "/dav"}

    def _webdav_url(self, path: str, *, base: str | None = None) -> str:
        return f"{(base or self.settings().webdav_base)}{urllib.parse.quote(path)}"

    def _webdav_request(
        self,
        path: str,
        *,
        method: str = "GET",
        timeout: int = 60,
        headers: dict[str, str] | None = None,
        base: str | None = None,
        settings: QuarkSettings | None = None,
    ) -> tuple[int, bytes]:
        """Basic-auth WebDAV call against the OpenList mount."""
        import base64

        cfg = settings if settings is not None else self.settings()
        selected_base = base or cfg.webdav_base
        url = self._webdav_url(path, base=selected_base)
        request = urllib.request.Request(url, method=method)
        if method == "PROPFIND":
            request.add_header("Depth", "1")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        token = base64.b64encode(f"{cfg.webdav_user}:{cfg.webdav_password}".encode()).decode()
        request.add_header("Authorization", "Basic " + token)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()[:200]
        except urllib.error.URLError as exc:
            # 连接被拒/超时曾以裸 URLError 冒到工具层, 用户看到「连续网络错误」
            # 无法定位。这里转成带目标地址的业务文案(不含凭据)。
            target = urllib.parse.urlsplit(selected_base)
            raise QuarkCliError(
                f"OpenList WebDAV 连接失败（{target.hostname or selected_base}:{target.port or 80}）："
                "请确认 OpenList 服务正在运行"
            ) from exc

    def _openlist_base_candidates(self) -> list[str]:
        cfg = self.settings()
        values = [cfg.openlist_base]
        parsed = urllib.parse.urlsplit(cfg.webdav_base)
        if parsed.scheme and parsed.netloc:
            values.append(f"{parsed.scheme}://{parsed.netloc}")
        result: list[str] = []
        for value in values:
            text = str(value or "").rstrip("/")
            if text and text not in result:
                result.append(text)
        return result

    def _openlist_admin_token(self, base: str) -> str:
        cfg = self.settings()
        if not cfg.openlist_admin_password:
            raise QuarkCliError("OpenList 管理密码未配置，无法自动修复网盘接口")
        result = self._login_json(urllib.request.Request(
            base.rstrip("/") + "/api/auth/login",
            data=json.dumps({
                "username": cfg.openlist_admin_username or "admin",
                "password": cfg.openlist_admin_password,
            }).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        ), "OpenList 自动修复登录")
        token = (result.get("data") or {}).get("token") if isinstance(result.get("data"), dict) else None
        if result.get("code") != 200 or not isinstance(token, str) or not token:
            raise QuarkCliError(
                f"OpenList 自动修复登录失败（HTTP {result.get('_http_status', 'unknown')}，code={result.get('code', 'unknown')}）"
            )
        return token

    def _openlist_storage_rows(self, base: str, token: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            result = self._login_json(urllib.request.Request(
                f"{base.rstrip('/')}/api/admin/storage/list?page={page}&per_page=100",
                method="GET",
                headers={"Authorization": token},
            ), "OpenList 自动修复存储列表")
            if result.get("code") != 200:
                raise QuarkCliError(
                    f"OpenList 存储列表失败（HTTP {result.get('_http_status', 'unknown')}，code={result.get('code', 'unknown')}）"
                )
            raw_data = result.get("data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            content = data.get("content") or []
            rows.extend(row for row in content if isinstance(row, dict))
            try:
                total = int(data.get("total") or len(rows))
            except (TypeError, ValueError):
                total = len(rows)
            if not content or page * 100 >= total:
                break
            page += 1
        return rows

    @staticmethod
    def _pick_quark_storage(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        drivers = {"QuarkTV", "Quark", "QuarkOpen"}
        ranked: list[tuple[int, str, dict[str, Any]]] = []
        for row in rows:
            driver = str(row.get("driver") or "")
            mount = str(row.get("mount_path") or "").strip()
            if driver not in drivers or not mount or mount == "/":
                continue
            if driver == "QuarkTV" and mount == "/quark-tv":
                rank = 0
            elif driver == "QuarkTV":
                rank = 1
            elif mount == "/quark":
                rank = 2
            else:
                rank = 3
            ranked.append((rank, mount, row))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return dict(ranked[0][2]) if ranked else None

    def _refresh_openlist_storage(self, base: str, row: dict[str, Any]) -> str:
        cfg = self.settings()
        driver = str(row.get("driver") or "")
        if base.rstrip("/") != cfg.openlist_base.rstrip("/"):
            self._persist_services({"quark_openlist_base": base.rstrip("/")})
        if driver == "QuarkTV":
            try:
                addition = json.loads(str(row.get("addition") or "{}"))
            except ValueError:
                addition = {}
            refresh = str(addition.get("refresh_token") or cfg.tv_refresh_token or "")
            device = str(addition.get("device_id") or cfg.tv_device_id or "")
            query = str(addition.get("query_token") or cfg.tv_query_token or "")
            if not refresh or not device:
                raise QuarkCliError("OpenList QuarkTV 驱动异常，且缺少夸克 TV 凭据；请在账户页重新登录夸克 TV")
            mount = str(row.get("mount_path") or "/quark-tv").strip() or "/quark-tv"
            self._push_quark_tv_to_openlist(refresh, device, query, mount_path=mount)
            return mount
        self.sync_openlist_storage()
        return str(row.get("mount_path") or "/quark")

    def _probe_webdav_mounts(self) -> str | None:
        """Try canonical OpenList WebDAV paths with the existing credentials.

        The settings default can be ``/dav`` (or an old path); probing the
        canonical Quark mounts fixes that without needing the admin password.
        Only run from a root/base URL, never from a specific stale mount.
        """
        cfg = self.settings()
        parsed = urllib.parse.urlsplit(cfg.webdav_base)
        if not parsed.scheme or not parsed.netloc:
            return None
        if parsed.path.rstrip("/") not in {"", "/dav"}:
            return None
        origin = f"{parsed.scheme}://{parsed.netloc}"
        candidates: list[str] = []
        for value in (cfg.webdav_base, origin + "/dav/quark-tv", origin + "/dav/quark"):
            text = value.rstrip("/")
            if text and text not in candidates:
                candidates.append(text)
        for base in candidates:
            try:
                status, _body = self._webdav_request("/", method="PROPFIND", timeout=12, base=base)
            except QuarkCliError:
                continue
            if status in (200, 207):
                path = urllib.parse.urlsplit(base).path.rstrip("/")
                if path.endswith("/quark-tv"):
                    mount = "/quark-tv"
                elif path.endswith("/quark"):
                    mount = "/quark"
                else:
                    # /dav 根目录能列出 OpenList 存储, 但不是 Quark 驱动根;
                    # 继续探测规范挂载, 不要把它当作可用 base。
                    continue
                if base.rstrip("/") != cfg.webdav_base.rstrip("/"):
                    self._persist_services({"quark_webdav_base": base.rstrip("/")})
                return mount
            if status in (401, 403):
                raise QuarkCliError(
                    f"OpenList WebDAV 认证失败（HTTP {status}），请检查网盘设置中的 WebDAV 用户与密码"
                )
        return None

    def repair_webdav_mount(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Find the live OpenList Quark mount and repair a 404 WebDAV base.

        A deployment/reset can leave ``quark_webdav_base`` at ``/dav`` or an
        old mount path; the QuarkTV driver may also be disabled/errored.  We
        log in with the stored OpenList admin password, locate the Quark
        storage, refresh it from stored TV/cookie/agent credentials when
        needed, and persist the actual ``/dav/<mount>`` base.

        ``force_refresh`` is used when the caller already saw a WebDAV 404 but
        OpenList still reports status=work (a stale driver): the stored token
        must be re-pushed instead of trusting the status string.
        """
        cfg = self.settings()
        probed_mount = self._probe_webdav_mounts()
        if probed_mount:
            return {
                "ok": True,
                "base": self.settings().webdav_base,
                "mount": probed_mount,
                "driver": "webdav-probe",
            }
        if not cfg.openlist_admin_password:
            raise QuarkCliError("OpenList 管理密码未配置，无法自动修复网盘接口")
        errors: list[str] = []
        for base in self._openlist_base_candidates():
            try:
                token = self._openlist_admin_token(base)
                rows = self._openlist_storage_rows(base, token)
                row = self._pick_quark_storage(rows)
                if row is None:
                    if cfg.tv_refresh_token and cfg.tv_device_id:
                        if base.rstrip("/") != cfg.openlist_base.rstrip("/"):
                            self._persist_services({"quark_openlist_base": base.rstrip("/")})
                        self._push_quark_tv_to_openlist(
                            cfg.tv_refresh_token, cfg.tv_device_id, cfg.tv_query_token
                        )
                        mount, driver = "/quark-tv", "QuarkTV"
                    elif cfg.web_cookie or (cfg.agent_access_token and cfg.agent_refresh_token):
                        if base.rstrip("/") != cfg.openlist_base.rstrip("/"):
                            self._persist_services({"quark_openlist_base": base.rstrip("/")})
                        self.sync_openlist_storage()
                        mount, driver = "/quark", "Quark"
                    else:
                        raise QuarkCliError("OpenList 没有可用的夸克存储，且缺少 TV/Cookie/Agent 登录凭据")
                    rows = self._openlist_storage_rows(base, self._openlist_admin_token(base))
                    row = self._pick_quark_storage(rows)
                    if row is None:
                        row = {"mount_path": mount, "driver": driver, "status": "work", "disabled": False}
                mount = str(row.get("mount_path") or "").strip() or "/quark"
                driver = str(row.get("driver") or "")
                base_url = f"{base.rstrip('/')}/dav{mount if mount.startswith('/') else '/' + mount}"
                status = str(row.get("status") or "").lower()
                disabled = bool(row.get("disabled"))
                if force_refresh or status != "work" or disabled or base_url.rstrip("/") == cfg.webdav_base.rstrip("/"):
                    mount = self._refresh_openlist_storage(base, row)
                    base_url = f"{base.rstrip('/')}/dav{mount if mount.startswith('/') else '/' + mount}"
                if base.rstrip("/") != cfg.openlist_base.rstrip("/"):
                    self._persist_services({"quark_openlist_base": base.rstrip("/")})
                if base_url.rstrip("/") != cfg.webdav_base.rstrip("/"):
                    self._persist_services({"quark_webdav_base": base_url})
                return {"ok": True, "base": base_url, "mount": mount, "driver": driver}
            except QuarkCliError as exc:
                errors.append(f"{base}: {exc}")
            except Exception as exc:
                errors.append(f"{base}: {type(exc).__name__}")
        detail = "；".join(errors[-2:]) or "未找到可用的 OpenList"
        raise QuarkCliError(f"OpenList WebDAV 挂载自动修复失败：{detail}")

    def _repair_webdav_mount_for_404(self) -> None:
        now = self.clock()
        with self._webdav_repair_lock:
            if now - self._webdav_repair_at < 60:
                if self._webdav_repair_error:
                    raise QuarkCliError(
                        f"OpenList WebDAV HTTP 404，自动修复冷却中：{self._webdav_repair_error}"
                    )
                return
            self._webdav_repair_at = now
        try:
            result = self.repair_webdav_mount(force_refresh=True)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, QuarkCliError) else type(exc).__name__
            with self._webdav_repair_lock:
                self._webdav_repair_error = detail
            LOG.warning("quark webdav auto-repair failed: %s", detail)
            raise QuarkCliError(f"OpenList WebDAV HTTP 404，自动修复失败：{detail}") from exc
        with self._webdav_repair_lock:
            self._webdav_repair_error = ""
        LOG.info(
            "quark webdav auto-repair ok base=%s mount=%s driver=%s",
            result.get("base"),
            result.get("mount"),
            result.get("driver"),
        )

    def _webdav_list_dir(self, remote_dir: str) -> list[dict[str, Any]]:
        """PROPFIND a directory in the OpenList mount; returns file rows.

        认证失败(401/403)与其他非 2xx 一律抛业务错误而不是静默返回空列表:
        空列表=目录下真的没有内容, 静默吞掉 401 会让「密码失效」伪装成
        「网盘里没有这部番」。
        """
        status, body = self._webdav_request(remote_dir.rstrip("/") + "/", method="PROPFIND", timeout=30)
        # 以 /dav 为 base 时, 一级目录就是 OpenList storage 挂载(如 quark-tv);
        # 它 404 说明挂载坏了, 不是普通 stale 子目录。修复成功后 base 会切到
        # 该挂载, 所以重试要读新 base 的根, 而不是把 /quark-tv 再拼一次。
        mount_probe = (
            status == 404
            and self._openlist_root_base()
            and bool(remote_dir.strip("/"))
            and "/" not in remote_dir.strip("/")
        )
        if status == 404 and (not remote_dir.strip("/") or mount_probe):
            self._repair_webdav_mount_for_404()
            if mount_probe:
                remote_dir = "/"
            status, body = self._webdav_request(remote_dir.rstrip("/") + "/", method="PROPFIND", timeout=30)
            if status == 404:
                with self._webdav_repair_lock:
                    self._webdav_repair_error = "修复后 WebDAV 根目录仍返回 404"
        if status in (401, 403):
            raise QuarkCliError(
                f"OpenList WebDAV 认证失败（HTTP {status}），请检查网盘设置中的 WebDAV 用户与密码"
            )
        if status not in (200, 207):
            if status == 404:
                raise QuarkCliError(
                    "OpenList WebDAV 请求失败（HTTP 404）：网盘挂载路径不存在或驱动不可用；"
                    "已尝试自动探测/修复，请检查 OpenList 的 Quark 存储状态"
                )
            raise QuarkCliError(f"OpenList WebDAV 请求失败（HTTP {status}）")
        import xml.etree.ElementTree as ET

        from ..rules.xml import parse_untrusted_xml

        text = body.decode("utf-8", "replace")
        rows: list[dict[str, Any]] = []
        base_path = urllib.parse.unquote(urllib.parse.urlsplit(self.settings().webdav_base).path).rstrip("/")
        self_path = base_path + "/" + remote_dir.strip("/")
        try:
            # OpenList 响应按不可信输入处理: 统一加固解析器拒绝 DTD/内部
            # 实体扩展, 与 RSS/字幕路径同款(安全扫描 2026-10-26 SEC-03)。
            root = parse_untrusted_xml(text)
        except (ET.ParseError, ValueError):
            return rows
        for response in root.iter():
            if not response.tag.endswith("}response") and response.tag != "response":
                continue
            href = ""
            is_dir = False
            size = 0
            content_type = ""
            etag = ""
            for el in response.iter():
                if el.tag.endswith("}href"):
                    try:
                        href = urllib.parse.unquote(el.text or "", errors="strict")
                    except UnicodeDecodeError:
                        href = ""
                elif el.tag.endswith("}collection"):
                    is_dir = True
                elif el.tag.endswith("}getcontenttype"):
                    content_type = el.text or ""
                elif el.tag.endswith("}getetag"):
                    etag = strong_etag(el.text)
                elif el.tag.endswith("}getcontentlength"):
                    try:
                        size = int(el.text or 0)
                    except ValueError:
                        size = 0
            if not href or href.rstrip("/") == self_path.rstrip("/"):
                continue
            name = href.rstrip("/").rsplit("/", 1)[-1]
            row = {"fid": href, "filename": name, "size": size, "webdav": True,
                   "is_dir": is_dir, "format_type": "" if is_dir else content_type}
            if etag:
                row["etag"] = etag
            rows.append(row)
        return rows

    _CANCEL_NAMESPACE = "quark_netdisk"

    @staticmethod
    def _cancel_cache_key(job_id: str) -> str:
        return f"cancel:{job_id}"

    def write_cancel_request(self, job_id: str, *, mode: str, files: list[str] | None = None) -> None:
        """写入取回任务的取消请求(运行循环轮询)。

        mode="all" 取消整个任务(运行循环转成 ExecutionCanceled 走既有取消
        语义); mode="files" 只取消清单内文件——未开始的直接跳过, 正在下载的
        在块边界中止并删除半截文件。取消请求存 cache 而非任务 payload:
        payload 属任务域快照, 运行中改写有竞态; cache 是运行循环与工具层
        共享的轻量通道, 任务终态时清理。
        """
        if mode not in {"files", "all"} or (mode == "all" and files):
            raise ValueError("无效的取消范围")
        selectors = file_selectors(files) if mode == "files" else []
        self.repository.set_cache(
            self._CANCEL_NAMESPACE,
            self._cancel_cache_key(job_id),
            {"mode": mode, "files": selectors},
        )

    def read_cancel_request(self, job_id: str) -> dict[str, Any]:
        try:
            entry = self.repository.get_cache_entry(self._CANCEL_NAMESPACE, self._cancel_cache_key(job_id))
        except Exception:
            return {}
        value = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return {}
        return value if isinstance(value, dict) else {}

    def clear_cancel_request(self, job_id: str) -> None:
        try:
            self.repository.delete_cache_entry(self._CANCEL_NAMESPACE, self._cancel_cache_key(job_id))
        except Exception:
            LOG.debug("cancel request cleanup failed job_id=%s", job_id, exc_info=True)

    def _webdav_download(self, remote_path: str, output_dir: str, *, expected_size: int = 0,
                         stop: StopSignal | None = None,
                         should_abort: Callable[[], bool] | None = None,
                         on_bytes: Callable[[int], None] | None = None, expected_etag: str = "") -> str:
        """Publish a verified WebDAV transfer without replacing another file."""
        check_stop(stop)
        transfer = self._webdav_transfer(remote_path, output_dir, expected_size, expected_etag)
        completed = transfer.completed_path()
        if completed is not None:
            return str(completed)
        if transfer.recover_publication() is not None:
            return str(transfer.target)
        name = transfer.target.name
        offset, etag = transfer.request_range()
        cfg = self.settings()
        url = f"{cfg.webdav_base}{urllib.parse.quote(remote_path)}"
        import base64

        token = base64.b64encode(f"{cfg.webdav_user}:{cfg.webdav_password}".encode()).decode()
        headers = {"Authorization": "Basic " + token}
        if expected_etag:
            headers["If-Match"] = expected_etag
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": etag})
        try:
            while True:
                check_stop(stop)
                try:
                    request = urllib.request.Request(url, headers=headers)
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=3600) as resp:
                        check_stop(stop)
                        status = int(getattr(resp, "status", 200) or 200)
                        response_headers = getattr(resp, "headers", {})
                        if expected_etag and strong_etag(response_headers.get("ETag")) != expected_etag:
                            raise ValueError("网盘文件版本与清单不一致")
                        offset, total = transfer.response_size(status, response_headers, offset, etag)
                        with transfer.open_part(offset, response_headers) as fh:
                            written = offset
                            while True:
                                check_stop(stop)
                                if should_abort is not None and should_abort():
                                    raise FileDownloadAborted(name)
                                chunk = resp.read(1024 * 1024)
                                if not chunk:
                                    break
                                check_stop(stop)
                                if should_abort is not None and should_abort():
                                    raise FileDownloadAborted(name)
                                written += len(chunk)
                                if total and written > total:
                                    raise IncompleteDownloadError(f"{name} 响应超过预期大小")
                                fh.write(chunk)
                                if on_bytes is not None:
                                    on_bytes(written)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code != 416 or not offset:
                        raise
                    offset = 0
                    headers.pop("Range", None)
                    headers.pop("If-Range", None)
        except FileDownloadAborted:
            transfer.discard_part()
            raise
        check_stop(stop)
        try:
            transfer.publish(total)
        except OSError as exc:
            raise IncompleteDownloadError(str(exc)) from exc
        return str(transfer.target)

    def _webdav_find_dir(self, folder_name: str) -> str:
        """Locate the drive folder by name under the mount root; returns its
        WebDAV dir path, or empty string when not found."""
        rows = self._webdav_list_dir("/")
        for row in rows:
            if row.get("filename") == folder_name and row.get("is_dir"):
                return "/" + folder_name
        return ""

    @staticmethod
    def _valid_netdisk_path(path: str, *, allow_root: bool = False) -> bool:
        value = str(path or "").strip()
        if value == "/":
            return allow_root
        if not value.startswith("/") or value.startswith("//"):
            return False
        parts = [part for part in value.split("/") if part]
        return bool(parts) and all(part not in {".", ".."} for part in parts)

    def find_netdisk_dirs(self, query: str) -> list[dict[str, Any]]:
        """Locate drive folders whose name matches query (root + one level deep).

        「从我的网盘保存XX」的第一步: 只读 WebDAV PROPFIND, 不做任何转存/删除。
        根目录与一层子目录都扫(离线下载/转存的内容通常在「来自:...」子目录下),
        目录名与查询词做不区分大小写的包含匹配。
        """
        needle = str(query or "").strip().lower()
        if not needle:
            return []
        found: list[dict[str, Any]] = []

        def matches(name: str) -> bool:
            return needle in str(name or "").lower()

        # /dav 是 OpenList 的 WebDAV 总根, 不是 Quark 驱动根; 先修复到真实
        # 挂载, 避免把 OpenList storage 列表(quark-tv)当成番剧目录。修复失败
        # 必须带原因上抛: 旧实现 suppress 后返回空列表, 用户只会看到「网盘里
        # 没有这部番」, 完全掩盖了 TV 令牌/存储禁用等真实故障。
        if self._openlist_root_base():
            self.repair_webdav_mount(force_refresh=True)
        roots = self._webdav_list_dir("/") or []
        scan_dirs: list[str] = []
        for row in roots:
            name = str(row.get("filename") or "")
            path = f"/{name}"
            if not row.get("is_dir"):
                continue
            if matches(name):
                found.append({"folder": name, "parent": "/", "path": path})
            scan_dirs.append(path)
        for path in scan_dirs[:12]:
            try:
                children = self._webdav_list_dir(path) or []
            except QuarkCliError as exc:
                if "HTTP 404" in str(exc):
                    LOG.info("quark netdisk: stale directory skipped path=%s", path)
                    continue
                raise
            for row in children:
                name = str(row.get("filename") or "")
                if not row.get("is_dir") or not name or name in {".", ".."}:
                    continue
                if matches(name):
                    found.append({"folder": name, "parent": path, "path": f"{path}/{name}"})
        # 每个命中目录附带视频数与总大小, 供模型判断完整性。
        # 某个已消失的目录只跳过它, 不能让整次搜索报 404。
        valid: list[dict[str, Any]] = []
        for entry in found:
            try:
                videos = self._webdav_collect_videos(entry["path"]) or []
            except QuarkCliError as exc:
                if "HTTP 404" in str(exc):
                    LOG.info("quark netdisk: matched folder disappeared path=%s", entry.get("path"))
                    continue
                raise
            entry["videos"] = len(videos)
            entry["main_candidates"] = sum(not self._is_video_attachment(str(v.get("filename") or "")) for v in videos)
            entry["size_gb"] = round(sum(float(v.get("size") or 0) for v in videos) / 1e9, 2)
            valid.append(entry)
        return valid[:8]

    def list_netdisk_videos(self, folder_path: str) -> list[dict[str, Any]]:
        """目录内视频文件清单(供 Agent 自选要取回的文件)。"""
        if not exact_netdisk_path(folder_path):
            raise QuarkCliError("网盘目录路径无效")
        videos = self._webdav_collect_videos(folder_path) or []
        rows: list[dict[str, Any]] = []
        for video in videos:
            name = str(video.get("filename") or "")
            rows.append(
                {
                    "filename": name,
                    "remote_path": str(video.get("remote") or ""),
                    "size_gb": round(float(video.get("size") or 0) / 1e9, 2),
                    "is_attachment": self._is_video_attachment(name),
                }
            )
        return rows

    def list_netdisk_entries(self, folder_path: str, *, limit: int = 200) -> dict[str, Any]:
        """Browse a drive folder (dirs + files) for the agent's file manager."""

        if not exact_netdisk_path(folder_path, allow_root=True):
            raise QuarkCliError("网盘目录路径无效")
        if self._openlist_root_base():
            # /dav 下的 quark-tv 只是 OpenList 挂载名, 不是用户网盘目录;
            # 先修复到真实挂载, 再按新 base 浏览。修复失败会带原因上抛。
            self.repair_webdav_mount(force_refresh=True)
            if folder_path.strip("/") in {"quark-tv", "quark"} and not self._openlist_root_base():
                folder_path = "/"
        remote = "/" if folder_path == "/" else folder_path.rstrip("/") + "/"
        entries: list[dict[str, Any]] = []
        for row in self._webdav_list_dir(remote):
            name = row.get("filename")
            if not isinstance(name, str) or not name or "/" in name:
                continue
            is_dir = bool(row.get("is_dir"))
            path = f"{folder_path.rstrip('/')}/{name}"
            if not exact_netdisk_path(path):
                continue
            lower = name.rstrip().lower()
            kind = "folder" if is_dir else (
                "video" if lower.endswith((".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv")) else "file"
            )
            entries.append(
                {
                    "name": name,
                    "path": path,
                    "kind": kind,
                    "size": int(float(row.get("size") or 0)),
                    "size_gb": round(float(row.get("size") or 0) / 1e9, 3),
                }
            )
        entries.sort(key=lambda entry: (entry["kind"] != "folder", entry["name"].lower()))
        safe_limit = max(1, min(int(limit or 200), 500))
        return {
            "folder": folder_path,
            "entries": entries[:safe_limit],
            "total": len(entries),
            "truncated": len(entries) > safe_limit,
        }

    @staticmethod
    def _file_operation_mount(cfg: QuarkSettings) -> str:
        if not (cfg.enabled and cfg.webdav_base and cfg.webdav_user and cfg.webdav_password):
            raise ValueError("夸克 WebDAV 挂载当前不可用，请重新发起")
        binding = json.dumps([cfg.webdav_base, cfg.webdav_user]).encode()
        return hashlib.sha256(binding).hexdigest()

    def file_operation_mount(self) -> str:
        return self._file_operation_mount(self.settings())

    def _file_operation_settings(self, expected_mount: str | None) -> QuarkSettings:
        cfg = self.settings()
        if expected_mount is not None and self._file_operation_mount(cfg) != expected_mount:
            raise ValueError("夸克 WebDAV 挂载或账号已变化，请重新发起")
        return cfg

    def _webdav_resource_version(self, path: str, cfg: QuarkSettings) -> str | None:
        if not exact_netdisk_path(path):
            raise ValueError("网盘文件路径无效")
        status, body = self._webdav_request(path, method="PROPFIND", timeout=30, headers={"Depth": "0"}, settings=cfg)
        if status == 404:
            return None
        if status != 207:
            raise QuarkCliError(f"无法读取网盘文件版本（HTTP {status}）")
        return resource_version(body, self._webdav_url(path, base=cfg.webdav_base))

    def file_operation_resource(self, path: str, *, expected_mount: str) -> str | None:
        return self._webdav_resource_version(path, self._file_operation_settings(expected_mount))

    def _check_approved_source(self, path: str, cfg: QuarkSettings, etag: str) -> dict[str, str]:
        expected = require_version_etag(etag)
        if self._webdav_resource_version(path, cfg) != expected:
            raise ValueError("网盘源文件已变化，请刷新目录后重新发起")
        return {"If": f"([{expected}])"}

    @staticmethod
    @contextlib.contextmanager
    def _netdisk_path_locks(mount_id: str, *paths: str) -> Any:
        keys = sorted({f"{mount_id}:{p.rstrip('/')}" for p in paths if p})
        with _NETDISK_OP_LOCKS_GUARD:
            locks = [_NETDISK_OP_LOCKS.setdefault(k, threading.Lock()) for k in keys]
        with contextlib.ExitStack() as stack:
            for lock in locks:
                lock.acquire()
                stack.callback(lock.release)
            yield

    def delete_netdisk_path(
        self, path: str, *, expected_mount: str | None = None, expected_source_etag: str | None = None,
    ) -> dict[str, Any]:
        """Delete one file or folder (WebDAV DELETE; folders are recursive)."""

        if not exact_netdisk_path(path):
            raise QuarkCliError("网盘路径无效（不能删除根目录或包含 .. 的路径）")
        cfg = self._file_operation_settings(expected_mount)
        mount_key = expected_mount or f"{cfg.webdav_base}|{cfg.webdav_user}"
        with self._netdisk_path_locks(mount_key, path):
            headers = self._check_approved_source(path, cfg, expected_source_etag) if expected_source_etag is not None else None
            status, body = self._webdav_request(path, method="DELETE", timeout=120, headers=headers, settings=cfg)
        if status in (200, 204):
            return {"ok": True, "path": path, "message": "已删除网盘路径"}
        if status == 207:
            raise QuarkCliError("网盘删除未全部完成，请先刷新目录核对剩余文件")
        if status == 412:
            raise QuarkCliError("网盘文件版本已变化，请刷新目录后重新发起")
        if status == 404:
            raise QuarkCliError("网盘路径不存在或已被删除")
        if status in (401, 403):
            raise QuarkCliError(f"OpenList WebDAV 认证失败（HTTP {status}）")
        detail = body.decode("utf-8", "replace")[:120]
        raise QuarkCliError(f"删除网盘路径失败（HTTP {status}）{('：' + detail) if detail else ''}")

    def move_netdisk_path(
        self, source: str, destination: str, *, overwrite: bool = False, expected_mount: str | None = None,
        expected_source_etag: str | None = None, expected_destination_etag: str | None = None,
    ) -> dict[str, Any]:
        """Move/rename one file or folder within the same WebDAV mount."""

        if not exact_netdisk_path(source) or not exact_netdisk_path(destination):
            raise QuarkCliError("网盘源/目标路径无效（不能移动根目录或包含 .. 的路径）")
        if source.rstrip("/") == destination.rstrip("/"):
            raise QuarkCliError("源路径与目标路径相同")
        if not isinstance(overwrite, bool):
            raise QuarkCliError("overwrite 必须是布尔值")
        cfg = self._file_operation_settings(expected_mount)
        mount_key = expected_mount or f"{cfg.webdav_base}|{cfg.webdav_user}"
        source_url = self._webdav_url(source, base=cfg.webdav_base)
        dest_url = self._webdav_url(destination, base=cfg.webdav_base)
        with self._netdisk_path_locks(mount_key, source, destination):
            headers = {"Destination": dest_url}
            if_clauses: list[str] = []
            if expected_source_etag is not None:
                expected_src = require_version_etag(expected_source_etag)
                if self._webdav_resource_version(source, cfg) != expected_src:
                    raise ValueError("网盘源文件已变化，请刷新目录后重新发起")
                if overwrite:
                    if expected_destination_etag is not None:
                        expected_dst = require_version_etag(expected_destination_etag)
                        if self._webdav_resource_version(destination, cfg) != expected_dst:
                            raise ValueError("网盘目标文件已变化，请刷新目录后重新发起")
                        # RFC 4918 tagged-list If header binds both source and destination
                        # ETags atomically into the MOVE request so concurrent destination
                        # updates cannot be silently overwritten.
                        if_clauses.append(f"<{source_url}> ([{expected_src}])")
                        if_clauses.append(f"<{dest_url}> ([{expected_dst}])")
                    else:
                        if self._webdav_resource_version(destination, cfg) is not None:
                            raise ValueError("网盘目标文件已变化，请刷新目录后重新发起")
                        # Approval of an empty destination must not cover a later arrival.
                        overwrite = False
                        if_clauses.append(f"([{expected_src}])")
                else:
                    if_clauses.append(f"([{expected_src}])")
            elif overwrite and expected_destination_etag is not None:
                expected_dst = require_version_etag(expected_destination_etag)
                if self._webdav_resource_version(destination, cfg) != expected_dst:
                    raise ValueError("网盘目标文件已变化，请刷新目录后重新发起")
                if_clauses.append(f"<{dest_url}> ([{expected_dst}])")
            if if_clauses:
                headers["If"] = " ".join(if_clauses)
            headers["Overwrite"] = "T" if overwrite else "F"
            status, body = self._webdav_request(source, method="MOVE", timeout=120, settings=cfg, headers=headers)
        if status in (201, 204):
            return {"ok": True, "source": source, "destination": destination, "message": "已移动/重命名网盘路径"}
        if status == 207:
            raise QuarkCliError("网盘移动未全部完成，请先刷新源目录和目标目录")
        if status == 412:
            if expected_source_etag is not None or expected_destination_etag is not None:
                raise QuarkCliError("网盘源/目标文件版本已变化或目标路径已存在，请刷新目录后重新发起")
            raise QuarkCliError("目标路径已存在；如需覆盖请明确允许覆盖")
        if status == 409:
            raise QuarkCliError("目标路径的上级目录不存在")
        if status == 404:
            raise QuarkCliError("源路径不存在")
        if status in (401, 403):
            raise QuarkCliError(f"OpenList WebDAV 认证失败（HTTP {status}）")
        detail = body.decode("utf-8", "replace")[:120]
        raise QuarkCliError(f"移动网盘路径失败（HTTP {status}）{('：' + detail) if detail else ''}")

    def create_netdisk_folder(self, path: str, *, expected_mount: str | None = None) -> dict[str, Any]:
        """Create one folder in the drive (WebDAV MKCOL)."""

        if not exact_netdisk_path(path):
            raise QuarkCliError("网盘目录路径无效（不能创建根目录或包含 .. 的路径）")
        cfg = self._file_operation_settings(expected_mount)
        status, body = self._webdav_request(path.rstrip("/") + "/", method="MKCOL", timeout=60, settings=cfg)
        if status == 201:
            return {"ok": True, "path": path, "message": "已创建网盘目录"}
        if status == 405:
            raise QuarkCliError("目标目录已存在")
        if status == 409:
            raise QuarkCliError("上级目录不存在")
        if status in (401, 403):
            raise QuarkCliError(f"OpenList WebDAV 认证失败（HTTP {status}）")
        detail = body.decode("utf-8", "replace")[:120]
        raise QuarkCliError(f"创建网盘目录失败（HTTP {status}）{('：' + detail) if detail else ''}")

    def active_netdisk_fetches(self, *, owner_id: str, is_admin: bool) -> list[dict[str, Any]]:
        """Active/queued netdisk fetch tasks visible to the requester."""

        actor = JobActor(user_id=str(owner_id or ""), is_admin=bool(is_admin))
        listing = self.jobs.queries.list_for_user(actor) or {}
        rows = [
            row for row in (listing.get("jobs") or [])
            if isinstance(row, dict)
            and str(row.get("type") or "") == self.netdisk_job_type
            and str(row.get("status") or "") in {"queued", "running", "canceling"}
        ]
        rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
        results: list[dict[str, Any]] = []
        for row in rows[:20]:
            internal = self.jobs.queries.get(str(row.get("id") or ""))
            if not isinstance(internal, dict):
                continue
            if not is_admin and str(internal.get("owner_id") or "") != str(owner_id or ""):
                continue
            raw_payload = internal.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            raw_files = payload.get("files")
            results.append(
                {
                    "job_id": str(internal.get("id") or ""),
                    "title": str(internal.get("title") or ""),
                    "status": str(internal.get("status") or ""),
                    "percent": int(internal.get("percent") or 0),
                    "message": str(internal.get("message") or "")[:200],
                    "folder": str(payload.get("folder") or ""),
                    "main_only": bool(payload.get("main_only")),
                    "files": [str(item) for item in raw_files][:200] if isinstance(raw_files, list) else [],
                }
            )
        return results

    def netdisk_fetch_to_dir(self, folder_path: str, output_dir: str, *, progress: Callable[..., None] | None = None, stop: StopSignal | None = None,
                             main_only: bool = False, selected_files: list[str] | None = None,
                             cancel_probe: Callable[[], dict[str, Any]] | None = None,
                             receipts: dict[str, list[int]] | None = None) -> dict[str, Any]:
        """Download videos under a drive folder to output_dir via WebDAV.

        SVIP 直链, 无 50MB 限制(与分享取回的开放接口不同); 逐文件流式落盘,
        progress(done, total, name, bytes_written) 用于后台任务进度上报。
        下载使用本次取回专属的暂存文件。只有远端版本和本地暂存身份均匹配时才续传。
        通过大小校验后独占发布; 只复用与本次取回记录匹配的成品。
        main_only=True 只搬正片(跳过 NCOP/NCED 等合集附件视频);
        selected_files 支持网盘清单中的完整路径和历史任务的文件名。
        完整路径只匹配该条目。选中的文件不能落到同一个本地文件名。
        cancel_probe 由 run_netdisk_fetch_job 注入: mode=all 抛
        ExecutionCanceled 取消整个任务; mode=files 跳过/中止清单内文件
        (下载中的在块边界中止并删半截), 其余文件继续。
        """
        check_stop(stop)
        if not exact_netdisk_path(folder_path):
            raise QuarkCliError("网盘目录路径无效")
        videos = self._webdav_collect_videos(folder_path, stop=stop, main_only=main_only) or []
        if selected_files is not None:
            videos = selected_videos(videos, file_selectors(selected_files))
        if not videos:
            raise ValueError("该网盘目录下没有可取回的视频文件" + ("（白名单没有命中任何文件）" if selected_files else ""))
        self._ensure_disk_space(output_dir, videos)
        total = len(videos)
        done = 0
        total_bytes = int(sum(max(0.0, float(video.get("size") or 0)) for video in videos))
        done_bytes = 0
        last_emit = {"at": 0.0}
        written: list[str] = []
        skipped_canceled: list[str] = []
        cancel_all = False

        def emit(done_files: int, name: str, current_bytes: int = 0, *, force: bool = False) -> None:
            """Throttled byte/file progress; extra kwargs stay backward compatible."""
            if progress is None:
                return
            now = time.monotonic()
            if not force and now - last_emit["at"] < 0.8:
                return
            last_emit["at"] = now
            progress(
                done_files, total, name, int(current_bytes),
                bytes_done=int(done_bytes + current_bytes), bytes_total=total_bytes,
            )
        # 当前正在下载的文件名/远端路径: 部分取消只允许中止清单内文件,
        # 之前用「清单非空」判断会把正在下载的无关文件一起中止。
        current_file = {"name": "", "remote": ""}

        def cancel_matches(request: dict[str, Any], name: str, remote: str) -> bool:
            files = request.get("files")
            return request.get("mode") == "files" and isinstance(files, list) and (name in files or remote in files)

        def cancel_entire_request(request: dict[str, Any]) -> bool:
            return request.get("mode") == "all" and request.get("files") in (None, [])

        def abort_current() -> bool:
            nonlocal cancel_all
            if cancel_probe is None:
                return False
            request = cancel_probe()
            if cancel_entire_request(request):
                cancel_all = True
                return True
            return cancel_matches(request, current_file["name"], current_file["remote"])

        for video in videos:
            if stop is not None and stop.is_set():
                break
            name = str(video.get("filename") or video.get("remote", "").rsplit("/", 1)[-1])
            remote_path = str(video.get("remote") or "")
            expected = float(video.get("size") or 0)
            if cancel_probe is not None:
                request = cancel_probe()
                if cancel_entire_request(request):
                    cancel_all = True
                    break
                if cancel_matches(request, name, remote_path):
                    skipped_canceled.append(name)
                    emit(done, name + "（已取消，跳过）", force=True)
                    continue
            last_error: Exception | None = None
            aborted = False
            downloaded_path = ""
            current_file["name"] = name
            current_file["remote"] = remote_path
            for attempt in range(3):
                if stop is not None and stop.is_set():
                    raise InterruptedError("网盘取回已中断")
                try:
                    emit(done, name, 0, force=True)
                    def _on_bytes(current: int, _done: int = done, _name: str = name) -> None:
                        emit(_done, _name, current)
                    downloaded_path = self._webdav_download(
                        remote_path, output_dir, expected_size=int(expected), stop=stop,
                        should_abort=abort_current if cancel_probe is not None else None,
                        on_bytes=_on_bytes,
                        expected_etag=strong_etag(video.get("etag")),
                    )
                    if expected > 0:
                        actual = os.path.getsize(downloaded_path) if os.path.exists(downloaded_path) else 0
                        if actual != expected:
                            raise IncompleteDownloadError(
                                f"{name} 大小校验失败（本地 {actual} / 网盘 {int(expected)} 字节）"
                            )
                    last_error = None
                    break
                except FileDownloadAborted:
                    aborted = True
                    last_error = None
                    break
                except InterruptedError:
                    raise
                except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(3 * (attempt + 1))
            if last_error is not None:
                raise last_error
            if aborted:
                skipped_canceled.append(name)
                emit(done, name + "（已取消）", force=True)
                continue
            check_stop(stop)
            if receipts is not None:
                transfer = self._webdav_transfer(remote_path, output_dir, int(expected), strong_etag(video.get("etag")))
                downloaded_path = transfer.collect_completion(receipts)
            done += 1
            actual = os.path.getsize(downloaded_path) if os.path.exists(downloaded_path) else 0
            done_bytes += int(expected if expected > 0 else actual)
            written.append(downloaded_path)
            emit(done, name, 0, force=True)
        if cancel_all:
            raise ExecutionCanceled("网盘取回已被取消")
        return {
            "files_downloaded": done, "total_videos": total, "files": written,
            "skipped_canceled": skipped_canceled, "output_dir": output_dir,
        }

    def submit_netdisk_fetch_job(self, *, owner: dict[str, Any], folder: str, title: str,
                                 main_only: bool = False, files: list[str] | None = None,
                                 agent_followup: dict[str, Any] | None = None) -> dict[str, Any]:
        owner_id = str(owner.get("id") or "")
        if not exact_netdisk_path(folder):
            raise QuarkCliError("网盘目录路径无效")
        try:
            selectors = file_selectors(files) if files is not None else []
        except ValueError as exc:
            raise QuarkCliError(str(exc)) from exc
        scope = json.dumps([folder, bool(main_only), sorted(selectors)], ensure_ascii=False)
        action_key = f"quark-netdisk:{owner_id}:{hashlib.sha256(scope.encode()).hexdigest()}"

        def same_selection(job: Mapping[str, Any]) -> bool:
            payload = job.get("payload")
            if str(job.get("owner_id") or "") != owner_id or not isinstance(payload, dict):
                return False
            previous = payload.get("files", [])
            return (
                payload.get("folder") == folder and bool(payload.get("main_only")) == bool(main_only)
                and isinstance(previous, list) and all(isinstance(item, str) for item in previous)
                and set(previous) == set(selectors)
            )
        result = self.jobs.submission.submit(
            JobSubmission(
                job_type=self.netdisk_job_type,
                title=f"网盘保存：{title[:70]}",
                actor=JobActor(user_id=owner_id),
                message="已加入后台任务，正在从我的网盘取回视频到下载目录。",
                payload={"folder": folder, "title": title[:240], "owner_id": owner_id,
                         "main_only": bool(main_only), "files": selectors,
                         **({"agent_followup": agent_followup} if agent_followup else {})},
                idempotency_key=action_key,
                percent=2,
            ),
            dedupe=DedupePolicy(match=same_selection),
        )
        return result.job

    def locate_running_netdisk_fetch(self, *, job_id: str, owner_id: str, is_admin: bool) -> tuple[str, str, str] | None:
        """定位一个进行中的网盘取回任务, 返回 (id, title, owner_id)。

        job_id 给定就直接读内部行; 未给定则在请求者可见任务里找最近一个
        queued/running 的 quark_netdisk_fetch 再补读内部行(公开投影不含
        owner_id, 属主校验必须用内部行)。找不到返回 None。
        """
        actor = JobActor(user_id=str(owner_id or ""), is_admin=bool(is_admin))
        candidates: list[str] = []
        if job_id:
            candidates.append(job_id)
        else:
            listing = self.jobs.queries.list_for_user(actor) or {}
            rows = [
                row for row in (listing.get("jobs") or [])
                if isinstance(row, dict)
                and str(row.get("type") or "") == self.netdisk_job_type
                and str(row.get("status") or "") in {"queued", "running"}
            ]
            rows.sort(key=lambda row: str(row.get("updated_at") or ""), reverse=True)
            candidates = [str(row.get("id") or "") for row in rows[:3]]
        for candidate in candidates:
            row = self.jobs.queries.get(candidate)
            if not isinstance(row, dict) or str(row.get("type") or "") != self.netdisk_job_type:
                continue
            if str(row.get("status") or "") not in {"queued", "running"}:
                continue
            return str(row.get("id") or ""), str(row.get("title") or ""), str(row.get("owner_id") or "")
        return None

    @staticmethod
    def _finish_local_fetch(
        base: str, output_dir: str, result: dict[str, Any], checkpoint: Callable[[], None],
        receipts: dict[str, list[int]], *, directory: NetdiskDirectoryAccess | None = None,
    ) -> str:
        from .fetch_intake import finish_fetch_intake

        files_key = "webdav_files" if result.get("webdav_files") else "files"
        paths = result.get(files_key)
        if not isinstance(paths, list) or not paths:
            return output_dir
        if len(paths) != len(receipts):
            raise ValueError("网盘取回文件缺少可验证的完成记录")
        intake, files, directories = finish_fetch_intake(
            base, output_dir, list(receipts), checkpoint, receipts=receipts, directory=directory,
        )
        result[files_key] = files
        if intake.get("split"):
            result["fetch_intake"] = intake
        if directories:
            result.update(output_dir=directories[0], output_dirs=directories)
            return "、".join(directories)
        return output_dir

    def run_netdisk_fetch_job(self, job_id: str) -> None:
        claim = self.jobs.execution.claim(job_id, self.netdisk_job_type, initial={"percent": 6})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        context = self.jobs.execution.execution_context(job_id, token)
        raw_payload = claim.job.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        try:
            context.checkpoint()
            folder = payload.get("folder")
            if not exact_netdisk_path(folder):
                raise ValueError("网盘目录路径无效")
            title = str(payload.get("title") or "netdisk")
            # 入库预处理防线: 落盘目录名剥发布组/技术标签, 保持与片库其他
            # 作品一致的可读命名(2026-10-14 "VCB-Studio] X" 类清洗问题双保险)。
            from .fetch_intake import normalize_fetch_title

            safe_title = self.capabilities.safe_segment(normalize_fetch_title(title)) or "netdisk-fetch"
            # 落点必须是本进程可达且在媒体扫描范围内的路径: fetch_output_root
            # 是媒体根 host_path; 旧运行时(无该能力)回退 download_root。
            # 直接落媒体根下 <标题>/, 与其他番剧结构一致——不要再套 quark/
            # 二级目录: 扫描器会把顶层共享目录当成作品条目(生产实锤: quark/
            # 被建成「伪恋:」条目, 后续取回的 108 个文件全部上卷挂它下面,
            # 新作品永远不出现独立卡片)。
            fetch_root = getattr(self.capabilities, "fetch_output_root", None)
            base = str(fetch_root() if callable(fetch_root) else self.capabilities.download_root()).rstrip("/")
            ensure_output_directory(Path(base), self._fetch_directory)
            output_dir = f"{base}/{safe_title}"
            lock = netdisk_output_lock(self.repository, output_dir)
            try:
                lock.__enter__()
            except TimeoutError as exc:
                raise QuarkCliError("该作品目录已有取回任务正在写入，请等待完成后再试") from exc
            try:
                fetching_since = time.time()
                state: FetchProgress = {
                    "done": 0, "total": 0, "name": "",
                    "bytes_done": 0, "bytes_total": 0,
                    "speed_bps": 0.0, "eta_seconds": None,
                    "sample_at": time.monotonic(), "sample_bytes": 0,
                }
                stop_touch = threading.Event()

                def push_progress(*, elapsed: bool = False) -> None:
                    now = time.monotonic()
                    dt = now - float(state["sample_at"])
                    delta = max(0, int(state["bytes_done"]) - int(state["sample_bytes"]))
                    if dt >= 0.5:
                        if delta > 0:
                            instant = delta / dt
                            previous = float(state["speed_bps"])
                            state["speed_bps"] = (
                                instant if previous <= 0 else previous * 0.65 + instant * 0.35
                            )
                        elif dt >= 10:
                            # 长时间没有新字节: 速度为 0, 不再显示过期 ETA。
                            state["speed_bps"] = 0.0
                        state["sample_at"] = now
                        state["sample_bytes"] = int(state["bytes_done"])
                    total_bytes = max(0, int(state["bytes_total"]))
                    done_bytes = max(0, int(state["bytes_done"]))
                    shown_bytes = min(done_bytes, total_bytes) if total_bytes > 0 else done_bytes
                    remaining = max(0, total_bytes - done_bytes)
                    speed = max(0.0, float(state["speed_bps"]))
                    eta = int(remaining / speed) if speed > 0 and remaining > 0 else None
                    if eta is not None and eta > 7 * 86400:
                        eta = None
                    state["eta_seconds"] = eta
                    fraction = (
                        min(1.0, done_bytes / total_bytes)
                        if total_bytes > 0
                        else min(1.0, state["done"] / max(1, state["total"]))
                    )
                    elapsed_minutes = int((time.time() - fetching_since) / 60)
                    prefix = f"（已 {elapsed_minutes} 分钟）" if elapsed else ""
                    current = f"：{state['name'][:48]}" if state["name"] else ""
                    self.jobs.execution.progress(
                        job_id, token=token, percent=min(90, 10 + int(fraction * 80)),
                        message=f"正在从网盘取回 {state['done']}/{state['total']} 个文件{prefix}{current}",
                        extra={"netdisk": {
                            "files_done": int(state["done"]),
                            "files_total": int(state["total"]),
                            "bytes_done": int(shown_bytes),
                            "bytes_total": total_bytes,
                            "speed_bps": round(speed, 1),
                            "eta_seconds": eta,
                            "current_file": state["name"][:200],
                        }},
                    )

                def touch_progress() -> None:
                    while not stop_touch.wait(15):
                        push_progress(elapsed=True)

                toucher = threading.Thread(target=touch_progress, daemon=True, name=f"quark-netdisk-touch-{job_id[-8:]}")
                toucher.start()

                def progress(
                    done: int, total: int, name: str, _current_bytes: int,
                    *, bytes_done: int = 0, bytes_total: int = 0,
                ) -> None:
                    context.checkpoint()
                    state["done"], state["total"], state["name"] = done, total, name
                    state["bytes_done"], state["bytes_total"] = int(bytes_done), int(bytes_total)
                    push_progress()

                def cancel_probe() -> dict[str, Any]:
                    return self.read_cancel_request(job_id)

                receipts: dict[str, list[int]] = {}
                try:
                    main_only = bool(payload.get("main_only"))
                    raw_files = payload.get("files", [])
                    selected_files = None if raw_files == [] else file_selectors(raw_files)
                    result = self.netdisk_fetch_to_dir(
                        folder, output_dir, progress=progress, stop=context, main_only=main_only,
                        selected_files=selected_files, cancel_probe=cancel_probe, receipts=receipts,
                    )
                finally:
                    stop_touch.set()
                    toucher.join(timeout=2)
                    self.clear_cancel_request(job_id)
                context.checkpoint()
                locations = self._finish_local_fetch(
                    base, output_dir, result, context.checkpoint, receipts, directory=self._fetch_directory,
                )
                skipped = result.get("skipped_canceled") or []
                skipped_note = f"（其中 {len(skipped)} 个按取消请求跳过：{'、'.join(str(item)[:40] for item in skipped[:5])}{'…' if len(skipped) > 5 else ''}）" if skipped else ""
                self.jobs.execution.complete(job_id, token=token, message=(f"已从我的网盘取回 {result['files_downloaded']}/{result['total_videos']} 个视频（大小校验通过）到 {locations}。{skipped_note}"), result={"message": f"网盘取回完成，共 {result['files_downloaded']} 个文件", **result})
            finally:
                lock.__exit__(None, None, None)
        except ExecutionCanceled:
            self.clear_cancel_request(job_id)
            self.jobs.execution.finish_canceled(job_id, token=token)
        except ExecutionLost:
            return
        except IncompleteDownloadError as exc:
            self.clear_cancel_request(job_id)
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.warning("quark netdisk fetch incomplete job_id=%s: %s", job_id, exc)
            self.jobs.execution.fail(
                job_id, token=token, error=str(exc)[:200],
                message=(
                    f"网盘取回未完成：{str(exc)[:120]}。已完成的文件已保留，"
                    "未完成的文件保存为 .part，重新提交取回会从断点续传。"
                ),
            )
        except QuarkCliError as exc:
            self.clear_cancel_request(job_id)
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.warning("quark netdisk fetch job failed job_id=%s: %s", job_id, exc)
            self.jobs.execution.fail(job_id, token=token, error=str(exc)[:200], message=str(exc)[:200])
        except Exception as exc:
            self.clear_cancel_request(job_id)
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.exception("quark netdisk fetch job failed job_id=%s", job_id)
            self.jobs.execution.fail(job_id, token=token, error=str(exc)[:200], message="网盘取回失败，请稍后重试或检查网盘目录。")

    # -------------------------------------------------- signed agent requests

    def _agent_signed_request(self, path: str, *, query: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Signed call against /agent/v1/* using the configured agent token."""
        import hashlib
        import urllib.parse
        import urllib.request
        import uuid as uuid_module

        cfg = self.settings()
        access = cfg.agent_access_token
        tm = str(int(time.time() * 1000))
        token = hashlib.sha256(f"POST&{path}&{tm}&{SIGN_KEY}".encode()).hexdigest()
        query_params = {"req_id": str(uuid_module.uuid4())}
        query_params.update(query or {})
        url = f"https://open-api-drive.quark.cn{path}?" + urllib.parse.urlencode(query_params)
        headers = {
            "x-pan-client-id": AGENT_CLIENT_ID, "x-pan-tm": tm, "x-pan-token": token,
            "X-Agent-ID": "claudecode", "Content-Type": "application/json", "Accept": "application/json",
        }
        if access:
            headers["Authorization"] = f"Bearer {access}"
        request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                         method="POST", headers=headers)
        last_error: Exception | None = None
        for _attempt in range(3):
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as resp:
                    value = json.loads(resp.read().decode())
                    if not isinstance(value, dict):
                        raise ValueError("夸克响应必须为 JSON 对象")
                    return value
            except (OSError, ValueError) as exc:
                last_error = exc
                time.sleep(1.5)
        raise QuarkCliError("夸克网盘登录服务暂时不可用，请稍后重试") from last_error

    # ---------------------------------------------------------------- login

    def login_start(self) -> dict[str, Any]:
        """Create an authorize page: the user opens it, confirms, and reads the
        displayed page code.  No cookie copying required."""
        result: dict[str, Any] = {}
        # The endpoint sometimes answers success with empty data when called
        # repeatedly; one bounded retry reliably yields the page.
        for _attempt in range(2):
            result = self._agent_signed_request(
                "/agent/v1/get_authorize_page_url",
                body={
                    "client_device_id": self.settings().agent_device_id or "aniplayer-server",
                    "device_name": "AniPlayer",
                    "agent_id": "claudecode",
                    "client_id": AGENT_CLIENT_ID,
                    "work_dir": "/tmp",
                },
            )
            data = result.get("data") or {}
            if data.get("authorizePageUrl") and data.get("pageCode"):
                break
            time.sleep(1.5)
        data = result.get("data") or {}
        page_url = str(data.get("authorize_page_url") or data.get("authorizePageUrl") or "")
        page_code = str(data.get("page_code") or data.get("pageCode") or "")
        if not page_url or not page_code:
            raise QuarkCliError(str(result.get("agent_msg") or result.get("error_info") or "授权页获取失败"))
        return {"authorize_url": page_url, "page_code": page_code}

    def login_page_code(self, page_code: str, authorize_url: str) -> dict[str, Any]:
        """Exchange the authorization code (AAC-...) shown on the authorize
        page for account tokens via the signed agent endpoint."""
        import urllib.request
        import uuid as uuid_module

        cfg = self.settings()
        auth_code = str(page_code or "").strip()
        if not auth_code:
            raise QuarkCliError("请输入授权页显示的授权码（AAC- 开头）")
        tm = str(int(time.time() * 1000))
        token = hashlib.sha256(f"GET&/agent/v1/oauth/agent_auth_code&{tm}&{SIGN_KEY}".encode()).hexdigest()
        url = ("https://open-api-drive.quark.cn/agent/v1/oauth/agent_auth_code?"
               + urllib.parse.urlencode({
                   "req_id": str(uuid_module.uuid4()),
                   "agent_auth_code": auth_code,
                   "client_device_id": cfg.agent_device_id or "aniplayer-server",
                   "device_name": "AniPlayer",
                   "agent_id": "claudecode",
                   "work_dir": "/tmp",
               }))
        request = urllib.request.Request(url, headers={
            "x-pan-client-id": AGENT_CLIENT_ID, "x-pan-tm": tm, "x-pan-token": token,
            "X-Agent-ID": "claudecode", "Accept": "application/json",
        })
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as resp:
                payload = json.loads(resp.read().decode())
        except (OSError, ValueError) as exc:
            raise QuarkCliError(f"授权码兑换失败（{type(exc).__name__}），请稍后重试") from exc
        if not isinstance(payload, dict):
            raise QuarkCliError("授权码兑换返回无效响应")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        access = str((data or {}).get("access_token") or "")
        if payload.get("status") != 0 or not access:
            reason = str(payload.get("agent_msg") or payload.get("error_info") or "授权码无效或已过期（有效期 20 分钟）")
            raise QuarkCliError(reason)
        return {
            "ok": True,
            "message": "账号登录成功，令牌已保存",
            "access_token": access,
            "refresh_token": str((data or {}).get("refresh_token") or ""),
            "device_id": str((data or {}).get("device_id") or cfg.agent_device_id or "aniplayer"),
        }

    def _tv_sign(self, method: str, pathname: str, device_id: str) -> tuple[str, str, str]:
        tm = str(int(self.clock() * 1000))
        token = hashlib.sha256(f"{method}&{pathname}&{tm}&{TV_SIGN_KEY}".encode()).hexdigest()
        req_id = hashlib.md5((device_id + tm).encode()).hexdigest()
        return tm, token, req_id

    def _persist_services(self, values: dict[str, Any]) -> None:
        self.capabilities.configuration.patch_services(values)

    def _tv_device_params(self, method: str, path: str, device_id: str) -> dict[str, str]:
        _, _, req_id = self._tv_sign(method, path, device_id)
        return {
            "req_id": req_id, "app_ver": TV_APP_VER, "device_id": device_id,
            "device_brand": TV_DEVICE_BRAND, "platform": TV_PLATFORM,
            "device_name": TV_DEVICE_NAME, "device_model": TV_DEVICE_MODEL,
            "build_device": TV_BUILD_DEVICE, "build_product": TV_BUILD_DEVICE,
            "device_gpu": TV_DEVICE_GPU, "activity_rect": TV_ACTIVITY_RECT, "channel": TV_CHANNEL,
        }

    @staticmethod
    def _login_json(request: urllib.request.Request, stage: str) -> dict[str, Any]:
        """Consume error JSON too, without exposing signed URLs, tokens or response bodies."""
        try:
            try:
                response = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                http_status = getattr(response, "status", 200)
                try:
                    payload = json.loads(response.read())
                except (ValueError, UnicodeError):
                    raise QuarkCliError(f"{stage}失败（HTTP {http_status}，非 JSON 响应）") from None
            if not isinstance(payload, dict):
                raise QuarkCliError(f"{stage}返回无效响应")
            payload["_http_status"] = http_status
            return payload
        except (OSError, urllib.error.URLError):
            raise QuarkCliError(f"{stage}网络请求失败，请稍后重试") from None

    def _tv_oauth(self, path: str, device_id: str, extra: dict[str, str]) -> dict[str, Any]:
        tm, token, req_id = self._tv_sign("GET", path, device_id)
        signed = {"x-pan-client-id": TV_CLIENT_ID, "x-pan-tm": tm, "x-pan-token": token}
        query = {
            **self._tv_device_params("GET", path, device_id), "req_id": req_id,
            "access_token": "", "client_id": TV_CLIENT_ID, "scope": "netdisk", **extra, **signed,
        }
        request = urllib.request.Request(
            TV_API + path + "?" + urllib.parse.urlencode(query),
            headers={"Accept": "application/json", "User-Agent": TV_UA, **signed},
        )
        return self._login_json(request, "夸克 TV 授权")

    @staticmethod
    def _tv_session_id(query_token: str) -> str:
        return hashlib.sha256(query_token.encode()).hexdigest()[:32]

    def tv_login_qr(self) -> dict[str, Any]:
        from ..persistence.locks import ProcessFileRLock

        with ProcessFileRLock(self.repository.path.with_name("quark-tv-login.lock")):
            cfg = self.settings()
            device_id = cfg.tv_device_id or hashlib.md5(str(self.clock()).encode()).hexdigest()
            payload = self._tv_oauth("/oauth/authorize", device_id, {
                "auth_type": "code", "qrcode": "1", "qr_width": "460", "qr_height": "460",
            })
            qr_data, query_token = payload.get("qr_data"), payload.get("query_token")
            if payload.get("status") != 0 or not isinstance(qr_data, str) or not isinstance(query_token, str) or not query_token:
                raise QuarkCliError(f"二维码生成失败（errno={payload.get('errno', 'unknown')}）")
            self._persist_services({
                "quark_tv_device_id": device_id, "quark_tv_query_token": query_token,
                "quark_tv_auth_code": "", "quark_tv_login_status": "pending",
            })
            return {"ok": True, "qr_data": qr_data, "qr_format": "png_base64",
                    "session_id": self._tv_session_id(query_token)}

    def tv_login_poll(self, *, session_id: str = "") -> dict[str, Any]:
        from ..persistence.locks import ProcessFileRLock

        # Serializes one-time code consumption across requests and service processes.
        with ProcessFileRLock(self.repository.path.with_name("quark-tv-login.lock")):
            return self._tv_login_poll(session_id)

    def _tv_login_poll(self, session_id: str) -> dict[str, Any]:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        query_token = str(services.get("quark_tv_query_token") or "")
        device_id = str(services.get("quark_tv_device_id") or "")
        if not query_token or not device_id:
            raise QuarkCliError("请先生成登录二维码")
        if session_id and session_id != self._tv_session_id(query_token):
            return {"ok": False, "status": "superseded", "message": "二维码已被新会话替换，请使用最新二维码"}
        state = services.get("quark_tv_login_status")
        if state == "ok":
            return {"ok": True, "status": "ok", "message": "TV 登录成功，OpenList QuarkTV 已配置"}
        if state == "expired":
            return {"ok": False, "status": "expired", "message": "二维码已过期，请重新生成并扫码"}
        refresh = str(services.get("quark_tv_refresh_token") or "")
        if state != "sync_pending" or not refresh:
            code = str(services.get("quark_tv_auth_code") or "")
            if not code:
                payload = self._tv_oauth("/oauth/code", device_id, {"query_token": query_token})
                errno = payload.get("errno", 0)
                if errno == 11003:
                    return {"ok": False, "status": "pending", "message": "等待扫码确认"}
                if errno == 11002:
                    self._persist_services({"quark_tv_login_status": "expired"})
                    return {"ok": False, "status": "expired", "message": "二维码已过期，请重新生成并扫码"}
                if payload.get("status") != 0 or errno != 0 or not isinstance(payload.get("code"), str) or not payload["code"]:
                    raise QuarkCliError(f"获取授权码失败（errno={errno}）")
                code = payload["code"]
                # Keep the one-time code for a retry if the exchange service is temporarily unavailable.
                self._persist_services({"quark_tv_auth_code": code})
            body = {**self._tv_device_params("POST", "/token", device_id), "code": code}
            granted = self._login_json(urllib.request.Request(
                TV_CODE_API + "/token", data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json", "User-Agent": TV_UA},
            ), "TV 令牌交换")
            data = granted.get("data")
            if not isinstance(data, dict):
                data = {}
            refresh = str(data.get("refresh_token") or "")
            if granted.get("code") != 200 or data.get("status") != 0 or data.get("errno", 0) != 0 or not refresh:
                raise QuarkCliError(f"TV 令牌交换失败（HTTP {granted['_http_status']}，errno={data.get('errno', 'unknown')}）")
            self._persist_services({
                "quark_tv_refresh_token": refresh, "quark_tv_device_id": device_id,
                "quark_tv_auth_code": "", "quark_tv_login_status": "sync_pending",
            })
        self._push_quark_tv_to_openlist(refresh, device_id, query_token)
        self._persist_services({"quark_tv_login_status": "ok"})
        return {"ok": True, "status": "ok", "message": "TV 登录成功，OpenList QuarkTV 已配置"}

    def test_openlist_connection(self) -> dict[str, Any]:
        """用当前配置的管理员账户真实登录一次 OpenList(设置页测试连接按钮)。"""
        cfg = self.settings()
        if not cfg.openlist_admin_password:
            raise QuarkCliError("尚未配置 OpenList 管理密码")
        username = cfg.openlist_admin_username or "admin"
        started = time.perf_counter()
        request = urllib.request.Request(
            cfg.openlist_base + "/api/auth/login",
            data=json.dumps({"username": username, "password": cfg.openlist_admin_password}).encode(),
            method="POST", headers={"Content-Type": "application/json"},
        )
        result = self._login_json(request, "OpenList 连接测试")
        if result.get("code") != 200:
            raise QuarkCliError(f"OpenList 连接失败（HTTP {result['_http_status']}，code={result.get('code', 'unknown')}，请检查账户与密码）")
        return {
            "ok": True,
            "message": "OpenList 连接成功，管理员凭据验证通过",
            "base": cfg.openlist_base,
            "username": username,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    def _push_quark_tv_to_openlist(
        self, refresh: str, device_id: str, query_token: str = "", *, mount_path: str = "/quark-tv"
    ) -> None:
        mount_path = (mount_path or "/quark-tv").strip() or "/quark-tv"
        if not mount_path.startswith("/"):
            mount_path = "/" + mount_path
        cfg = self.settings()
        if not cfg.openlist_admin_password:
            raise QuarkCliError("TV 令牌已保存，请配置 OpenList 管理密码后重试")
        headers = {"Content-Type": "application/json"}

        def ol(path: str, body: dict[str, Any] | None = None, method: str = "POST") -> dict[str, Any]:
            result = self._login_json(urllib.request.Request(
                cfg.openlist_base + path, data=json.dumps(body).encode() if body is not None else None,
                method=method, headers=headers,
            ), "OpenList 同步")
            if result.get("code") != 200:
                raise QuarkCliError(f"OpenList 同步失败（HTTP {result['_http_status']}，code={result.get('code', 'unknown')}）")
            return result

        login = ol("/api/auth/login", {"username": cfg.openlist_admin_username or "admin", "password": cfg.openlist_admin_password})
        jwt = (login.get("data") or {}).get("token")
        if not isinstance(jwt, str) or not jwt:
            raise QuarkCliError("OpenList 登录未返回令牌")
        headers["Authorization"] = jwt

        def find_storage() -> dict[str, Any] | None:
            page = 1
            while True:
                data = ol(f"/api/admin/storage/list?page={page}&per_page=100", method="GET").get("data") or {}
                rows = data.get("content") or []
                for row in rows:
                    if row.get("mount_path") == mount_path:
                        return dict(row)
                if not rows or page * 100 >= int(data.get("total") or len(rows)):
                    return None
                page += 1

        existing = find_storage()
        if existing and existing.get("driver") != "QuarkTV":
            raise QuarkCliError(f"{mount_path} 已被其他驱动使用，请先检查 OpenList 配置")
        addition = json.loads(existing.get("addition") or "{}") if existing else {"root_folder_id": "0"}
        addition.update({"refresh_token": refresh, "device_id": device_id,
                         "query_token": query_token, "link_method": "download"})
        if existing:
            existing["addition"] = json.dumps(addition, ensure_ascii=False)
            # 手动停用/驱动报错后, 只更新 addition 不会重新挂载; 必须同时
            # 清除 disabled 并标记 work, 否则 WebDAV 永远 404。
            existing["disabled"] = False
            existing["status"] = "work"
            ol("/api/admin/storage/update", existing)
        else:
            ol("/api/admin/storage/create", {
                "mount_path": mount_path, "driver": "QuarkTV", "cache_expiration": 30,
                "addition": json.dumps(addition, ensure_ascii=False), "order": 0,
                "disabled": False,
            })
            existing = find_storage()
        if not existing:
            raise QuarkCliError("OpenList 未返回 QuarkTV 存储，请重试同步")
        # OpenList 的驱动初始化是异步的; 刚 update 完立刻 get 可能仍是 error/
        # disabled。短暂轮询再判定, 避免一次瞬时状态把整次修复判死。
        stored: dict[str, Any] = {}
        for attempt in range(4):
            stored = ol(f"/api/admin/storage/get?id={int(existing['id'])}", method="GET").get("data") or {}
            if stored.get("status") == "work" and not stored.get("disabled"):
                break
            if attempt < 3:
                time.sleep(1.0)
        if stored.get("status") != "work" or stored.get("disabled"):
            raise QuarkCliError(
                "TV 令牌已保存，但 OpenList QuarkTV 尚未就绪"
                f"（status={stored.get('status') or 'unknown'}，disabled={bool(stored.get('disabled'))}）；"
                "请检查夸克 TV 登录是否过期，必要时在账户页重新扫码"
            )
        saved_addition = json.loads(stored.get("addition") or "{}")
        self._persist_services({
            # OpenList may rotate the refresh token during driver initialization.
            "quark_tv_refresh_token": saved_addition.get("refresh_token") or refresh,
            "quark_webdav_base": cfg.openlist_base.rstrip("/") + "/dav" + mount_path,
        })

    def login_with_agent_code(self, code: str) -> dict[str, Any]:
        """Exchange an agent auth code (CAC-...) for drive access via the
        official CLI login.  The CLI refreshes and stores its own tokens in
        the skill config, so later CLI operations keep working."""
        code = str(code or "").strip()
        if not code:
            raise QuarkCliError("请输入授权码")
        events = self._run_cli(["login", "--token", code], timeout_seconds=180)
        result = next(event for event in reversed(events) if event.get("type") == "result")
        if int(result.get("code") or 0) != 0:
            raise QuarkCliError(str(result.get("msg") or "授权失败"))
        return {"ok": True, "message": str(result.get("msg") or "授权成功")}

    def validate_web_cookie(self, cookie: str) -> dict[str, Any]:
        """Check a pan.quark.cn cookie against the member endpoint."""
        import urllib.request

        cookie = str(cookie or "").strip()
        if "kps=" not in cookie:
            raise QuarkCliError("Cookie 不像有效的夸克网盘会话（缺少 kps 字段）")
        request = urllib.request.Request(
            "https://drive-pc.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc",
            headers={"Cookie": cookie, "Referer": "https://pan.quark.cn/", "User-Agent": "Mozilla/5.0"},
        )
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=15) as resp:
                data = json.loads(resp.read().decode())
        except Exception as exc:
            raise QuarkCliError(f"Cookie 验证失败：{type(exc).__name__}") from exc
        member = (data.get("data") or {}).get("member") if isinstance(data.get("data"), dict) else None
        if data.get("status") != 0 and data.get("code") != 0:
            raise QuarkCliError("Cookie 已失效或无效")
        vip = "SVIP" if (member or {}).get("is_svip") or (member or {}).get("vip_type") == "SVIP" else "普通"
        return {"ok": True, "message": f"Cookie 验证通过（{vip} 账号）", "vip": vip}

    def _skill_agent_tokens(self) -> dict[str, str]:
        """Read the agent tokens the CLI stored after login."""
        cfg = self.settings()
        config_path = Path(cfg.skill_dir) / "claudecode" / "config.json"
        try:
            config = json.loads(config_path.read_text())
        except Exception:
            return {}
        user = (config.get(config.get("currentUserId")) or {}) if isinstance(config, dict) else {}
        return {
            "access_token": str(user.get("accessToken") or ""),
            "refresh_token": str(user.get("refreshToken") or ""),
        }

    def sync_openlist_storage(self) -> dict[str, Any]:
        """Create/update the /quark storage in OpenList from current creds.

        优先使用网页 Cookie(Quark 驱动, 无 50MB 限制); 没有 Cookie 时用
        agent 令牌(QuarkOpen 驱动, 受 50MB 限制)。"""
        import base64
        import urllib.request

        cfg = self.settings()
        if not cfg.openlist_admin_password:
            raise QuarkCliError("未配置 OpenList 管理密码")
        cookie = cfg.web_cookie
        tokens = {
            "access_token": cfg.agent_access_token or "",
            "refresh_token": cfg.agent_refresh_token or "",
        }
        if not tokens["access_token"]:
            tokens = self._skill_agent_tokens()
        if cookie:
            driver, addition = "Quark", {"cookie": cookie, "root_folder_id": "0"}
        elif tokens.get("access_token") and tokens.get("refresh_token"):
            driver = "QuarkOpen"
            addition = {
                "root_folder_id": "0",
                "api_url_address": "https://open-api-drive.quark.cn",
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "app_id": AGENT_CLIENT_ID,
                "sign_key": SIGN_KEY,
            }
        else:
            raise QuarkCliError("还没有可用的夸克登录凭据：请先完成账号登录或填入授权码")

        auth = base64.b64encode(f"{cfg.openlist_admin_username or 'admin'}:{cfg.openlist_admin_password}".encode()).decode()
        headers = {"Content-Type": "application/json", "Authorization": "Basic " + auth}

        def ol_request(path: str, body: dict[str, Any] | None, method: str = "POST") -> dict[str, Any]:
            request = urllib.request.Request(
                f"{cfg.openlist_base}{path}",
                data=json.dumps(body).encode() if body is not None else None,
                method=method, headers=headers,
            )
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as resp:
                    value = json.loads(resp.read().decode())
            except (OSError, ValueError) as exc:
                raise QuarkCliError(f"OpenList 同步请求失败（{type(exc).__name__}）") from exc
            if not isinstance(value, dict):
                raise QuarkCliError("OpenList 同步返回无效响应")
            return value

        listed = ol_request("/api/admin/storage/list?page=1&per_page=100", None, method="GET")
        existing = next(
            (row for row in ((listed.get("data") or {}).get("content") or [])
             if str(row.get("mount_path")) == "/quark"),
            None,
        )
        if existing:
            existing["driver"] = driver
            existing["addition"] = json.dumps(addition, ensure_ascii=False)
            existing["disabled"] = False
            existing["status"] = "work"
            result = ol_request("/api/admin/storage/update", existing)
        else:
            body = {"mount_path": "/quark", "driver": driver, "cache_expiration": 30,
                    "status": "work", "addition": json.dumps(addition, ensure_ascii=False),
                    "order": 0, "disabled": False}
            result = ol_request("/api/admin/storage/create", body)
        if int(result.get("code") or 0) != 0:
            raise QuarkCliError(str(result.get("message") or "OpenList 同步失败"))
        return {"ok": True, "driver": driver, "message": f"OpenList 已切换到 {driver} 驱动"}

    # ------------------------------------------------------------- job facade

    def submit_fetch_job(self, *, owner: dict[str, Any], url: str, title: str) -> dict[str, Any]:
        owner_id = str(owner.get("id") or "")
        # Same owner + same share already queued/running -> return that job
        # instead of starting a second pipeline. Concurrent fetches would
        # saveas the share twice (duplicating the folder in the drive) and
        # race writing the same output files.
        url_key = hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:16]
        action_key = f"quark-fetch:{owner_id}:{url_key}"
        result = self.jobs.submission.submit(
            JobSubmission(
                job_type=self.job_type,
                title=f"网盘取回：{title[:70]}",
                actor=JobActor(user_id=owner_id),
                message="已加入后台任务，正在转存分享内容到网盘。",
                payload={"url": url, "title": title[:240], "owner_id": owner_id},
                idempotency_key=action_key,
                percent=2,
            ),
            dedupe=DedupePolicy(
                match=lambda job: job.get("type") == self.job_type
                and str(job.get("action_key") or "") == action_key,
            ),
        )
        return result.job

    def run_fetch_job(self, job_id: str) -> None:
        claim = self.jobs.execution.claim(job_id, self.job_type, initial={"percent": 6})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        context = self.jobs.execution.execution_context(job_id, token)
        raw_payload = claim.job.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        try:
            context.checkpoint()
            url = str(payload.get("url") or "")
            from .fetch_intake import normalize_fetch_title

            title = str(payload.get("title") or "quark")
            safe_title = self.capabilities.safe_segment(normalize_fetch_title(title)) or "quark-fetch"
            # 落点必须是本进程可达且在媒体扫描范围内的路径(媒体根 host_path):
            # download_root 是下载器视角, 本容器未挂载时文件会写进容器可写层
            # 并随重建丢失(2026-10-12 网盘取回 108 文件丢失实证)。直接落媒体
            # 根下, 不套 quark/ 二级目录(理由同 run_netdisk_fetch_job)。
            fetch_root = getattr(self.capabilities, "fetch_output_root", None)
            base = str(fetch_root() if callable(fetch_root) else self.capabilities.download_root()).rstrip("/")
            ensure_output_directory(Path(base), self._fetch_directory)
            output_dir = f"{base}/{safe_title}"
            lock = netdisk_output_lock(self.repository, output_dir)
            try:
                lock.__enter__()
            except TimeoutError as exc:
                raise QuarkCliError("该作品目录已有取回任务正在写入，请等待完成后再试") from exc
            try:
                self.jobs.execution.progress(job_id, token=token, percent=25, message="正在转存分享内容到网盘...")
                # A WebDAV retrieval of a whole season can outrun the 30-minute
                # recover_stale_background_jobs threshold; without progress writes
                # the job looks like a dead thread, gets re-queued, and a second
                # pipeline re-downloads on top of the first. Touching updated_at
                # keeps recovery away and gives the user a live elapsed timer.
                fetching_since = time.time()
                stop_touch = threading.Event()

                def touch_progress() -> None:
                    while not stop_touch.wait(60):
                        elapsed = int((time.time() - fetching_since) / 60)
                        self.jobs.execution.progress(job_id, token=token, percent=25, message=f"正在转存分享内容到网盘...（已取回 {elapsed} 分钟）")

                toucher = threading.Thread(target=touch_progress, daemon=True, name=f"quark-touch-{job_id[-8:]}")
                toucher.start()
                receipts: dict[str, list[int]] = {}
                try:
                    result = self.fetch_share_to_dir(url, output_dir, stop=context, receipts=receipts)
                finally:
                    stop_touch.set()
                    toucher.join(timeout=2)
                context.checkpoint()
                locations = self._finish_local_fetch(
                    base, output_dir, result, context.checkpoint, receipts, directory=self._fetch_directory,
                )
                downloaded = int(result.get("files_downloaded") or 0)
                remaining = int(result.get("files_remaining") or result.get("large_files_in_drive") or 0)
                if downloaded:
                    note = f"已从服务器取回 {downloaded} 个视频（大小校验通过）到 {locations}；" if remaining else f"已从服务器取回 {downloaded} 个视频（大小校验通过）到 {locations}。"
                else:
                    note = ""
                if result.get("webdav_files"):
                    tail = f"另有 {remaining} 个视频未取回，请在夸克App内处理。" if remaining else "视频已全部取回到服务器。"
                else:
                    tail = (
                        f"{remaining} 个大文件超出开放接口 50MB/文件 的取回上限，请在夸克App内高速下载或在线播放。"
                        if remaining
                        else "分享中未发现需要额外处理的大文件。"
                    )
                self.jobs.execution.complete(
                    job_id,
                    token=token,
                    message=f"已转存到夸克网盘。{note}{tail}",
                    result={"message": f"网盘转存完成，服务器取回 {downloaded} 个文件", **result},
                )
            finally:
                lock.__exit__(None, None, None)
        except ExecutionCanceled:
            self.jobs.execution.finish_canceled(job_id, token=token)
        except ExecutionLost:
            return
        except IncompleteDownloadError as exc:
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.warning("quark fetch job incomplete job_id=%s: %s", job_id, exc)
            self.jobs.execution.fail(
                job_id, token=token, error=str(exc)[:200],
                message=(
                    f"网盘取回未完成：{str(exc)[:120]}。已完成的文件已保留，"
                    "未完成的文件保存为 .part，重新提交取回会从断点续传。"
                ),
            )
        except QuarkCliError as exc:
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.warning("quark fetch job failed job_id=%s: %s", job_id, exc)
            self.jobs.execution.fail(job_id, token=token, error=str(exc)[:200], message=str(exc)[:200])
        except Exception as exc:
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            LOG.exception("quark fetch job failed job_id=%s", job_id)
            self.jobs.execution.fail(job_id, token=token, error=str(exc)[:200], message="网盘取回失败，请检查分享链接是否有效。")
