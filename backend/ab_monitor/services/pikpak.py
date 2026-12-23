"""PikPak offline-download integration (admin-bound, proxy-only).

管理员在设置页绑定自己的 PikPak 账号后, worker 周期扫描 qB: 羁押很久且
本地零速拉不动的 BT 任务自动提交到 PikPak 离线下载(磁力链接), 由云端拉齐
资源; 本地 qB 任务不受任何影响(不暂停/不删除/不改 Tracker)。所有 PikPak
API 流量固定走 outbound_proxy 配置的应用代理(purpose=pikpak), 未启用
代理时直接报错, 绝不静默直连。
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from ..capabilities.netdisk import NetdiskResponse, PikPakRuntime
from ..domain.pikpak_failures import REASONS, failure_counts, item_failure, reason_code, safe_summary
from ..i18n import DEFAULT_LOCALE, t
from ..jobs import DedupePolicy, JobActor, JobSubmission, resolve_job_capabilities
from ..jobs.execution import ExecutionCanceled, ExecutionLost, JobExecutionContext, StopSignal, check_stop
from ..jobs.ports import DomainJobCapabilities
from ..persistence.locks import ProcessFileRLock
from .netdisk_files import NetdiskFile, check_flattened_names
from .netdisk_locks import netdisk_output_lock
from .pikpak_cleanup import queue_cleanup, retain_out_of_scope, run_cleanup
from .pikpak_drive import account_storage, inventory
from .pikpak_retry import REQUESTS, apply_retries, pending_retries, request_retry, retry_id
from .pikpak_transfers import RetrievalOwner, occupies_window, queue_one_transfer, recovery_candidate
from .pikpak_verification import (
    KeepOriginal,
    content_gcid,
    drive_id,
    in_rolling_window,
    matches_source,
    normalized_hash,
    saved_videos,
    verified_source,
)

LOG = logging.getLogger("ab_monitor.pikpak")

USER_API = "https://user.mypikpak.net/v1"
DRIVE_API = "https://api-drive.mypikpak.com/drive/v1"
# 救种默认规则: 15 天未完成且本地零速的 BT 任务才移交云端。
DEFAULT_STALLED_HOURS = 24.0 * 15
# Android 客户端身份与签名参数, 与 OpenList/Alist 社区驱动一致 (2026-10 从
# OpenList drivers/pikpak 核对): 旧版 client_id 已废弃, 登录必须先取
# captcha token (盐链迭代 md5), UA 必须带设备签名。
CLIENT_ID = os.environ.get("ANIPLAYER_PIKPAK_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("ANIPLAYER_PIKPAK_CLIENT_SECRET", "")
CLIENT_VERSION = "1.53.2"
PACKAGE_NAME = "com.pikcloud.pikpak"
SDK_VERSION = "2.0.6.206003"
APP_NAME = "pikpak"
CAPTCHA_SALTS = tuple(filter(None, os.environ.get("ANIPLAYER_PIKPAK_CAPTCHA_SALTS", "").splitlines()))
CAPTCHA_REDIRECT_URI = "xlaccsdk01://xbase.cloud/callback?state=harbor"
PROXY_REQUIRED_HINT = "PikPak 需要走代理：请先在「设置 → 代理与网络」启用应用代理后再试"

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 20
TOKEN_EARLY_REFRESH_SECONDS = 60
_REQUEST_CONTEXT: ContextVar[JobExecutionContext | None] = ContextVar("pikpak_execution", default=None)


def _request_checkpoint() -> None:
    context = _REQUEST_CONTEXT.get()
    if context is not None:
        context.checkpoint()

TERMINAL_PHASES = {"complete", "exists", "failed", "retrieved"}
# A submitted task that exhausts the retry cap can still be a transient or
# protocol-side failure; let it re-enter candidacy after a cooldown instead of
# waiting out the 30-day terminal retention.
FAILED_RETRY_SECONDS = 6 * 60 * 60
TRACKED_ITEM_CAP = 200
TERMINAL_RETENTION_SECONDS = 30 * 24 * 60 * 60
# 羁押判定与 stalled 调度器同源: stalledDL/metaDL 且零速, 活动锚点超时。
YIELDABLE_STATES = {"stalledDL", "metaDL"}
_TORRENT_HASH = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
# 取回任务与 5 分钟 offload 循环并发写同一状态表: 循环周期开始时读取的
# 快照可能在取回任务标记 retrieved 之后才落库, 把最新取回结果覆盖回 complete,
# 下一轮又提交一次取回。落库前从当前状态合并这些字段。
RETRIEVAL_STATE_FIELDS = (
    "retrieve",
    "retrieve_job_id",
    "retrieve_attempts",
    "retrieve_error",
    "retrieve_error_code",
    "retrieve_bytes",
    "retrieve_total",
    "retrieve_progress",
    "retrieve_speed",
    "retrieve_eta",
    "retrieve_failed",
    "retrieve_deferred",
    "output_dir",
    "retrieved_at",
    "truncated",
    "verified_sources",
    "account_ref",
    "recovery_attempted",
    "cleanup",
    "cleanup_after",
    "cleanup_intent",
    "cleanup_attempts",
    "cleanup_reason",
    "cleanup_job_id",
    "cleanup_done",
    "cleanup_total",
)


class PikPakError(Exception):
    """Business-level failure with a user-facing message (no tokens/URLs)."""


class PikPakFileAbsent(PikPakError):
    """A specific file lookup returned an explicit not-found response."""


class PikPakQuotaExceeded(PikPakError):
    """Daily PikPak traffic budget exhausted; retried automatically next day."""


class _SubmissionDeferred(Exception):
    """The inventory was selected under a different account or policy."""


class PikPakDuplicateTask(Exception):
    """PikPak already has an offline task for this magnet."""


@dataclass(frozen=True)
class PikPakSettings:
    enabled: bool = False
    username: str = ""
    password: str = ""
    refresh_token: str = ""
    device_id: str = ""
    stalled_hours: float = 24.0
    daily_traffic_gb: float = 0.0
    rolling_enabled: bool = True
    rolling_epoch: str = "initial"
    account_epoch: str = ""

    @property
    def binding(self) -> tuple[str, str, str]:
        return self.username, self.refresh_token, self.device_id

    def permits_submission(self, selected: PikPakSettings) -> bool:
        # Refresh credentials rotate in place. Account switches and rolling
        # policy changes are fenced by their own generation identifiers.
        return (self.enabled and self.bound and self.username == selected.username
                and self.account_epoch == selected.account_epoch
                and self.rolling_enabled == selected.rolling_enabled
                and self.rolling_epoch == selected.rolling_epoch
                and self.stalled_hours == selected.stalled_hours
                and self.daily_traffic_gb == selected.daily_traffic_gb)

    @property
    def bound(self) -> bool:
        return bool(self.refresh_token or (self.username and self.password))


class PikPakService:
    """PikPak account client + stalled-torrent offload scheduler."""

    namespace = "pikpak_offload"
    state_key = "state"
    STATE_VERSION = 1
    COMPLETE_PROGRESS = 0.999999
    submit_per_cycle = 2
    poll_per_cycle = 8
    submit_attempts_cap = 3
    poll_error_cap = 3

    def __init__(self, runtime: PikPakRuntime, *, clock: Callable[[], float] = time.time):
        self.runtime = runtime
        self.capabilities = runtime.pikpak
        self._fetch_directory = getattr(self.capabilities, "fetch_directory", None)
        self._jobs: DomainJobCapabilities | None = None
        self.repository = runtime.repository
        self.clock = clock
        self._access_token = ""
        self._access_token_expires = 0.0
        self._user_id = ""
        self._captcha_token = ""
        self._captcha_inflight = False
        self._traffic_buffer = 0.0
        self._username = ""
        self._password = ""
        db_path = getattr(self.repository, "path", None)
        self._state_lock = (ProcessFileRLock(Path(db_path).with_name("pikpak-state.lock"))
                            if db_path else threading.RLock())
        self._traffic_lock = (ProcessFileRLock(Path(db_path).with_name("pikpak-traffic.lock"))
                              if db_path else threading.RLock())
        self._token_lock = (ProcessFileRLock(Path(db_path).with_name("pikpak-account.lock"), timeout=75.0)
                            if db_path else threading.RLock())
        self._token_binding: tuple[str, str, str] | None = None

    # ------------------------------------------------------------- settings

    def settings(self) -> PikPakSettings:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        if not isinstance(services, dict):
            services = {}
        try:
            hours = float(services.get("pikpak_stalled_hours", DEFAULT_STALLED_HOURS))
        except (TypeError, ValueError):
            hours = 24.0
        hours = max(1.0, min(24.0 * 30.0, hours))
        try:
            quota_gb = float(services.get("pikpak_daily_traffic_gb", 0.0))
        except (TypeError, ValueError):
            quota_gb = 0.0
        if quota_gb < 0:
            quota_gb = 0.0
        return PikPakSettings(
            enabled=bool(services.get("pikpak_enabled", False)),
            username=str(services.get("pikpak_username") or ""),
            password=str(services.get("pikpak_password") or ""),
            refresh_token=str(services.get("pikpak_refresh_token") or ""),
            device_id=str(services.get("pikpak_device_id") or ""),
            stalled_hours=hours,
            daily_traffic_gb=quota_gb,
            rolling_enabled=services.get("pikpak_rolling_enabled", True) is True,
            rolling_epoch=str(services.get("pikpak_rolling_epoch", "initial") or ""),
            account_epoch=str(services.get("pikpak_account_epoch") or ""),
        )

    @property
    def timeout_seconds(self) -> float:
        return self.settings().stalled_hours * 60.0 * 60.0

    def _persist_services(self, values: dict[str, Any]) -> None:
        context = _REQUEST_CONTEXT.get()
        if context is not None:
            context.commit(lambda: self.capabilities.configuration.patch_services(values))
        else:
            self.capabilities.configuration.patch_services(values)

    def _proxy_ready(self) -> bool:
        try:
            return bool(self.capabilities.proxy_ready())
        except Exception:
            return False

    def _require_proxy(self) -> None:
        if not self._proxy_ready():
            raise PikPakError(PROXY_REQUIRED_HINT)

    def _clear_offload_state(self) -> None:
        """Drop tracked cloud tasks and traffic when the bound account changes."""

        delete = getattr(self.repository, "delete_cache_entry", None)
        with self._state_lock:
            for key in (self.state_key, "last", self.traffic_key, REQUESTS):
                if callable(delete):
                    try:
                        delete(self.namespace, key)
                    except Exception:
                        LOG.warning("pikpak state cleanup failed key=%s", key, exc_info=True)
            self._traffic_buffer = 0.0

    def _device_id(self, username: str = "", password: str = "") -> str:
        cfg = self.settings()
        if cfg.device_id:
            return cfg.device_id
        # 上游语义(OpenList drivers/pikpak): DeviceID = md5(username+password),
        # 与账号绑定——风控把设备与登录账号视为一体。随机设备 ID 每次都被
        # 判为新设备, 是 4002/4126 风控拒绝的诱因之一。
        if username and password:
            return hashlib.md5(f"{username}{password}".encode()).hexdigest()
        device_id = secrets.token_hex(16)
        self._persist_services({"pikpak_device_id": device_id})
        return device_id

    # ---------------------------------------------------------------- traffic

    traffic_key = "traffic"
    _TRAFFIC_FLUSH_BYTES = 8 * 1024 * 1024

    def _today(self) -> str:
        return self.capabilities.today()

    def _traffic_persisted(self) -> float:
        """Bytes already persisted for today; stale entries count as zero."""
        entry = self.repository.get_cache_entry(self.namespace, self.traffic_key)
        value = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(value, dict) or str(value.get("date") or "") != self._today():
            return 0.0
        try:
            return max(0.0, float(value.get("bytes") or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _traffic_used(self) -> float:
        return self._traffic_persisted() + self._traffic_buffer

    def _quota_limit_bytes(self) -> float:
        gb = self.settings().daily_traffic_gb
        return 0.0 if gb <= 0 else gb * (1024 ** 3)

    def quota_remaining(self) -> float | None:
        """None = unlimited; otherwise bytes left in today's PikPak budget."""
        limit = self._quota_limit_bytes()
        if limit <= 0:
            return None
        return max(0.0, limit - self._traffic_used())

    def _record_traffic(self, byte_count: int, *, force: bool = False) -> None:
        if byte_count <= 0:
            if force:
                self._flush_traffic()
            return
        with self._traffic_lock:
            self._traffic_buffer += float(byte_count)
            if force or self._traffic_buffer >= self._TRAFFIC_FLUSH_BYTES:
                self._flush_traffic()

    def _flush_traffic(self) -> None:
        with self._traffic_lock:
            if self._traffic_buffer <= 0:
                return
            today = self._today()
            entry = self.repository.get_cache_entry(self.namespace, self.traffic_key)
            value = entry.get("value") if isinstance(entry, dict) else {}
            base = 0.0
            if isinstance(value, dict) and str(value.get("date") or "") == today:
                try:
                    base = max(0.0, float(value.get("bytes") or 0.0))
                except (TypeError, ValueError):
                    base = 0.0
            self.repository.set_cache(
                self.namespace,
                self.traffic_key,
                {"date": today, "bytes": base + self._traffic_buffer},
                ts=float(self.clock()),
            )
            self._traffic_buffer = 0.0

    # -------------------------------------------------------------- transport

    def _open(self, request: urllib.request.Request, timeout: float) -> NetdiskResponse:
        _request_checkpoint()
        return self.capabilities.open_response(request, timeout)

    def _request(
        self,
        method: str,
        url: str,
        *,
        payload: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        auth: bool = False,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        user_agent: str | None = None,
        captcha_in_body: bool = False,
        _captcha_retry: bool = True,
        preflight: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _request_checkpoint()
        self._require_proxy()
        remaining = self.quota_remaining()
        if remaining is not None and remaining <= 0:
            raise PikPakQuotaExceeded("PikPak 今日流量限额已用完，明天自动恢复；如需继续可调大限额或改为不限")
        headers = {
            "Accept": "application/json",
            "User-Agent": self._user_agent() if user_agent is None else user_agent,
            "x-device-id": self._device_id(self._username or "", self._password or ""),
            "x-client-id": CLIENT_ID,
        }
        if auth:
            headers["Authorization"] = f"Bearer {self._ensure_access_token()}"
        if self._captcha_token:
            headers["x-captcha-token"] = self._captcha_token
        if captcha_in_body:
            # signin 的 captcha_token 走 body; 动态注入让 captcha 重试自动携带新 token。
            payload = {**(payload or {}), "captcha_token": self._captcha_token}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode() if payload is not None else None
        query = ("?" + urllib.parse.urlencode(params)) if params else ""
        request = urllib.request.Request(
            url + query,
            data=body_bytes,
            method=method,
            headers=headers,
        )
        if preflight is not None:
            preflight()
        try:
            response = self._open(request, timeout)
        except urllib.error.HTTPError as exc:
            body: dict[str, Any] = {}
            try:
                _request_checkpoint()
                raw = exc.read(64 * 1024)
                _request_checkpoint()
                self._record_traffic(len(raw) + len(body_bytes or b""), force=True)
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    body = parsed
            except (OSError, ValueError):
                _request_checkpoint()
                body = {}
            finally:
                exc.close()
            _request_checkpoint()
            if _captcha_retry and self._captcha_required(exc.code, body):
                # captcha token 与具体操作绑定: 登录用 /v1/auth/signin,
                # 离线创建必须用 POST:/drive/v1/files, 否则返回错误码 9。
                action = f"{method}:{urllib.parse.urlparse(url).path}"
                if self._init_captcha_token(action=action):
                    return self._request(
                        method,
                        url,
                        payload=payload,
                        params=params,
                        auth=auth,
                        timeout=timeout,
                        user_agent=user_agent,
                        captcha_in_body=captcha_in_body,
                        _captcha_retry=False,
                        preflight=preflight,
                    )
                raise PikPakError("PikPak 要求人机验证，暂时无法完成该操作，请稍后重试") from None
            if exc.code in (404, 410) and method == "GET" and url.startswith(DRIVE_API + "/files/"):
                raise PikPakFileAbsent(REASONS["missing_source"]) from None
            raise PikPakError(self._auth_or_request_error(exc.code, body)) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            _request_checkpoint()
            raise PikPakError(REASONS[reason_code(exc)]) from None
        try:
            with response:
                _request_checkpoint()
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                _request_checkpoint()
            self._record_traffic(len(raw) + len(body_bytes or b""), force=True)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise PikPakError("PikPak 响应内容超过安全大小限制")
            parsed = json.loads(raw) if raw else {}
        except (PikPakError, InterruptedError):
            raise
        except (OSError, ValueError) as exc:
            _request_checkpoint()
            code = reason_code(exc)
            raise PikPakError(REASONS["unavailable" if code == "unknown" else code]) from None
        result = parsed if isinstance(parsed, dict) else {}
        if result.get("error") or str(result.get("error_code") or "0") != "0":
            raise PikPakError(self._auth_or_request_error(400, result))
        return result

    @staticmethod
    def _captcha_required(status: int, body: dict[str, Any]) -> bool:
        if str(body.get("error_code") or "") in {"4001", "4111", "4112", "16", "9"}:
            return True
        description = str(body.get("error_description") or body.get("error") or "").lower()
        return "captcha" in description or (status == 429 and "verification" in description)

    def _captcha_sign(self, device_id: str) -> tuple[str, str]:
        """PikPak 设备签名: 时间戳毫秒 + 五元组拼接后对盐链迭代 md5。

        与 OpenList/Alist 的 GetCaptchaSign 一致 (sign = "1." + md5^N)。
        """
        timestamp = str(int(self.clock() * 1000))
        value = f"{CLIENT_ID}{CLIENT_VERSION}{PACKAGE_NAME}{device_id}{timestamp}"
        for salt in CAPTCHA_SALTS:
            value = hashlib.md5((value + salt).encode()).hexdigest()
        return timestamp, "1." + value

    def _user_agent(self) -> str:
        """ANDROID 客户端 UA, 带设备签名 (div101.<id><md5(sha1(...))>)。"""
        device_id = self._device_id()
        sign_base = f"{device_id}{PACKAGE_NAME}1appkey"
        sha = hashlib.sha1(sign_base.encode()).hexdigest()
        md5_of_sha = hashlib.md5(sha.encode()).hexdigest()
        device_sign = f"div101.{device_id}{md5_of_sha}"
        parts = (
            f"ANDROID-{APP_NAME}/{CLIENT_VERSION}",
            "protocolVersion/200",
            "accesstype/",
            f"clientid/{CLIENT_ID}",
            f"clientversion/{CLIENT_VERSION}",
            "action_type/",
            "networktype/WIFI",
            "sessionid/",
            f"deviceid/{device_id}",
            "providername/NONE",
            f"devicesign/{device_sign}",
            "refresh_token/",
            f"sdkversion/{SDK_VERSION}",
            f"datetime/{int(self.clock() * 1000)}",
            "usrno/",
            f"appname/android-{APP_NAME}",
            "session_origin/",
            "grant_type/",
            "appid/",
            "clientip/",
            "devicename/Xiaomi_M2004j7ac",
            "osversion/13",
            "platformversion/10",
            "accessmode/",
            "devicemodel/M2004J7AC",
        )
        return " ".join(parts)

    def _init_captcha_token(self, *, username: str = "", action: str = "POST:/v1/auth/signin") -> bool:
        _request_checkpoint()
        if self._captcha_inflight:
            # init 自身触发的 captcha 要求绝不能递归重取。
            return False
        self._captcha_inflight = True
        try:
            return self._init_captcha_token_unlocked(username=username, action=action)
        finally:
            self._captcha_inflight = False

    def _init_captcha_token_unlocked(self, *, username: str = "",
                                     action: str = "POST:/v1/auth/signin") -> bool:
        device_id = self._device_id(self._username or "", self._password or "")
        timestamp, sign = self._captcha_sign(device_id)
        meta: dict[str, Any] = {
            "client_version": CLIENT_VERSION,
            "package_name": PACKAGE_NAME,
            "captcha_sign": sign,
            "timestamp": timestamp,
            "user_id": self._user_id,
        }
        if username:
            # 登录场景 OpenList 传邮箱/手机号, 服务端按此维度风控。
            meta["email"] = username
        try:
            payload = self._request(
                "POST",
                f"{USER_API}/shield/captcha/init",
                payload={
                    "action": action,
                    "captcha_token": self._captcha_token,
                    "client_id": CLIENT_ID,
                    "device_id": device_id,
                    "meta": meta,
                    "redirect_uri": CAPTCHA_REDIRECT_URI,
                },
                params={"client_id": CLIENT_ID},
                timeout=15,
                _captcha_retry=False,
            )
        except PikPakQuotaExceeded:
            # 配额用尽必须如实上报, 不能被伪装成「要求人机验证」。
            raise
        except PikPakError:
            return False
        token = str(payload.get("captcha_token") or "")
        url_hint = str(payload.get("url") or "")
        self._captcha_url_hint = url_hint if url_hint and not token else ""
        if not token or url_hint:
            # 服务端返回 TCaptcha 人机验证页(url 指向 txCaptcha.html)或空
            # token: 用户需在浏览器完成滑块后重试。把 url 带进错误信息。
            hint = f" 可在浏览器打开此链接完成验证: {url_hint}" if url_hint else ""
            raise PikPakError("PikPak 风控要求人机验证。" + hint) from None
        self._captcha_token = token
        return True

    @staticmethod
    def _auth_or_request_error(status: int, body: dict[str, Any]) -> str:
        description = str(body.get("error_description") or body.get("error") or "").casefold()
        if status == 400 and (str(body.get("error_code")) == "6" or re.search(r"\b(?:task|already)[ _-]+exists\b", description)):
            return "该任务已存在于 PikPak 离线列表"
        return REASONS[reason_code(body, status=status)]

    # ----------------------------------------------------------------- tokens

    def _apply_token(self, payload: dict[str, Any]) -> None:
        _request_checkpoint()
        access = str(payload.get("access_token") or "")
        if not access:
            raise PikPakError("PikPak 登录未返回访问令牌")
        try:
            expires = float(payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires = 3600.0
        self._access_token = access
        self._access_token_expires = float(self.clock()) + max(60.0, expires)
        user_id = str(payload.get("sub") or "")
        self._user_id = user_id
        refresh = str(payload.get("refresh_token") or "")
        if refresh and refresh != self.settings().refresh_token:
            # PikPak rotates refresh tokens; persist each rotation so the
            # binding survives worker restarts and web/worker concurrency.
            self._persist_services({"pikpak_refresh_token": refresh})
        self._token_binding = self.settings().binding

    def _signin(self, username: str, password: str) -> dict[str, Any]:
        if not self._captcha_token and not self._init_captcha_token(username=username):
            hint = getattr(self, "_captcha_url_hint", "")
            detail = f"，请在浏览器打开此链接完成人机验证: {hint}" if hint else "，请稍后重试"
            raise PikPakError("PikPak 要求人机验证" + detail) from None
        return self._request(
            "POST",
            f"{USER_API}/auth/signin",
            payload={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "username": username,
                "password": password,
            },
            params={"client_id": CLIENT_ID},
            captcha_in_body=True,
        )

    def _refresh(self, refresh_token: str) -> dict[str, Any]:
        # refresh 端点要求空 User-Agent (OpenList 同款), 否则网关 502。
        return self._request(
            "POST",
            f"{USER_API}/auth/token",
            payload={
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            params={"client_id": CLIENT_ID},
            user_agent="",
        )

    def _ensure_access_token(self) -> str:
        # Serialize refreshes: PikPak rotates refresh tokens, so two concurrent
        # 401 recoveries using the same old token can invalidate each other.
        with self._token_lock:
            return self._ensure_access_token_locked()

    def _ensure_access_token_locked(self) -> str:
        _request_checkpoint()
        cfg = self.settings()
        if self._token_binding is not None and self._token_binding != cfg.binding:
            self._access_token = self._user_id = self._captcha_token = ""
            self._token_binding = None
        if self._access_token and float(self.clock()) < self._access_token_expires - TOKEN_EARLY_REFRESH_SECONDS:
            return self._access_token
        if cfg.refresh_token:
            try:
                renewed = self._refresh(cfg.refresh_token)
                current = self.settings()
                if current.username != cfg.username or current.refresh_token != cfg.refresh_token:
                    raise PikPakError(REASONS["stopped"])
                self._apply_token(renewed)
                return self._access_token
            except PikPakError as exc:
                _request_checkpoint()
                if reason_code(exc) not in {"auth", "credentials", "rejected"}:
                    raise
                if not (cfg.username and cfg.password):
                    raise PikPakError(REASONS["auth"]) from exc
                LOG.warning("pikpak token refresh failed, retrying with stored credentials: %s", exc)
        elif not (cfg.username and cfg.password):
            raise PikPakError("PikPak 尚未绑定，请先在设置页绑定账号")
        signed_in = self._signin(cfg.username, cfg.password)
        if self.settings().username != cfg.username or self.settings().refresh_token != cfg.refresh_token:
            raise PikPakError(REASONS["stopped"])
        self._apply_token(signed_in)
        return self._access_token

    # ------------------------------------------------------------- account api

    def bind(self, username: str, password: str, refresh_token: str = "") -> dict[str, Any]:
        with self._token_lock:
            return self._bind_locked(username, password, refresh_token)

    def _bind_locked(self, username: str, password: str, refresh_token: str) -> dict[str, Any]:
        username = str(username or "").strip()
        password = str(password or "")
        refresh_token = str(refresh_token or "").strip()
        if refresh_token:
            return self._bind_refresh_token(refresh_token, username=username, password=password)
        if not username or not password:
            raise PikPakError("请填写 PikPak 账号和密码，或粘贴 refresh_token 绑定")
        self._require_proxy()
        previous = self.settings()
        self._username, self._password = username, password
        device_id = self._device_id(username, password)
        payload = self._signin(username, password)
        refresh = str(payload.get("refresh_token") or "")
        if previous.bound and (previous.username != username or self._changed_subject(payload)):
            # 换号后旧账号的云端任务/文件 ID 对新令牌无效, 继续轮询只会失败。
            self._clear_offload_state()
        self._persist_services(
            {
                "pikpak_username": username,
                "pikpak_password": password,
                "pikpak_refresh_token": refresh,
                "pikpak_device_id": device_id,
                "pikpak_account_epoch": secrets.token_hex(16),
            }
        )
        self._apply_token(payload)
        display = ""
        try:
            display = str(self.about().get("username") or "")
        except PikPakError as exc:
            LOG.info("pikpak about after bind failed (non-fatal): %s", exc)
        return {"ok": True, "message": "PikPak 账号绑定成功", "username": display or username}

    def _changed_subject(self, payload: Mapping[str, Any]) -> bool:
        candidate = str(payload.get("sub") or "")
        return bool(self._user_id and self._user_id != candidate)

    def _bind_refresh_token(self, refresh_token: str, *, username: str = "", password: str = "") -> dict[str, Any]:
        """令牌直连绑定: 账号密码登录被 PikPak 风控(4126/4002 人机验证)拦下时,
        用官方客户端派生的 refresh_token 直接换取 access_token, 绕开 signin 链路。"""
        self._require_proxy()
        previous = self.settings()
        try:
            payload = self._refresh(refresh_token)
        except PikPakError as exc:
            if "账号或密码" in str(exc):
                # token 端点的 invalid_grant 会被共用映射成「账号或密码错误」, 对令牌绑定要改口。
                raise PikPakError("refresh_token 无效或已过期，请重新获取后再试") from None
            raise PikPakError(f"refresh_token 绑定失败：{exc}") from None
        # A refresh token can belong to a different user even when the form
        # leaves username empty. Never retain a fallback password from a prior account.
        changed = previous.bound and (
            self._changed_subject(payload) or previous.username != username
            or (not self._user_id and previous.refresh_token != refresh_token)
        )
        if changed:
            self._clear_offload_state()
        stored = {"pikpak_refresh_token": str(payload.get("refresh_token") or refresh_token),
                  "pikpak_account_epoch": secrets.token_hex(16)}
        if username or previous.username:
            stored["pikpak_username"] = username
        if password or previous.password:
            stored["pikpak_password"] = password
        self._persist_services(stored)
        self._username, self._password = username, password
        self._apply_token(payload)
        self._captcha_token = ""
        display = ""
        try:
            display = str(self.about().get("username") or "")
        except PikPakError as exc:
            LOG.info("pikpak about after token bind failed (non-fatal): %s", exc)
        label = display or username or "（refresh_token）"
        return {"ok": True, "message": "PikPak 令牌绑定成功", "username": label}

    def unbind(self) -> dict[str, Any]:
        with self._token_lock:
            return self._unbind_locked()

    def _unbind_locked(self) -> dict[str, Any]:
        self._persist_services(
            {
                "pikpak_username": "",
                "pikpak_password": "",
                "pikpak_refresh_token": "",
                "pikpak_device_id": "",
                "pikpak_account_epoch": secrets.token_hex(16),
            }
        )
        self._access_token = ""
        self._access_token_expires = 0.0
        self._user_id = ""
        self._token_binding = None
        self._captcha_token = ""
        self._username = ""
        self._password = ""
        self._captcha_url_hint = ""
        self._clear_offload_state()
        return {"ok": True, "message": "PikPak 账号已解绑"}

    def about(self) -> dict[str, Any]:
        """真实 about 响应只有 {expires_at, kind, quota, quotas, user_type};
        用户名直接取登录账号, user_type 透传给设置页展示。"""
        payload = self._request("GET", f"{DRIVE_API}/about", params={"thumbnail_size": "SIZE_SMALL"}, auth=True)
        return {
            "user_id": self._user_id,
            "user_type": str(payload.get("user_type") or ""),
            "storage": account_storage(payload.get("quota")),
            "username": self.settings().username,
        }

    def test(self) -> dict[str, Any]:
        started = time.perf_counter()
        cfg = self.settings()
        if not cfg.bound:
            raise PikPakError("尚未绑定 PikPak 账号，请先填写账号密码并绑定")
        profile = self.about()
        return {
            "ok": True,
            "message": f"PikPak 连接成功，令牌有效（账号 {profile.get('username') or cfg.username}）",
            "username": profile.get("username") or cfg.username,
            "storage": profile.get("storage"),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    # -------------------------------------------------------- offline task api

    def create_offline_task(
        self, magnet: str, *, name: str = "", preflight: Callable[[], None] | None = None,
    ) -> str:
        # PikPak 的 files 创建接口按 proto 解析 url 字段: 必须是 {"url": magnet}
        # 对象。直接传字符串会被拒为 HTTP 400 proto syntax error (真实接口验证)。
        task_name = (name.strip() or self._magnet_name(magnet))[:240]
        try:
            payload = self._request(
                "POST",
                f"{DRIVE_API}/files",
                payload={
                    "kind": "drive#file",
                    "name": task_name,
                    "upload_type": "UPLOAD_TYPE_URL",
                    "url": {"url": magnet},
                    "folder_type": "DOWNLOAD",
                    "parent_id": "",
                },
                auth=True,
                preflight=preflight,
            )
        except PikPakError as exc:
            if "已存在" in str(exc):
                raise PikPakDuplicateTask(str(exc)) from exc
            raise
        raw_task = payload.get("task")
        task = raw_task if isinstance(raw_task, dict) else {}
        task_id = str(task.get("id") or payload.get("id") or "")
        if not task_id:
            raise PikPakError("PikPak 未返回离线任务编号，请稍后重试")
        return task_id

    def task_detail(self, task_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
            raise PikPakError(REASONS["missing_source"])
        payload = self._request(
            "GET",
            f"{DRIVE_API}/tasks/{task_id}",
            params={"thumbnail_size": "SIZE_SMALL"},
            auth=True,
            timeout=15,
        )
        raw_task = payload.get("task")
        task = raw_task if isinstance(raw_task, dict) else payload
        if not isinstance(task, dict):
            task = {}
        try:
            progress = float(task.get("progress") or 0.0)
        except (TypeError, ValueError):
            progress = 0.0
        # 离线任务 progress 是 0-100 尺度 (真实接口验证)。
        percent = max(0.0, min(100.0, progress))
        try:
            size = int(float(task.get("file_size") or 0))
        except (TypeError, ValueError):
            size = 0
        params = task.get("params") if isinstance(task.get("params"), dict) else {}
        origin = (params or {}).get("url") or task.get("url")
        return {
            "id": str(task.get("id") or ""),
            "source_magnet": str(origin) if str(origin).startswith("magnet:") else "",
            "created_time": str(task.get("created_time") or ""),
            "updated_time": str(task.get("updated_time") or ""),
            "phase": str(task.get("phase") or ""),
            "progress": percent,
            "name": str(task.get("name") or ""),
            "size": size,
            "file_id": str(task.get("file_id") or ""),
            "status": REASONS[reason_code(task, stage="cloud")] if task.get("phase") == "PHASE_TYPE_ERROR" else "",
        }

    def _fetch_root(self) -> str:
        root = getattr(self.capabilities, "fetch_output_root", None)
        return str(root() if callable(root) else self.capabilities.download_root()).rstrip("/")

    def _account_ref(self) -> str:
        return hashlib.sha256(self._user_id.encode()).hexdigest() if self._user_id else ""

    def _cleanup_account(self) -> str:
        cfg = self.settings()
        if not (cfg.rolling_enabled and cfg.enabled and cfg.bound):
            raise KeepOriginal("stopped")
        self._ensure_access_token()
        subject = self._account_ref()
        self._check_cleanup_account(subject)
        return subject

    def _check_cleanup_account(self, subject: str) -> None:
        cfg = self.settings()
        if not (cfg.rolling_enabled and cfg.enabled and cfg.bound):
            raise KeepOriginal("stopped")
        if not subject or subject != self._account_ref() or cfg.binding != self._token_binding:
            raise KeepOriginal("auth")
        self._require_proxy()

    def _drive_entry(self, file_id: str) -> dict[str, Any]:
        return self._request("GET", f"{DRIVE_API}/files/{drive_id(file_id)}",
                             params={"thumbnail_size": "SIZE_SMALL"}, auth=True)

    @staticmethod
    def _absent_file(exc: Exception) -> bool:
        return isinstance(exc, PikPakFileAbsent)

    def _release_cloud_video(self, file_id: str, *, preflight: Callable[[], None]) -> None:
        # One ID, never the folder or the trash. The result is confirmed by another lookup.
        with self._token_lock:
            self._request("POST", f"{DRIVE_API}/files:batchDelete", payload={"ids": [drive_id(file_id)]},
                          auth=True, preflight=preflight)

    def run_cleanup_job(self, job_id: str) -> None:
        run_cleanup(self, job_id)

    # -------------------------------------------------------- drive file api

    def _collect_task_files(self, file_id: str) -> list[dict[str, Any]]:
        def page(folder_id: str, token: str) -> dict[str, Any]:
            params = {"parent_id": folder_id, "thumbnail_size": "SIZE_SMALL", "limit": "100"}
            if token:
                params["page_token"] = token
            return self._request("GET", f"{DRIVE_API}/files", params=params, auth=True)

        return inventory(file_id, self._drive_entry(file_id), page)

    def _download_url(self, file_id: str) -> str:
        """Resolve a drive file to a direct (CDN) download URL."""
        payload = self._drive_entry(file_id)
        if payload.get("id") != file_id:
            raise KeepOriginal()

        def _checked(url: str) -> str:
            # 直链来自 PikPak API 响应(第三方数据): 解析结果必须全公网才可
            # 出网(安全审查 2026-11-05 P2; fail-closed)。体积不设硬上限——
            # 媒体取回本身是 GB 级合法场景, 流量配额+expected_size 校验
            # 已是既定控制, 分块落盘无内存放大。
            from ..agents.network import pinned_public_target

            pinned_public_target(url)
            return url

        link = str(payload.get("web_content_link") or "")
        if link:
            return _checked(link)
        raw_medias = payload.get("medias")
        medias = raw_medias if isinstance(raw_medias, list) else []
        for media in medias:
            if isinstance(media, dict) and isinstance(media.get("link"), dict):
                url = str((media.get("link") or {}).get("url") or "")
                if url:
                    return _checked(url)
        raise PikPakError("PikPak 未返回可用的文件下载直链")

    def _download_to_file(
        self, url: str, target: Path, *, expected_size: int = 0, stop: StopSignal | None = None,
        on_progress: Callable[[int], None] | None = None, source_key: str | None = None,
        receipts: dict[str, list[int]] | None = None, digest: str = "",
    ) -> int:
        """Reconnect only when the prefix is owned and the result can be verified."""
        check_stop(stop)
        digest = normalized_hash(digest)

        def verify_content(stream: BinaryIO, size: int) -> None:
            if content_gcid(stream, size, lambda: check_stop(stop)) != digest:
                raise KeepOriginal("integrity")

        transfer = NetdiskFile(
            target, verified_source(source_key or url, digest), expected_size, directory=self._fetch_directory,
            verify_content=verify_content if digest else None,
        )
        completed = transfer.completed_size()
        if completed is None:
            completed = transfer.recover_publication()
        if completed is not None:
            if receipts is not None:
                transfer.collect_completion(receipts)
            return completed
        try:
            for attempt in range(4):
                check_stop(stop)
                offset, etag = transfer.request_range()
                remaining = self.quota_remaining()
                needed = max(0, expected_size - offset) if expected_size > 0 else 0
                if remaining is not None and expected_size > 0 and needed > remaining:
                    raise PikPakQuotaExceeded(f"剩余额度不足以取回 {target.name}（需 {needed / (1024 ** 3):.2f} GB）")
                headers = {"User-Agent": self._user_agent(), "Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                    if etag:
                        headers["If-Range"] = etag
                request = urllib.request.Request(url, headers=headers)
                try:
                    with self._open(request, 90) as response:
                        check_stop(stop)
                        status = int(getattr(response, "status", 200) or 200)
                        response_headers = getattr(response, "headers", {})
                        offset, total = transfer.response_size(status, response_headers, offset, etag)
                        written = offset
                        with transfer.open_part(offset, response_headers) as fh:
                            while True:
                                check_stop(stop)
                                chunk = response.read(1024 * 1024)
                                if not chunk:
                                    if total and written < total:
                                        raise urllib.error.URLError("响应读取失败")
                                    break
                                check_stop(stop)
                                self._record_traffic(len(chunk))
                                limit = self._quota_limit_bytes()
                                if limit > 0 and self._traffic_used() >= limit:
                                    raise PikPakQuotaExceeded("取回过程中今日流量限额用尽，文件已中止，明天自动重试")
                                written += len(chunk)
                                if total and written > total:
                                    raise PikPakError("取回文件超过预期大小")
                                fh.write(chunk)
                                if on_progress is not None:
                                    on_progress(written)
                except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                    check_stop(stop)
                    if isinstance(exc, urllib.error.HTTPError):
                        exc.close()
                        raise
                    resume_at, _ = transfer.request_range()
                    if not resume_at or resume_at <= offset or attempt >= 3:
                        raise
                    continue
                break
            check_stop(stop)
            completed = transfer.publish(total)
            if receipts is not None:
                transfer.collect_completion(receipts)
            return completed
        except BaseException:
            self._record_traffic(0, force=True)
            raise


    # ---------------------------------------------------------- retrieval job

    job_type = "pikpak_retrieve"

    @property
    def jobs(self) -> DomainJobCapabilities:
        """Job domain service (resolved lazily; tests may never touch it)."""
        if self._jobs is None:
            self._jobs = resolve_job_capabilities(self.runtime).pikpak
        return self._jobs

    def submit_retrieve_job(self, *, torrent_hash: str, name: str, task_id: str) -> dict[str, Any]:
        action_key = f"pikpak-retrieve:{torrent_hash}"
        row = self._load_state()["items"].get(torrent_hash) or {}
        result = self.jobs.submission.submit(
            JobSubmission(
                job_type=self.job_type,
                title=t("pikpak.jobs.transfer_title", DEFAULT_LOCALE, name=name[:70]),
                title_key="pikpak.jobs.transfer_title", title_params={"name": name[:70]},
                actor=JobActor.system(),
                message=t("pikpak.jobs.transfer_queued", DEFAULT_LOCALE), message_key="pikpak.jobs.transfer_queued",
                payload={"torrent_hash": torrent_hash, "name": name[:240], "task_id": task_id[:128],
                         "submitted_at": row.get("submitted_at"), "recovery": bool(row.get("retrieve_failed"))},
                idempotency_key=action_key,
                percent=2,
            ),
            dedupe=DedupePolicy(
                match=lambda job: job.get("type") == self.job_type
                and str(job.get("action_key") or "") == action_key,
            ),
        )
        return result.job

    def run_retrieve_job(self, job_id: str) -> None:
        claim = self.jobs.execution.claim(job_id, self.job_type, initial={"percent": 4})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        context = self.jobs.execution.execution_context(job_id, token)
        payload = claim.job.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        torrent_hash = str(payload.get("torrent_hash") or "")
        name = str(payload.get("name") or "pikpak")
        task_id = str(payload.get("task_id") or "")
        binding = _REQUEST_CONTEXT.set(context)
        item: dict[str, Any] = {}
        owner = RetrievalOwner(self, torrent_hash, job_id, task_id, payload.get("submitted_at"))
        try:
            context.checkpoint()
            if "submitted_at" not in payload and torrent_hash:
                # A queued job created before upgrade still needs an exact owner.
                live = self._load_state()["items"].get(torrent_hash) or {}
                if live.get("retrieve_job_id") != job_id:
                    raise KeepOriginal()
                owner = RetrievalOwner(self, torrent_hash, job_id, task_id, live.get("submitted_at"))
            item = owner.current()
            cfg = self.settings()
            if payload.get("recovery") and not (
                cfg.rolling_enabled and in_rolling_window(item, cfg.rolling_epoch)
            ):
                raise KeepOriginal("stopped")
            # 队列标记必须在真正开始取回时切换到 running: 否则任务页一直显示
            # 「等待取回片库」, 且取消后无法区分可重试状态。
            context.commit(lambda: owner.update(
                recovery_attempted=bool(item.get("recovery_attempted") or payload.get("recovery")),
                retrieve="running", retrieve_job_id=job_id, retrieve_error="", retrieve_error_code="",
                retrieve_deferred="", retrieve_failed=False,
            ))
            file_id = str(item.get("file_id") or "")
            if not file_id and task_id:
                file_id = str(self.task_detail(task_id).get("file_id") or "")
            if not file_id:
                raise ValueError("云端任务缺少文件目录标识，无法取回")
            context.checkpoint()
            files = self._collect_task_files(file_id)
            context.checkpoint()
            owner.current()
            if item.get("account_ref") and item["account_ref"] != self._account_ref():
                raise KeepOriginal("auth")
            if not files:
                raise ValueError("云端目录中没有可取回的文件")
            truncated = bool(getattr(files, "truncated", len(files) >= 64))
            total_bytes = sum(max(0, int(file_row.get("size") or 0)) for file_row in files)
            completed_bytes = 0
            progress_sample = {"at": time.monotonic(), "bytes": 0}
            owner.update(
                retrieve_bytes=0,
                retrieve_total=total_bytes,
                retrieve_progress=0.0,
                retrieve_speed=0.0,
                retrieve_eta=0,
            )

            def report_progress(done_current: int) -> None:
                nonlocal completed_bytes
                done = completed_bytes + max(0, int(done_current))
                now = time.monotonic()
                elapsed = now - float(progress_sample["at"])
                if elapsed < 5.0:
                    return
                delta = max(0, done - int(progress_sample["bytes"]))
                speed = delta / elapsed if elapsed > 0 else 0.0
                progress_sample["at"], progress_sample["bytes"] = now, done
                context.commit(lambda: owner.update(
                    retrieve_bytes=done,
                    retrieve_total=total_bytes,
                    retrieve_progress=round(100.0 * done / total_bytes, 1) if total_bytes > 0 else 0.0,
                    retrieve_speed=round(speed, 1),
                    retrieve_eta=int(max(0.0, total_bytes - done) / speed) if speed > 0 else 0,
                ))

            from .fetch_intake import normalize_fetch_title

            check_flattened_names([str(file_row.get("name") or "").strip() for file_row in files])
            safe_name = self.capabilities.safe_segment(normalize_fetch_title(name)) or torrent_hash[:12] or "pikpak"
            # 直落媒体根 <标题>/(与夸克取回一致): 共享二级目录会被扫描器当成
            # 作品条目, 后续取回文件全部上卷挂它下面(quark/ 事故同型)。
            base = self._fetch_root()
            output_dir = f"{base}/{safe_name}"
            try:
                lock = netdisk_output_lock(self.repository, output_dir)
                lock.__enter__()
            except TimeoutError as exc:
                raise PikPakError("该作品目录已有取回任务正在写入，请等待完成后再试") from exc
            try:
                done_files = 0
                stop_touch = threading.Event()

                def progress() -> None:
                    params = {"done": done_files, "total": len(files)}
                    self.jobs.execution.progress(
                        job_id, token=token, percent=min(92, 5 + int(done_files / len(files) * 85)),
                        message=t("pikpak.jobs.transfer_running", DEFAULT_LOCALE, **params),
                        message_key="pikpak.jobs.transfer_running", message_params=params,
                    )

                def touch_progress() -> None:
                    while not stop_touch.wait(60):
                        progress()

                toucher = threading.Thread(target=touch_progress, daemon=True, name=f"pikpak-retrieve-touch-{job_id[-8:]}")
                toucher.start()
                receipts: dict[str, list[int]] = {}
                try:
                    for index, file_row in enumerate(files):
                        context.checkpoint()
                        owner.current()
                        done_files = index
                        progress()
                        downloaded = self._retrieve_one_file(
                            file_row, Path(output_dir), stop=context, on_progress=report_progress, receipts=receipts)
                        completed_bytes += downloaded or int(file_row.get("size") or 0)
                        context.checkpoint()
                finally:
                    stop_touch.set()
                    toucher.join(timeout=2)
                context.checkpoint()
                from .fetch_intake import finish_fetch_intake

                if len(receipts) != len(files):
                    raise ValueError("PikPak 取回文件缺少可验证的完成记录")
                owner.current()
                intake, landed, directories = finish_fetch_intake(
                    base, output_dir, list(receipts), context.checkpoint, receipts=receipts,
                    directory=self._fetch_directory,
                )
                videos = saved_videos(files, receipts, landed)
                cfg = self.settings()
                account_ref = item.get("account_ref", "")
                rolling = (cfg.rolling_enabled and cfg.enabled and cfg.bound
                           and in_rolling_window(item, cfg.rolling_epoch) and account_ref == self._account_ref())
                cleanup = "pending" if rolling and videos and not truncated else "retained"
                actual_output = directories[0] if directories else output_dir
                context.commit(
                    lambda: owner.update(
                        phase="retrieved",
                        error="",
                        file_id=file_id,
                        cleanup=cleanup,
                        verified_sources=videos if cleanup == "pending" else [],
                        account_ref=account_ref,
                        output_dir=actual_output,
                        retrieved_at=float(self.clock()),
                        retrieve="",
                        retrieve_job_id="",
                        retrieve_attempts=0,
                        retrieve_error="",
                        retrieve_error_code="",
                        retrieve_deferred="",
                        retrieve_failed=False,
                        retrieve_bytes=total_bytes,
                        retrieve_total=total_bytes,
                        retrieve_progress=100.0,
                        retrieve_speed=0.0,
                        retrieve_eta=0,
                        truncated=truncated,
                    )
                )
                self._record_traffic(0, force=True)
                key = "pikpak.jobs.transfer_partial" if truncated else "pikpak.jobs.transfer_done"
                self.jobs.execution.complete(
                    job_id, token=token, message=t(key, DEFAULT_LOCALE, count=len(files)),
                    message_key=key, message_params={"count": len(files)},
                    result={
                        "message": "PikPak 取回完成" + ("（部分文件）" if truncated else ""),
                        "files": len(files),
                        "truncated": truncated,
                        "output_dir": actual_output,
                        "output_dirs": directories,
                        "fetch_intake": intake,
                    },
                )
            finally:
                lock.__exit__(None, None, None)
        except ExecutionCanceled:
            # 取消不是错误, 但必须释放 retrieve 队列标记; 否则该 item 会永远
            # 被 _submit_pending_retrievals 排除, 救种任务永久卡在等待取回。
            self.jobs.execution.finish_canceled(
                job_id, token=token, commit=lambda: owner.release(retrieve="", retrieve_job_id="", retrieve_error=""),
            )
        except ExecutionLost:
            return
        except PikPakQuotaExceeded:
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            context.commit(
                lambda: owner.release(
                    retrieve="",
                    retrieve_job_id="",
                    retrieve_deferred=self._today(),
                    retrieve_error="",
                )
            )
            self._record_traffic(0, force=True)
            self.jobs.execution.fail(job_id, token=token, error=REASONS["daily_limit"],
                                     error_key="pikpak.reason.daily_limit", message="明天额度重置后自动重试",
                                     message_key="pikpak.retry.tomorrow")
        except Exception as exc:
            if context.is_set():
                self.jobs.execution.finish_canceled(job_id, token=token)
                return
            code = exc.reason if isinstance(exc, KeepOriginal) else reason_code(exc, stage="retrieve")
            LOG.warning("pikpak retrieve job failed job_id=%s reason=%s", job_id, code)
            attempts = int(item.get("retrieve_attempts") or 0) + 1
            patch: dict[str, Any] = {
                "retrieve": "",
                "retrieve_job_id": "",
                "retrieve_attempts": attempts,
                "retrieve_error": REASONS[code],
                "retrieve_error_code": code,
            }
            if attempts >= 3:
                # 永久错误(目录/文件已不存在)不能每 5 分钟重试一辈子。
                patch["retrieve_failed"] = True
            retry = "manual" if attempts >= 3 else "cycle"
            if (attempts >= 3 and self.settings().rolling_enabled
                    and recovery_candidate(torrent_hash, {**item, **patch, "updated_at": self.clock()},
                                           self.settings().rolling_epoch)):
                retry = "recovery"
            context.commit(lambda: owner.release(**patch))
            self._record_traffic(0, force=True)
            self.jobs.execution.fail(
                job_id, token=token, error=REASONS[code], error_key="pikpak.reason." + code,
                message=t("pikpak.retry." + retry, DEFAULT_LOCALE), message_key="pikpak.retry." + retry,
            )
        finally:
            _REQUEST_CONTEXT.reset(binding)

    def _retrieve_one_file(self, file_row: dict[str, Any], output_dir: Path, *, stop: StopSignal | None = None,
                           on_progress: Callable[[int], None] | None = None,
                           receipts: dict[str, list[int]] | None = None) -> int:
        check_stop(stop)
        name = str(file_row.get("name") or "").strip()
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            return 0
        try:
            expected = int(float(file_row.get("size") or 0))
        except (TypeError, ValueError):
            expected = 0
        target = output_dir / name
        file_id = str(file_row.get("id") or "")
        source = f"pikpak:{file_id}" if file_id else None
        url = str(file_row.get("web_link") or "")
        if url:
            from ..agents.network import pinned_public_target
            pinned_public_target(url)
        else:
            url = self._download_url(file_id)
        check_stop(stop)
        return self._download_to_file(
            url, target, expected_size=expected, stop=stop, on_progress=on_progress, source_key=source, receipts=receipts,
            digest=normalized_hash(file_row.get("hash")),
        )

    def _update_item(self, torrent_hash: str, **patch: Any) -> None:
        if not torrent_hash:
            return
        # Retrieval jobs run on the shared worker pool; serialize item updates
        # so two completed downloads cannot overwrite each other's state.
        with self._state_lock:
            state = self._load_state()
            items: dict[str, dict[str, Any]] = state["items"]
            item = items.get(torrent_hash)
            if item is None:
                return
            item.update(patch)
            item["updated_at"] = float(self.clock())
            self.repository.set_cache(self.namespace, self.state_key, state, ts=float(self.clock()))

    # ------------------------------------------------------------ offload loop

    @staticmethod
    def _hash(torrent: dict[str, Any]) -> str:
        return str(torrent.get("hash") or "").strip().lower()

    @staticmethod
    def _number(torrent: dict[str, Any], key: str) -> float:
        value = torrent.get(key)
        if value is None or isinstance(value, bool):
            return math.nan
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError):
            return math.nan

    @classmethod
    def _activity_anchor(cls, torrent: dict[str, Any]) -> float:
        if "last_activity" in torrent:
            last_activity = cls._number(torrent, "last_activity")
            if not math.isfinite(last_activity) or last_activity > 0:
                return last_activity
        return cls._number(torrent, "added_on")

    @classmethod
    def _offload_candidate(cls, torrent: dict[str, Any], *, now: float, timeout_seconds: float) -> bool:
        if str(torrent.get("state") or "") not in YIELDABLE_STATES:
            return False
        if not 0 <= cls._number(torrent, "progress") < cls.COMPLETE_PROGRESS:
            return False
        if cls._number(torrent, "dlspeed") != 0:
            return False
        anchor = cls._activity_anchor(torrent)
        if not math.isfinite(anchor) or anchor <= 0 or now - anchor < timeout_seconds:
            return False
        return bool(_TORRENT_HASH.fullmatch(cls._hash(torrent)))

    @staticmethod
    def _magnet_name(magnet: str) -> str:
        for key, value in urllib.parse.parse_qsl(urllib.parse.urlparse(magnet).query):
            if key == "dn" and value.strip():
                return value.strip()[:240]
        return "磁力离线任务"

    @staticmethod
    def _next_attempts(previous: dict[str, Any]) -> int:
        if str(previous.get("phase") or "") == "failed":
            return 1
        return int(previous.get("attempts") or 0) + 1

    @staticmethod
    def _resubmittable(torrent_hash: str, items: dict[str, dict[str, Any]], now: float) -> bool:
        item = items.get(torrent_hash)
        if item is None or item.get("phase") == "error":
            return True
        return (
            str(item.get("phase") or "") == "failed"
            and (item.get("manual_submit") is True or item.get("space_released") is True
                 or now - float(item.get("updated_at") or 0) >= FAILED_RETRY_SECONDS)
        )

    def _magnet_for(self, torrent: dict[str, Any], torrent_hash: str) -> str:
        name = str(torrent.get("name") or "")[:240]
        magnet = self.capabilities.magnet(name, None, torrent_hash)
        magnet = str(magnet or "")
        link = magnet[:2000]
        return link if link.startswith("magnet:?") and matches_source(torrent_hash, link) else ""

    def _load_state(self) -> dict[str, Any]:
        entry = self.repository.get_cache_entry(self.namespace, self.state_key)
        value = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(value, dict) or int(value.get("version") or 0) != self.STATE_VERSION:
            return {"version": self.STATE_VERSION, "items": {}}
        items = value.get("items")
        return {**value, "items": copy.deepcopy(items) if isinstance(items, dict) else {}}

    def _save_state(
        self,
        state: dict[str, Any],
        *,
        status: str,
        now: float,
        submitted_now: int = 0,
        errors: int = 0,
        last_error: str = "",
        proxy_ready: bool = False,
        cfg: PikPakSettings | None = None,
    ) -> dict[str, Any]:
        cfg = cfg or self.settings()
        items = state["items"]
        with self._state_lock:
            live_items = self._load_state().get("items") or {}
            for torrent_hash, item in items.items():
                live = live_items.get(torrent_hash)
                if (not isinstance(live, dict) or not item.get("task_id") or item.get("task_id") != live.get("task_id")
                        or item.get("submitted_at") != live.get("submitted_at")):
                    continue
                for field in RETRIEVAL_STATE_FIELDS:
                    if field in live:
                        item[field] = live[field]
                if live.get("phase") == "retrieved" and item.get("phase") == "complete":
                    item["phase"] = "retrieved"
                if live.get("phase") in {"retrieved", "complete"}:
                    item["updated_at"] = max(item.get("updated_at") or 0, live.get("updated_at") or 0)
            counts = {"running": 0, "complete": 0, "failed": 0, "exists": 0, "retrieved": 0}
            for item in items.values():
                retain_out_of_scope(item, cfg.rolling_epoch if cfg.rolling_enabled and cfg.enabled else "")
                phase = str(item.get("phase") or "")
                if phase in ("submitted", "running"):
                    counts["running"] += 1
                elif phase in counts:
                    counts[phase] += 1
            limit_bytes = self._quota_limit_bytes()
            used = self._traffic_used()
            summary = {
                "version": self.STATE_VERSION,
                "status": status,
                "updated_at": now,
                "bound": cfg.bound,
                "enabled": cfg.enabled,
                "rolling_enabled": cfg.rolling_enabled,
                "proxy_ready": proxy_ready,
                "tracked": len(items),
                **counts,
                "submitted_now": submitted_now,
                "rolling_work": any(
                    row.get("phase") in {"running", "submitted"}
                    or (row.get("phase") == "complete" and not row.get("retrieve_failed")
                        and row.get("retrieve_deferred") != self._today() and not row.get("retrieve_error"))
                    or row.get("cleanup") in {"pending", "verifying", "intent", "confirm", "retry"}
                    for row in items.values()
                ),
                "errors": errors,
                "last_error": REASONS[reason_code(last_error)] if last_error else "",
                "failure_counts": failure_counts(items, self._today()),
                "traffic": {
                    "date": self._today(),
                    "used_bytes": int(used),
                    "used_gb": round(used / (1024 ** 3), 3),
                    "limit_gb": round(limit_bytes / (1024 ** 3), 2),
                    "unlimited": limit_bytes <= 0,
                },
            }
            state["version"] = self.STATE_VERSION
            state["updated_at"] = now
            state["status"] = status
            current = self.settings()
            if (cfg.bound != current.bound or cfg.username != current.username
                    or cfg.account_epoch != current.account_epoch):
                return {**summary, "status": "unbound"}
            self.repository.set_cache(self.namespace, self.state_key, state, ts=now)
            self.repository.set_cache(self.namespace, "last", summary, ts=now)
        return summary

    def _prune_items(self, items: dict[str, dict[str, Any]], now: float) -> None:
        def removable(item: dict[str, Any]) -> bool:
            return (str(item.get("phase") or "") in TERMINAL_PHASES
                    and not item.get("manual_submit")
                    and item.get("retrieve") not in {"queued", "running"}
                    and item.get("cleanup") not in {"pending", "verifying", "intent", "confirm", "retry"})

        for torrent_hash in list(items):
            item = items[torrent_hash]
            if removable(item) and now - float(item.get("updated_at") or 0) > TERMINAL_RETENTION_SECONDS:
                items.pop(torrent_hash, None)
        if len(items) <= TRACKED_ITEM_CAP:
            return
        terminal = sorted(
            (h for h, item in items.items() if removable(item)),
            key=lambda h: float(items[h].get("updated_at") or 0),
        )
        for torrent_hash in terminal[: len(items) - TRACKED_ITEM_CAP]:
            items.pop(torrent_hash, None)

    def _audit(self, action: str, payload: dict[str, Any], now: float) -> None:
        record = getattr(self.repository, "record_audit", None)
        if not callable(record):
            return
        try:
            record(f"pikpak-offload:{int(now)}:{action}", None, f"pikpak.offload.{action}", "pikpak:tasks", payload)
        except Exception:
            LOG.exception("failed to record pikpak offload audit action=%s", action)

    def _submit_item(
        self,
        items: dict[str, dict[str, Any]],
        torrent_hash: str,
        *,
        name: str,
        magnet: str,
        now: float,
        retired: bool,
        cfg: PikPakSettings,
    ) -> tuple[str, int]:
        """Submit one magnet; returns (phase, errors)."""
        previous = items.get(torrent_hash) or {}
        # A retry of an older task never inherits today's default, even if the
        # provider returns a fresh ID. Only a first attempt may enroll a hash.
        enrolled = bool(not retired and cfg.enabled and cfg.bound and cfg.rolling_enabled and cfg.rolling_epoch
                        and (torrent_hash not in items or (
                            previous.get("rolling") is True and previous.get("rolling_epoch") == cfg.rolling_epoch
                        )))
        opened = 0.0

        def preflight() -> None:
            nonlocal opened
            current = self.settings()
            if not current.permits_submission(cfg) or current.binding != self._token_binding:
                raise _SubmissionDeferred()
            # Pin the actual create attempt, excluding token/captcha round trips.
            opened = float(self.clock())

        try:
            with self._token_lock:
                if not self.settings().permits_submission(cfg):
                    raise _SubmissionDeferred()
                task_id = self.create_offline_task(magnet, name=name, preflight=preflight)
        except _SubmissionDeferred:
            return "deferred", 0
        except PikPakDuplicateTask:
            items[torrent_hash] = {
                "name": name,
                "magnet": magnet,
                "task_id": "",
                "phase": "exists",
                "progress": 0.0,
                "size": 0,
                "download_speed": 0.0,
                "eta_seconds": 0,
                "submitted_at": now,
                "updated_at": now,
                "attempts": int((items.get(torrent_hash) or {}).get("attempts") or 0) + 1,
                "error": "PikPak 已存在相同离线任务",
            }
            return "exists", 0
        except PikPakQuotaExceeded:
            # 配额用尽留在待重试态, 由调用方终止本轮并把状态切到 quota_exhausted。
            raise
        except PikPakError as exc:
            attempts = self._next_attempts(previous)
            phase = "failed" if attempts >= self.submit_attempts_cap else "error"
            items[torrent_hash] = {
                "name": name,
                "magnet": magnet,
                "task_id": str(previous.get("task_id") or ""),
                "phase": phase,
                "progress": float(previous.get("progress") or 0.0),
                "size": int(previous.get("size") or 0),
                "download_speed": 0.0,
                "eta_seconds": 0,
                "submitted_at": float(previous.get("submitted_at") or now),
                "updated_at": now,
                "attempts": attempts,
                "error": REASONS[code := reason_code(exc)],
                "error_code": code,
                "failure_stage": "submit",
                "rolling": enrolled,
                "rolling_epoch": cfg.rolling_epoch if enrolled else "",
            }
            LOG.warning("pikpak offload submit failed attempts=%s reason=%s", attempts, code)
            return phase, 1
        accepted = float(self.clock())
        current = self.settings()
        enrolled = (enrolled and opened > 0 and current.enabled and current.rolling_enabled and bool(self._account_ref())
                    and current.account_epoch == cfg.account_epoch and current.rolling_epoch == cfg.rolling_epoch
                    and current.binding == self._token_binding and previous.get("task_id") != task_id)
        items[torrent_hash] = {
            "name": name,
            "magnet": magnet,
            "task_id": task_id,
            "phase": "submitted",
            "rolling": enrolled,
            "rolling_epoch": cfg.rolling_epoch if enrolled else "",
            "created_by_project": {"task_id": task_id, "submitted_at": now, "opened": opened,
                                   "accepted": accepted} if enrolled else None,
            "account_ref": self._account_ref(),
            "progress": 0.0,
            "size": 0,
            "download_speed": 0.0,
            "eta_seconds": 0,
            "submitted_at": now,
            "updated_at": now,
            "attempts": self._next_attempts(items.get(torrent_hash) or {}),
            "error": "",
        }
        return "submitted", 0

    def _poll_items(self, items: dict[str, dict[str, Any]], now: float) -> tuple[int, str]:
        """Refresh tracked cloud tasks; returns (errors, last_error)."""
        errors = 0
        last_error = ""
        pending = sorted(
            (h for h, item in items.items() if str(item.get("phase") or "") in ("submitted", "running")),
            key=lambda h: float(items[h].get("updated_at") or 0),
        )
        for torrent_hash in pending[: self.poll_per_cycle]:
            item = items[torrent_hash]
            task_id = str(item.get("task_id") or "")
            if not task_id:
                continue
            previous_progress = float(item.get("progress") or 0.0)
            previous_phase = str(item.get("phase") or "")
            previous_at = float(item.get("updated_at") or 0) or float(item.get("submitted_at") or 0)
            try:
                detail = self.task_detail(task_id)
            except PikPakQuotaExceeded:
                # 配额用尽不是任务失败: 保留轮询状态, 明天额度重置后继续。
                last_error = "PikPak 今日流量限额已用完"
                raise
            except PikPakError as exc:
                item["updated_at"] = now
                item["poll_errors"] = int(item.get("poll_errors") or 0) + 1
                if int(item.get("poll_errors") or 0) >= self.poll_error_cap:
                    item["phase"] = "failed"
                code = reason_code(exc)
                item.update(error=REASONS[code], error_code=code, failure_stage="poll")
                errors += 1
                last_error = REASONS[code]
                continue
            item.update(poll_errors=0, error="", error_code="", failure_stage="")
            item["updated_at"] = now
            if detail.get("name"):
                item["name"] = str(detail["name"])[:240]
            if int(detail.get("size") or 0):
                item["size"] = int(detail["size"])
            phase = str(detail.get("phase") or "")
            progress = max(previous_progress, float(detail.get("progress") or 0.0))
            item["progress"] = progress
            if detail.get("file_id"):
                item["file_id"] = str(detail["file_id"])
            if phase == "PHASE_TYPE_COMPLETE":
                item["phase"] = "complete"
                item["progress"] = 100.0
                item["download_speed"] = 0.0
                item["eta_seconds"] = 0
            elif phase == "PHASE_TYPE_ERROR":
                item["phase"] = "failed"
                code = reason_code(detail.get("status"), stage="cloud")
                item.update(error=REASONS[code], error_code=code, failure_stage="cloud")
                errors += 1
                last_error = REASONS[code]
                item["download_speed"] = 0.0
                item["eta_seconds"] = 0
            else:
                item["phase"] = "running"
                if previous_phase == "running":
                    speed, eta = self._speed_and_eta(
                        size=int(item.get("size") or 0),
                        previous_progress=previous_progress,
                        progress=progress,
                        elapsed=now - previous_at,
                    )
                else:
                    # 首次从云端排队进入下载: 上一采样点是提交时间, 把排队
                    # 时长当下载耗时会算出异常低的速度/超大 ETA。先留空,
                    # 下一次轮询再用真实下载区间估算。
                    speed, eta = 0.0, 0
                item["download_speed"] = speed
                item["eta_seconds"] = eta
        return errors, last_error

    @staticmethod
    def _speed_and_eta(*, size: int, previous_progress: float, progress: float,
                       elapsed: float) -> tuple[float, int]:
        """云端任务的近似速度: 用两次轮询之间的进度差/耗时估算(轮询间隔约 5 分钟)。"""
        if size <= 0 or elapsed <= 0 or progress <= previous_progress:
            return 0.0, 0
        moved = size * min(100.0, progress - previous_progress) / 100.0
        speed = moved / elapsed
        if speed <= 0:
            return 0.0, 0
        remaining = max(0.0, size * (100.0 - min(100.0, progress)) / 100.0)
        return round(speed, 1), int(remaining / speed)

    def run_offload_cycle(self, *, retries_only: bool = False) -> dict[str, Any]:
        """One worker tick: poll tracked tasks, then submit long-stalled ones."""
        now = float(self.clock())
        cfg = self.settings()
        proxy_ready = self._proxy_ready()
        quota_exhausted = cfg.bound and proxy_ready and self.quota_remaining() == 0
        retried: set[str] = set()
        if cfg.enabled and cfg.bound and proxy_ready and not quota_exhausted:
            retried = apply_retries(self, cfg, now)
        if retries_only and not retried:
            return {"status": "idle"}
        state = self._load_state()
        items: dict[str, dict[str, Any]] = state["items"]
        # Early wake-ups can only advance explicitly requested work. Keep the
        # full inventory for slot accounting, identity checks and persistence.
        selected = {key: row for key, row in items.items() if key in retried} if retries_only else items
        # Preserve proof of already delivered hashes past the UI retention
        # window while the corresponding qB download is still present.
        settled = set(state.get("settled") or ())
        settled.update(key for key, row in items.items() if row.get("phase") == "retrieved" and not row.get("truncated"))
        # Pruning a display row is not evidence that the qB task has gone
        # away. A later attempt can still retrieve a file, but cannot enroll
        # the same torrent in automatic cloud deletion as a new task.
        retired = set(state.get("retired") or ())
        tracked = set(items)
        if not retries_only:
            self._prune_items(items, now)
        retired.update(tracked.difference(items, settled))
        status = "idle"
        submitted_now = 0
        errors = 0
        last_error = ""

        if cfg.bound and proxy_ready:
            if quota_exhausted:
                status = "quota_exhausted"
            else:
                try:
                    poll_errors, poll_last_error = self._poll_items(selected, now)
                    errors += poll_errors
                    last_error = poll_last_error or last_error
                    status = "poll_failed" if poll_errors else ("active" if cfg.enabled else "monitor_only")
                except PikPakQuotaExceeded:
                    status = "quota_exhausted"
        elif not cfg.bound:
            status = "unbound"
        else:
            status = "proxy_off"

        can_submit = not retries_only or any(row.get("manual_submit") for row in selected.values())
        if can_submit and cfg.enabled and cfg.bound and proxy_ready and status != "quota_exhausted":
            # Never replay a saved magnet without fresh evidence. A temporary
            # qB outage cannot spend another attempt or erase task history.
            stalled: dict[str, dict[str, Any]] = {}
            try:
                torrents = self.capabilities.torrents()
                present = Counter(self._hash(row) for row in torrents)
                unique = {key for key, count in present.items() if count == 1 and _TORRENT_HASH.fullmatch(key)}
                if torrents and not unique:
                    raise ValueError("invalid torrent inventory")
            except Exception as exc:
                status = "qb_unavailable"
                last_error = f"qB 不可用：{type(exc).__name__}"
                LOG.warning("pikpak offload skipped, qb unavailable: %s", type(exc).__name__)
            else:
                # Unrelated malformed rows cannot block a healthy candidate,
                # but a partial list is never proof that another hash is gone.
                complete = len(unique) == len(torrents)
                if complete:
                    settled.intersection_update(unique)
                    retired.intersection_update(unique)
                timeout = cfg.stalled_hours * 3600
                stalled = {
                    self._hash(row): row for row in torrents
                    if self._hash(row) in unique and self._offload_candidate(row, now=now, timeout_seconds=timeout)
                }
                for key, row in selected.items():
                    if key not in stalled:
                        row.pop("manual_submit", None)
                    if row.get("phase") == "error" and key not in stalled and (complete or key in unique):
                        # Keep the original failure visible, but end active
                        # retries until cooldown and a fresh stalled signal.
                        row["phase"] = "failed"
            reclaimed = max((float(row.get("updated_at") or 0) for row in items.values()
                             if row.get("cleanup") == "done"), default=0.0)
            for row in selected.values():
                if (row.get("phase") == "failed" and row.get("updated_at", 0) < reclaimed
                        and (item_failure(row, self._today()) or {}).get("code") == "storage_full"):
                    row["space_released"] = True
            candidates = [
                key for key in stalled if (not retries_only or key in retried)
                and key not in settled and self._resubmittable(key, items, now)
            ]
            # Explicit requests first, then new submissions before automatic retries. Inventory
            # keys are unique so a single tick cannot retry its own failure.
            candidates.sort(key=lambda key: (
                not items.get(key, {}).get("manual_submit"),
                items.get(key, {}).get("phase") == "error", self._activity_anchor(stalled[key]),
            ))
            budget = self.submit_per_cycle
            if cfg.rolling_enabled:
                occupied = sum(map(occupies_window, items.values()))
                budget = max(0, budget - occupied)
            submitted_hashes: list[str] = []
            for torrent_hash in candidates:
                if budget <= 0:
                    break
                torrent = stalled[torrent_hash]
                magnet = self._magnet_for(torrent, torrent_hash)
                if not magnet:
                    if torrent_hash in items:
                        items[torrent_hash].pop("manual_submit", None)
                    continue
                try:
                    phase, submit_errors = self._submit_item(
                        items, torrent_hash, name=str(torrent.get("name") or "")[:240], magnet=magnet, now=now,
                        retired=torrent_hash in retired, cfg=cfg,
                    )
                except PikPakQuotaExceeded:
                    status = "quota_exhausted"
                    last_error = "PikPak 今日流量限额已用完"
                    break
                if phase == "deferred":
                    break
                errors += submit_errors
                # The per-cycle budget caps API attempts, not successes: a
                # failing endpoint must not turn one cycle into dozens of calls.
                budget -= 1
                if submit_errors:
                    last_error = str(items[torrent_hash].get("error") or "") or last_error
                    if cfg.rolling_enabled and items[torrent_hash].get("error_code") == "storage_full":
                        budget = 0
                if phase in ("submitted", "exists"):
                    submitted_now += 1
                    submitted_hashes.append(torrent_hash)
            if submitted_hashes:
                self._audit(
                    "submit",
                    {"count": len(submitted_hashes), "hashes": [h[:12] for h in submitted_hashes]},
                    now,
                )

        # Persist both sets even on an offline, paused or quota-limited tick.
        # Only a successful, validated qB inventory can retire the markers.
        state["settled"] = sorted(settled)
        state["retired"] = sorted(retired - settled)
        self._flush_traffic()
        result = self._save_state(
            state,
            status=status,
            now=now,
            submitted_now=submitted_now,
            errors=errors,
            last_error=last_error,
            proxy_ready=proxy_ready,
            cfg=cfg,
        )
        # Publish the completed cloud task before dispatch. A worker may claim it
        # immediately, even before submit() returns its job ID to this scheduler.
        if cfg.enabled and cfg.bound and proxy_ready and status != "quota_exhausted":
            try:
                queue_one_transfer(self, now, only=retried if retries_only else None)
            except Exception as exc:
                LOG.warning("pikpak retrieval scheduling failed reason=%s", reason_code(exc))
            if cfg.rolling_enabled and not retries_only:
                try:
                    queue_cleanup(self)
                except Exception as exc:
                    LOG.warning("pikpak cleanup scheduling failed reason=%s", reason_code(exc))
        return result

    # ---------------------------------------------------------------- reports

    def request_retry(self, token: str) -> None:
        request_retry(self, token)

    def status_summary(self) -> dict[str, Any]:
        cfg = self.settings()
        entry = self.repository.get_cache_entry(self.namespace, "last")
        summary = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(summary, dict):
            summary = {}
        state = self._load_state()
        items = state.get("items") or {}
        ordered = self._ordered_items(items)
        positions = self._queue_positions(ordered)
        return {
            **self._report_settings(cfg),
            "username": cfg.username,
            "offload": safe_summary(summary, state, self._today()),
            "items": [
                self._admin_row(h, item, positions.get(h, 0), cfg)
                for h, item in ordered[:50]
            ],
        }

    def _admin_row(self, key: str, item: Mapping[str, Any], position: int, cfg: PikPakSettings) -> dict[str, Any]:
        row = self._rescue_row(key, item, position, cfg=cfg)
        reason = row.get("failure") or {}
        return {
            **row,
            "output_dir": str(item.get("output_dir") or ""),
            "error": reason.get("message", "") if reason.get("stage") != "retrieve" else "",
            "retrieve_error": reason.get("message", "") if reason.get("stage") == "retrieve" else "",
            "retrieve_attempts": int(item.get("retrieve_attempts") or 0),
            "retrieve_failed": bool(item.get("retrieve_failed")),
            "truncated": bool(item.get("truncated")),
        }

    @staticmethod
    def _ordered_items(items: Mapping[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
        """按救种提交时间从早到晚排序(FIFO)。"""
        return sorted(items.items(), key=lambda pair: float(pair[1].get("submitted_at") or 0))

    @staticmethod
    def _queue_positions(ordered: list[tuple[str, dict[str, Any]]]) -> dict[str, int]:
        return {
            torrent_hash: index
            for index, (torrent_hash, item) in enumerate(
                (pair for pair in ordered if str(pair[1].get("phase") or "") == "submitted"), start=1)
        }

    @staticmethod
    def _rescue_active(item: Mapping[str, Any]) -> bool:
        phase = str(item.get("phase") or "")
        retrieve = str(item.get("retrieve") or "")
        return phase in {"submitted", "running", "complete", "error"} or retrieve in {"queued", "running"}

    def _rescue_row(
        self, torrent_hash: str, item: Mapping[str, Any], queue_position: int, *, cfg: PikPakSettings | None = None,
        pending: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        cfg = cfg or self.settings()
        failure = item_failure(item, self._today(), enabled=cfg.enabled)
        token = retry_id(torrent_hash, item, cfg, self._today()) if failure else ""
        if (failure and cfg.enabled and cfg.rolling_enabled
                and recovery_candidate(torrent_hash, item, cfg.rolling_epoch)):
            failure["retry"] = "recovery"
        phase = str(item.get("phase") or "")
        retrieve = str(item.get("retrieve") or "")
        if item.get("retrieve_failed"):
            # 云端已完成但本地取回连续失败: 不会再自动重试, 不能继续显示
            # 「等待取回」误导用户。
            label = "取回失败，请检查云端文件"
        elif retrieve == "queued":
            label = "等待取回片库"
        elif retrieve == "running":
            label = "正在取回片库"
        elif phase == "submitted":
            label = "云端排队中"
        elif phase == "running":
            label = "云端下载中"
        elif phase == "complete":
            label = "云端完成，等待取回"
        elif phase == "error":
            label = "提交失败，等待重试"
        elif phase == "failed":
            label = "救种失败"
        elif phase == "retrieved":
            label = "已取回片库"
        else:
            label = phase or "救种中"
        if failure and not item.get("retrieve_failed"):
            label = failure["message"]
        size = int(item.get("size") or 0)
        progress = max(0.0, min(100.0, float(item.get("progress") or 0.0)))
        retrieve_active = retrieve in {"queued", "running"} or bool(failure and failure["stage"] == "retrieve")
        if retrieve_active:
            size = int(item.get("retrieve_total") or size)
            completed_size = max(0, int(item.get("retrieve_bytes") or 0))
            progress = (max(0.0, min(100.0, completed_size * 100.0 / size))
                        if size > 0 else 0.0)
            speed = round(float(item.get("retrieve_speed") or 0.0), 1)
            eta_seconds = int(item.get("retrieve_eta") or 0)
        else:
            completed_size = int(size * progress / 100.0)
            cloud_running = phase == "running"
            speed = round(float(item.get("download_speed") or 0.0), 1) if cloud_running else 0.0
            eta_seconds = int(item.get("eta_seconds") or 0) if cloud_running else 0
        return {
            "hash": torrent_hash[:12],
            "retry_id": token,
            "retry_pending": bool(token and (item.get("manual_submit") or (pending or {}).get(torrent_hash) == token)),
            "name": str(item.get("name") or "未知任务")[:240],
            "failure": failure,
            "cleanup": str(item.get("cleanup") or "") if phase == "retrieved" else "",
            "phase": phase,
            "phase_label": label,
            "progress": round(progress, 1),
            "size": size,
            "completed_size": completed_size,
            "download_speed": 0.0 if failure else speed,
            "eta_seconds": 0 if failure else eta_seconds,
            "queue_position": queue_position,
            "submitted_at": float(item.get("submitted_at") or 0),
            "updated_at": float(item.get("updated_at") or 0),
            "retrieve": retrieve,
        }

    def _report_settings(self, cfg: PikPakSettings) -> dict[str, Any]:
        used = self._traffic_used()
        return {
            "ok": True,
            "enabled": cfg.enabled,
            "rolling_enabled": cfg.rolling_enabled,
            "bound": cfg.bound,
            "proxy_ready": self._proxy_ready(),
            "stalled_hours": cfg.stalled_hours,
            "daily_traffic_gb": cfg.daily_traffic_gb,
            "traffic": {
                "date": self._today(),
                "used_bytes": int(used),
                "used_gb": round(used / (1024 ** 3), 3),
                "limit_gb": round(cfg.daily_traffic_gb, 2),
                "unlimited": cfg.daily_traffic_gb <= 0,
            },
        }

    def rescue_tasks(self) -> dict[str, Any]:
        """Keep active items compatible. Terminal failures get their own bounded list."""
        cfg = self.settings()
        pending = pending_retries(self)
        items = self._load_state().get("items") or {}
        ordered = self._ordered_items(items)
        active = [pair for pair in ordered if self._rescue_active(pair[1])]
        visible = {key for key, _ in active[:50]}
        today = self._today()
        failures = [pair for pair in ordered if pair[0] not in visible and item_failure(pair[1], today)]
        failures.sort(key=lambda pair: float(pair[1].get("updated_at") or 0), reverse=True)
        positions = self._queue_positions(active)
        return {
            **self._report_settings(cfg),
            "failure_counts": failure_counts(items, self._today()),
            "cleanup_pending": sum(row.get("cleanup") in {"pending", "intent", "verifying", "confirm", "retry"}
                                   for row in items.values()),
            "released_videos": sum(len(row.get("cleanup_done") or []) for row in items.values()),
            "items": [self._rescue_row(h, row, positions.get(h, 0), cfg=cfg, pending=pending) for h, row in active[:50]],
            "failures": [self._rescue_row(h, row, 0, cfg=cfg, pending=pending)
                         for h, row in failures[:TRACKED_ITEM_CAP]],
        }
