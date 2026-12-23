# mypy: disable-error-code="no-any-return"
from __future__ import annotations

import asyncio
import base64
import gzip
import http.cookiejar
import importlib.util
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect

from . import __version__
from .api.account_email import build_account_email_router
from .api.acoustic import build_acoustic_router
from .api.agent_memory import build_agent_memory_router
from .api.agent_steering import build_agent_steering_router
from .api.agent_ui import build_agent_ui_router
from .api.ai_subtitles import build_ai_subtitle_router
from .api.app_releases import build_app_release_router
from .api.app_releases import scan_app_releases as scan_app_releases
from .api.bangumi import build_bangumi_router
from .api.bonus import build_bonus_router
from .api.compatibility_routes import COMPATIBILITY_METHODS, EXACT_PATHS, PATTERN_PATHS, is_declared_path
from .api.content_coding import NegotiatedGZipMiddleware, prefers_gzip
from .api.danmaku import build_danmaku_router
from .api.danmu_account import build_danmu_account_router
from .api.episode_downloads import build_episode_downloads_router
from .api.guest_access import build_guest_access_router
from .api.guest_policy import GUEST_FORBIDDEN_DETAIL, guest_request_allowed
from .api.hardsub import build_hardsub_router
from .api.hardware import build_hardware_router
from .api.http_rules import (
    origin_matches_host,
    redact_server_details,
    same_origin_post_allowed,
    unsupported_method_body,
)
from .api.manual_rss import build_manual_rss_router
from .api.mcp import build_mcp_router
from .api.media_root_management import build_media_root_management_router
from .api.pikpak import build_pikpak_router
from .api.preferences import build_preferences_router
from .api.proxy_core import build_proxy_core_router
from .api.qb_queue_policy import build_qb_queue_policy_router
from .api.quark import build_quark_router
from .api.request_audit import audit_http_request, build_audit_router, write_audit
from .api.resumable_uploads import build_resumable_upload_router
from .api.spa import build_spa_router
from .api.ui_fonts import build_ui_fonts_router
from .api.validation import install_request_validation
from .api.voice_graph import build_voice_graph_router
from .api.watch_progress import build_watch_progress_router
from .api.watch_rooms import build_watch_room_router
from .backup.api import build_backup_router
from .capabilities.web import DownloadStatusCapabilities, WebRuntime
from .config import AppConfig
from .domain.schemas import (
    AgentActionConfirm,
    AgentDiscoverRequest,
    AgentMessageCreate,
    AgentThreadCreate,
    AuthCredentials,
    JobAction,
    LibraryManualMetadata,
    NotificationRead,
    PushConfigPatch,
    PushRegister,
    QbConnectionTest,
    QrLoginCredentials,
    ScrapeReviewResolve,
    SeriesReviewResolve,
    SubscriptionRequest,
)
from .i18n import LOCALE as ui_locale_var
from .i18n import resolve_locale
from .integrations.dandanplay import DandanplayError
from .jobs import JobActor, submit_subscribe_job
from .jobs.ports import WebJobCapabilities
from .media_storage import MediaStorageBusy, MediaStorageHang
from .migrate import migrate
from .playback.thumbnails import ThumbnailUnavailable
from .proxy_core.manager import ProxyCoreManager
from .runtime.factory import build_runtime
from .services.agent import ACTIVE_RUN_STATES, AgentService
from .services.bgm_page_cache import BgmPageCache
from .services.builtin_proxy import BuiltinProxyManager
from .services.credits import BangumiCreditsService
from .services.danmaku import DanmakuService
from .services.proxy_settings import ProxySettingsService
from .services.qr_login import QrLoginError, QrLoginService
from .services.rate_limit import SlidingWindowLimiter
from .services.server_port import (
    SERVICE_NAME,
    configured_port,
    helper_available,
    port_bindable,
    read_persisted_port_from_db,
    save_port,
    spawn_apply,
)
from .services.smb_mounts import SmbMountError, SmbMountManager
from .services.uploads import ResumableUploadService
from .services.watch_rooms import WatchRoomService
from .voice_graph.service import VoiceGraphService


def server_port_service_name() -> str:
    return SERVICE_NAME


HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


_DOWNLOADS_ACTIVE_TTL_SECONDS = 3.0
_downloads_active_cache: dict[str, Any] = {"at": 0.0, "rows": None}
_downloads_active_lock = threading.Lock()


def _downloads_active_cached(rt: Any) -> list[dict[str, Any]]:
    """Coalesce the live qB torrents call for the polling overview.

    The task-page modal polls every 5s; without a short shared cache each tab
    triggers its own qB HTTP round-trip. 3s also collapses concurrent opens.
    """
    cached = _downloads_active_cache
    if cached["rows"] is not None and time.monotonic() - float(cached["at"]) < _DOWNLOADS_ACTIVE_TTL_SECONDS:
        return cached["rows"]
    with _downloads_active_lock:
        if cached["rows"] is not None and time.monotonic() - float(cached["at"]) < _DOWNLOADS_ACTIVE_TTL_SECONDS:
            return cached["rows"]
        rows = _downloads_active_rows(rt.download_status, rt.repository, rt.media_library)
        cached["rows"], cached["at"] = rows, time.monotonic()
        return rows


def _downloads_active_rows(downloads: DownloadStatusCapabilities, repository: Any, media_library: Any) -> list[dict[str, Any]]:
    """任务页下载概览聚合核心(线程池内执行)。一次 qb.torrents() 与快照里
    每集缓存的 qb_tasks 按 hash join(不做逐文件解析——概览允许同种子各集
    共享种子进度, 详情页才做文件级精确)。qb 不可用时回落快照缓存进度。"""
    persisted, generated_at = repository.load_status()
    if not isinstance(persisted, dict) or persisted.get("items") is None:
        return []
    revision = (generated_at, repository.media_revision())
    payload = (
        media_library.enrich_cached(persisted, revision)
        if media_library is not None and revision
        else persisted
    )
    try:
        live_torrents = downloads.torrents()
    except Exception:
        LOG.exception("downloads overview: qb.torrents failed")
        live_torrents = []
    live_by_hash = {str(row.get("hash") or "").lower(): row for row in live_torrents if row.get("hash")}
    rows: list[dict[str, Any]] = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        bangumi_id = int(item.get("id") or 0)
        for episode_row in item.get("episode_statuses") or []:
            if not isinstance(episode_row, dict) or episode_row.get("status") != "downloading":
                continue
            tasks: list[dict[str, Any]] = []
            for cached in episode_row.get("qb_tasks") or []:
                if not isinstance(cached, dict):
                    continue
                info_hash = str(cached.get("hash") or "").lower()
                live = live_by_hash.get(info_hash)
                if live:
                    tasks.append({**cached, **live})
                else:
                    tasks.append(dict(cached))
            if tasks:
                progress = downloads.aggregate(tasks)
            elif isinstance(episode_row.get("progress"), dict):
                progress = dict(episode_row["progress"])
            else:
                continue
            speed = int(progress.get("download_speed") or 0)
            states = {str(t.get("state") or "").lower() for t in tasks}
            downloading = speed > 0 or bool(states & {"downloading", "metadl", "forceddl", "allocating", "checkingdl"})
            rows.append({
                "bangumi_id": bangumi_id,
                "title": title,
                "episode": episode_row.get("episode"),
                "display_episode": episode_row.get("display_episode"),
                "waiting": not downloading,
                "progress": progress,
            })
    rows.sort(key=lambda row: (row["waiting"], str(row["title"]), float(row.get("episode") or 0)))
    return rows



LOG = logging.getLogger("ab_monitor.web")
# VULN-017: bound SSE fan-out per user (each stream rebuilds the jobs payload).
_SSE_CONNECTIONS: dict[str, int] = {}
_SSE_CONNECTION_LIMIT = 5
_SSE_LOCK = threading.Lock()


def _websocket_transport_available() -> bool:
    return importlib.util.find_spec("websockets") is not None or importlib.util.find_spec("wsproto") is not None


def _now_iso() -> str:
    import datetime as dt

    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    return {key: value for key, value in headers.items() if key.lower() not in HOP_BY_HOP | {"set-cookie"}}


def _request_is_https(request: Request, force_https: bool = False) -> bool:
    # Only the ASGI-visible scheme counts: uvicorn --proxy-headers rewrites it
    # from X-Forwarded-Proto but only for trusted (loopback) proxies, so a
    # client-sent header cannot forge or suppress Secure/HSTS (VULN-011).
    return bool(force_https or request.url.scheme == "https")


def _cookie_for_request(value: str, secure: bool) -> str:
    parts = [part.strip() for part in value.split(";") if part.strip().lower() != "secure"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _public_user(runtime: WebRuntime, request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(runtime.web_auth.COOKIE_NAME)
    return runtime.web_auth.verify_session(token)


def _subject_cover(item: dict[str, Any]) -> str:
    raw_bangumi = item.get("bangumi_tv")
    bangumi: dict[str, Any] = raw_bangumi if isinstance(raw_bangumi, dict) else {}
    raw_subject = bangumi.get("subject")
    subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
    raw_images = subject.get("images")
    images: dict[str, Any] = raw_images if isinstance(raw_images, dict) else {}
    return str(
        item.get("cover")
        or item.get("cover_remote")
        or item.get("poster_link")
        or subject.get("image")
        or images.get("large")
        or images.get("common")
        or images.get("medium")
        or ""
    )


def _episode_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= 100_000 else None


# catalog 响应体量 MB 级, 快照版本只在 worker 刷新周期后变化。按(用户、可见性)
# 缓存最终 gzip 字节, 60s 轮询与大页面并发读时不再重复 deepcopy+序列化+压缩。
# 条目带 built_at: 快照版本前进时先回上一版 gzip(秒回), 后台线程重建, 避免
# 每个刷新周期后首个访问都等一次 MB 级同步构建。
_catalog_response_cache: dict[tuple[str, bool], tuple[float, str, bytes, float]] = {}
_catalog_response_cache_lock = threading.Lock()
_catalog_rebuild_inflight: set[tuple[str, bool]] = set()
_CATALOG_RESPONSE_CACHE_ENTRIES = 16
_CATALOG_STALE_SERVE_MAX_AGE = 600.0


def _catalog_follow_rev(rt: WebRuntime, user_id: str) -> str:
    """追番戳记: 追番/取消追番只推进 user_follows.updated_at, 不推进快照 revision;
    把它并入 catalog 响应缓存键, 追番动作才能立刻反映到按用户缓存上(worker 停机时尤其如此)。"""
    try:
        store = rt.cache.get_any("user_follows", user_id)
    except Exception:
        return ""
    if not isinstance(store, dict):
        return ""
    return str(store.get("updated_at") or "")


def _catalog_cache_get(user_id: str, is_admin: bool, revision: float, follow_rev: str = "") -> bytes | None:
    with _catalog_response_cache_lock:
        entry = _catalog_response_cache.get((user_id, is_admin))
    if entry is None or entry[0] != revision or entry[1] != follow_rev:
        return None
    return entry[2]


def _catalog_stale_serve(user_id: str, is_admin: bool, follow_rev: str) -> bytes | None:
    """快照版本前进但还没重建时, 回上一版 gzip(追番戳必须一致, 追番动作要即时反映)。"""
    with _catalog_response_cache_lock:
        entry = _catalog_response_cache.get((user_id, is_admin))
    if entry is None or entry[1] != follow_rev:
        return None
    revision, _follow_rev, body, built_at = entry
    if revision <= 0 or (time.time() - built_at) > _CATALOG_STALE_SERVE_MAX_AGE:
        return None
    return body


def _catalog_cache_put(user_id: str, is_admin: bool, revision: float, follow_rev: str, body: bytes) -> None:
    if revision <= 0:
        return
    with _catalog_response_cache_lock:
        _catalog_response_cache[(user_id, is_admin)] = (revision, follow_rev, body, time.time())
        while len(_catalog_response_cache) > _CATALOG_RESPONSE_CACHE_ENTRIES:
            oldest = min(_catalog_response_cache, key=lambda key: _catalog_response_cache[key][0])
            _catalog_response_cache.pop(oldest, None)


def _catalog_cached_response(body: bytes) -> Response:
    # 响应自带 Content-Encoding 时, GZipMiddleware 会原样放行, 不会二次压缩。
    return Response(body, media_type="application/json", headers={
        "Content-Encoding": "gzip",
        "Vary": "Accept-Encoding",
        "Cache-Control": "no-store",
    })


def _json_bytes(payload: dict[str, Any]) -> bytes:
    # 与 starlette JSONResponse.render 的序列化参数保持一致, 缓存字节和直通
    # 响应(JSONResponse(final))逐字节等价。
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")).encode("utf-8")


def _redact_server_details(payload: dict[str, Any]) -> dict[str, Any]:
    # 安全审查 2026-11-05 P2/LEG-03: 删除本地键清单副本(曾缺 "trace"),
    # 统一引用 http_rules 单一实现, 避免 catalog 与 /api/status 脱敏漂移。
    return redact_server_details(payload)


def _job_service(rt: WebRuntime) -> WebJobCapabilities:
    """任务域服务入口: Web 侧任务管理一律直连服务, Monitor 仅保留兼容门面。"""
    service = rt.jobs
    assert service is not None, "runtime must expose the job domain service"
    return service.web


def create_app(config: AppConfig | None = None) -> FastAPI:
    config = config or AppConfig.from_env()
    limiter = SlidingWindowLimiter()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config.ensure_directories()
        migrate(config, dry_run=False, force=False)
        runtime = build_runtime(config, compatibility=True)
        client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=None, write=None, pool=30), follow_redirects=False, trust_env=False)
        dandan_client = runtime.web_network.client( "metadata", timeout=30, max_response_bytes=25 * 1024 * 1024, reuse_connections=True)
        app.state.runtime = runtime
        app.state.compat_client = client
        app.state.uploads = ResumableUploadService(runtime.repository, config.upload_dir)
        app.state.danmaku = DanmakuService(runtime.repository, runtime.danmaku, dandan_client)
        app.state.credits = BangumiCreditsService(runtime)
        app.state.voice_graph = VoiceGraphService(runtime)
        app.state.qr_login = QrLoginService(runtime)
        app.state.watch_rooms = WatchRoomService()
        app.state.bgm_cache = BgmPageCache()
        app.state.agent = AgentService(runtime)
        app.state.smb = SmbMountManager(runtime)
        app.state.builtin_proxy = BuiltinProxyManager(runtime, config)
        app.state.proxy_settings = ProxySettingsService(runtime)
        app.state.proxy_core = ProxyCoreManager(runtime, config)
        # 开机自举放在后台线程: 核心就绪探测最长 12s, 不能拖慢应用启动。
        app.state._proxy_core_boot = asyncio.create_task(
            asyncio.to_thread(app.state.proxy_core.start_if_enabled)
        )
        try:
            yield
        finally:
            boot = getattr(app.state, "_proxy_core_boot", None)
            if boot is not None:
                boot.cancel()
            await app.state.watch_rooms.shutdown()
            await app.state.danmaku.close()
            await dandan_client.aclose()
            await client.aclose()
            runtime.close()

    app = FastAPI(
        title="AniPlayer API",
        version=__version__,
        # VULN-010: the OpenAPI surface is a recon map; keep it off unless a
        # developer explicitly re-enables it in their environment.
        docs_url="/api/docs" if os.getenv("AB_MONITOR_ENABLE_DOCS") else None,
        redoc_url="/api/redoc" if os.getenv("AB_MONITOR_ENABLE_DOCS") else None,
        openapi_url="/api/openapi.json" if os.getenv("AB_MONITOR_ENABLE_DOCS") else None,
        lifespan=lifespan,
    )
    install_request_validation(app)
    app.add_middleware(NegotiatedGZipMiddleware, minimum_size=1024, compresslevel=5)

    @app.exception_handler(QrLoginError)
    async def qr_login_error(request: Request, exc: QrLoginError) -> JSONResponse:
        return JSONResponse(
            {
                "ok": False,
                "error": "qr_login_unavailable",
                "message": str(exc),
                "request_id": getattr(request.state, "request_id", ""),
            },
            status_code=410,
        )

    @app.exception_handler(SmbMountError)
    async def smb_mount_error(request: Request, exc: SmbMountError) -> JSONResponse:
        return JSONResponse(
            {
                "ok": False,
                "error": "smb_mount_failed",
                "message": str(exc),
                "request_id": getattr(request.state, "request_id", ""),
            },
            status_code=502,
        )

    @app.exception_handler(ValueError)
    async def invalid_value(request: Request, exc: ValueError) -> JSONResponse:
        # B1 错误协议:携带稳定 code 的域错误(如 IdentityError)增量透出
        # code/params,message 已按请求 locale 渲染;旧错误形状不变。
        body: dict[str, Any] = {
            "ok": False,
            "error": "invalid_request",
            "message": str(exc),
            "detail": str(exc),
            "request_id": getattr(request.state, "request_id", ""),
        }
        error_code = getattr(exc, "code", None)
        if isinstance(error_code, str) and error_code:
            body["code"] = error_code
            body["params"] = getattr(exc, "params", None) or {}
        return JSONResponse(body, status_code=400)

    @app.exception_handler(DandanplayError)
    async def dandanplay_error(request: Request, exc: DandanplayError) -> JSONResponse:
        LOG.warning("dandanplay request failed request_id=%s status=%s type=%s", getattr(request.state, "request_id", ""), exc.status_code, type(exc).__name__)
        return JSONResponse(
            {
                "ok": False,
                "error": "danmaku_unavailable",
                "message": "弹幕服务暂时不可用，请稍后重试。",
                "request_id": getattr(request.state, "request_id", ""),
            },
            status_code=502,
        )

    @app.middleware("http")
    async def request_envelope(request: Request, call_next: Any) -> Response:
        request_id = request.headers.get("x-request-id") or secrets.token_hex(12)
        request.state.request_id = request_id
        # B1 全栈 i18n 传输矩阵入口:X-UI-Locale(前端中央封装头)> ui_locale
        # 查询参数(SSE/EventSource)> Accept-Language > 默认 zh-Hans。每个
        # 请求入口必设,无需 reset(下一个请求必定覆盖);/api/* 兼容链路经
        # HTTP 转发到独立 CompatibilityServer,由其入口自行解析(外层
        # ContextVar 不随行)。兼容转发会透传该头与查询串。
        _ui_locale_token = ui_locale_var.set(resolve_locale(
            x_ui_locale=request.headers.get("x-ui-locale"),
            ui_locale=request.query_params.get("ui_locale"),
            accept_language=request.headers.get("accept-language"),
        ))
        # VULN-012: refuse oversized bodies up front. Chunk uploads are capped
        # at 8 MiB by the upload service, so 64 MiB leaves generous headroom
        # for JSON posts while bounding memory pressure. The admin-gated
        # backup import legitimately carries the encrypted full state (a real
        # deployment's bundle is ~80 MiB), so that route alone gets a 2 GiB
        # ceiling; the API layer re-checks the size after auth.
        body_cap = config.max_body_bytes
        if request.url.path.startswith("/api/v1/backup/"):
            body_cap = max(body_cap, 2 * 1024 * 1024 * 1024)
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > body_cap:
            return JSONResponse(
                {"ok": False, "error": "payload_too_large", "message": "请求体过大。", "request_id": request_id},
                status_code=413,
            )
        # BE-SEC-02(安全扫描 2026-10-26 动态实证): Transfer-Encoding: chunked
        # 不带 Content-Length, 上面的体积检查被整段跳过, 认证用户可用无长度
        # 分块流把任意大请求体灌进内存。全部客户端(Web fetch/Ktor ByteArray)
        # 均带 Content-Length, 拒绝分块写不伤任何合法路径。
        if (request.method not in {"GET", "HEAD", "OPTIONS"}
                and "chunked" in (request.headers.get("transfer-encoding") or "").lower()):
            return JSONResponse(
                {"ok": False, "error": "payload_too_large", "message": "请使用带长度的请求体上传。", "request_id": request_id},
                status_code=413,
            )
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and not origin_matches_host(origin, request.headers.get("host", "")):
                return JSONResponse({"ok": False, "error": "cross_origin_rejected", "request_id": request_id}, status_code=403)
            client_host = request.client.host if request.client else "unknown"
            if request.url.path in {"/api/auth/login", "/api/auth/setup"}:
                allowed, retry_after = limiter.check(f"auth:{client_host}", 30, 300)
            elif request.url.path.endswith("/chunks"):
                allowed, retry_after = limiter.check(f"upload:{client_host}", 1200, 60)
            else:
                allowed, retry_after = limiter.check(f"write:{client_host}", 240, 60)
            if not allowed:
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "rate_limited",
                        "message": "操作过于频繁，请稍后重试。",
                        "request_id": request_id,
                    },
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except ClientDisconnect:
            LOG.info(
                "client disconnected request_id=%s method=%s path=%s",
                request_id,
                request.method,
                request.url.path,
            )
            response = Response(status_code=499)
        except RuntimeError as exc:
            if str(exc) == "No response returned.":
                LOG.info(
                    "client disconnected request_id=%s method=%s path=%s",
                    request_id,
                    request.method,
                    request.url.path,
                )
                response = Response(status_code=499)
            else:  # pragma: no cover - final safety net
                LOG.exception(
                    "unhandled request error request_id=%s method=%s path=%s",
                    request_id,
                    request.method,
                    request.url.path,
                )
                response = JSONResponse(
                    {
                        "ok": False,
                        "error": "internal_error",
                        "message": "服务暂时无法完成请求，请稍后重试。",
                        "request_id": request_id,
                    },
                    status_code=500,
                )
        except Exception:  # pragma: no cover - final safety net
            LOG.exception("unhandled request error request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
            response = JSONResponse(
                {
                    "ok": False,
                    "error": "internal_error",
                    "message": "服务暂时无法完成请求，请稍后重试。",
                    "request_id": request_id,
                },
                status_code=500,
            )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
        if _request_is_https(request, config.public_https):
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        elif request.url.path.startswith("/static/mikan-cover/"):
            response.headers["Cache-Control"] = "public, max-age=2592000, immutable"
        elif request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        if response.headers.get("content-type", "").startswith("text/html"):
            # VULN-016: the legacy page no longer serves HTML (410 JSON); the
            # unsafe-inline variant is gone. Local codec workers use WebAssembly.
            script_policy = "'self' 'wasm-unsafe-eval'"
            image_policy = "'self' data: blob: https://lain.bgm.tv https://mikanani.me https://image.tmdb.org"
            response.headers["Content-Security-Policy"] = (
                f"default-src 'self'; img-src {image_policy}; media-src 'self' blob:; "
                f"style-src 'self' 'unsafe-inline'; script-src {script_policy}; worker-src 'self' blob:; connect-src 'self'; frame-ancestors 'self'"
            )
        await audit_http_request(request, request_id, response.status_code, _public_user)
        return response

    def runtime(request: Request) -> WebRuntime:
        return request.app.state.runtime

    def danmaku_service(request: Request) -> DanmakuService:
        return request.app.state.danmaku

    def agent_service(request: Request) -> AgentService:
        return request.app.state.agent

    def current_user(request: Request, rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        user = _public_user(rt, request)
        if not user:
            raise HTTPException(status_code=401, detail="authentication required")
        if user.get("role") == "guest" and not guest_request_allowed(request.method, request.url.path):
            raise HTTPException(status_code=403, detail=GUEST_FORBIDDEN_DETAIL)
        return user

    def watch_access(rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if user.get("role") != "guest" and not rt.web_auth.has_permission(user, "monitor.view"):
            LOG.warning("permission denied user=%s permission=monitor.view", user.get("id"))
            raise HTTPException(status_code=403, detail="权限不足，请联系管理员升级权限")
        return user

    def permission(name: str) -> Any:
        def dependency(rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
            if not rt.web_auth.has_permission(user, name):
                LOG.warning("permission denied user=%s permission=%s", user.get("id"), name)
                raise HTTPException(status_code=403, detail="权限不足，请联系管理员升级权限")
            return user

        return dependency

    def administrator(rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if not rt.web_auth.is_admin(user):
            raise HTTPException(status_code=403, detail="权限不足，请联系管理员升级权限")
        return user

    def permission_any(*names: str) -> Any:
        """Gate that passes for admin or ANY of the given fine-grained permissions."""
        def dependency(rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
            if not rt.web_auth.is_admin(user) and not any(rt.web_auth.has_permission(user, name) for name in names):
                raise HTTPException(status_code=403, detail="权限不足，请联系管理员升级权限")
            return user
        return dependency

    app.include_router(build_danmaku_router(runtime, danmaku_service, watch_access, permission("settings.manage"), limiter))
    app.include_router(build_danmu_account_router(runtime, danmaku_service, watch_access, permission("monitor.view")))
    app.include_router(build_qb_queue_policy_router(runtime, permission("settings.manage")))
    app.include_router(build_episode_downloads_router(runtime, permission("monitor.view"), permission("download.priority")))
    app.include_router(build_hardware_router(runtime, administrator))
    app.include_router(build_ai_subtitle_router(runtime, permission("subtitle.ai_generate"), permission("settings.manage")))
    app.include_router(build_hardsub_router(runtime, permission("subtitle.hardsub_generate")))
    app.include_router(build_bonus_router(runtime, watch_access))
    app.include_router(build_acoustic_router(runtime, watch_access, permission("settings.manage")))
    app.include_router(build_manual_rss_router(runtime, permission("subscription.rss"), limiter))
    app.include_router(build_voice_graph_router(runtime, watch_access))
    app.include_router(build_agent_ui_router(runtime, agent_service, permission("agent.use")))
    app.include_router(build_agent_memory_router(agent_service, permission("agent.use")))
    app.include_router(build_agent_steering_router(runtime, permission("agent.use"), permission("users.manage")))
    app.include_router(build_mcp_router(runtime, administrator))

    def proxy_core_manager(request: Request) -> ProxyCoreManager:
        return request.app.state.proxy_core

    app.include_router(build_proxy_core_router(runtime, administrator, proxy_core_manager))
    app.include_router(build_backup_router(runtime, administrator))
    app.include_router(build_resumable_upload_router(permission("upload.submit")))

    media_manager = permission_any("media.manage")
    diagnostics_viewer = permission_any("settings.manage", "diagnostics.view")
    quark_manager = permission_any("settings.manage", "quark.manage")

    @app.get("/health")
    @app.get("/health/live")
    async def health() -> dict[str, Any]:
        return {"ok": True, "version": __version__, "time": _now_iso()}

    @app.get("/health/ready")
    async def readiness(rt: WebRuntime = Depends(runtime)) -> JSONResponse:
        heartbeat = float(rt.repository.get_meta("worker_heartbeat") or 0)
        worker_ready = bool(heartbeat and time.time() - heartbeat <= max(300.0, rt.config.worker_poll_seconds * 10))
        ready = (
            rt.config.state_db.exists()
            and rt.compatibility_ready()
            and _websocket_transport_available()
            and (worker_ready or not rt.config.require_worker)
        )
        # VULN-009: this endpoint is unauthenticated; expose only the verdict.
        # Component/worker internals live in /api/v1/diagnostics (settings.manage).
        return JSONResponse({"ok": ready}, status_code=200 if ready else 503)

    @app.get("/api/v1/auth/state")
    async def auth_state(request: Request, rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        return rt.web_auth.public_state(_public_user(rt, request))

    def auth_response(request: Request, rt: WebRuntime, user: dict[str, Any]) -> JSONResponse:
        guest_device = str(user.get("guest_device") or "")
        token = rt.web_auth.make_guest_session(guest_device) if user.get("role") == "guest" else rt.web_auth.make_session(user)
        response = JSONResponse(rt.web_auth.public_state(user))
        secure = _request_is_https(request, config.public_https)
        response.headers.append(
            "Set-Cookie",
            _cookie_for_request(rt.web_auth.session_cookie(token), secure),
        )
        if user.get("role") == "guest" and guest_device:
            response.headers.append(
                "Set-Cookie",
                _cookie_for_request(rt.web_auth.guest_device_cookie(guest_device), secure),
            )
        return response

    app.include_router(build_guest_access_router(runtime, permission("users.manage"), auth_response))

    @app.post("/api/auth/setup")
    async def auth_setup(
        body: AuthCredentials,
        request: Request,
        rt: WebRuntime = Depends(runtime),
    ) -> JSONResponse:
        try:
            user = await asyncio.to_thread(rt.web_auth.create_first_user, body.username, body.password)
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return auth_response(request, rt, user)

    @app.post("/api/auth/login")
    async def auth_login(
        body: AuthCredentials,
        request: Request,
        rt: WebRuntime = Depends(runtime),
    ) -> JSONResponse:
        if not rt.web_auth.has_users():
            return JSONResponse({"ok": False, "error": "请先创建第一个账户"}, status_code=400)
        # VULN-003: per-(IP, username) failure lockout, the same 8/5min policy
        # the legacy UI has always enforced. Only failures consume quota.
        client_host = request.client.host if request.client else "unknown"
        lock_key = f"login-fail:{client_host}:{body.username}"
        failures = limiter.count(lock_key, 300)
        if failures >= 8:
            raise HTTPException(status_code=429, detail="失败次数过多，该账户已临时锁定，请 5 分钟后重试")
        try:
            user = await asyncio.to_thread(rt.web_auth.authenticate, body.username, body.password)
        except ValueError as exc:
            limiter.hit(lock_key)
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return auth_response(request, rt, user)

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request, rt: WebRuntime = Depends(runtime)) -> JSONResponse:
        # VULN-004: a logout revokes the presented token server-side, not just
        # the cookie. (All other sessions of that user share the epoch and are
        # revoked with it; acceptable for this deployment's scale.)
        current = _public_user(rt, request)
        if current:
            with suppress(Exception):
                await asyncio.to_thread(rt.web_auth.bump_session_epoch, str(current.get("id") or ""))
        response = JSONResponse(
            {"ok": True, "initialized": rt.web_auth.has_users(), "authenticated": False}
        )
        response.headers.append(
            "Set-Cookie",
            _cookie_for_request(
                rt.web_auth.clear_cookie(),
                _request_is_https(request, config.public_https),
            ),
        )
        return response

    @app.post("/api/v1/auth/qr/start")
    async def qr_login_start(
        request: Request,
        rt: WebRuntime = Depends(runtime),
    ) -> dict[str, Any]:
        if not rt.web_auth.has_users():
            raise HTTPException(status_code=409, detail="请先创建管理员账户")
        client_host = request.client.host if request.client else "unknown"
        allowed, retry_after = limiter.check(f"qr-start:{client_host}", 10, 5 * 60)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"二维码创建过于频繁，请在 {retry_after} 秒后重试",
            )
        service: QrLoginService = request.app.state.qr_login
        return service.start(request.headers.get("user-agent") or "")

    @app.post("/api/v1/auth/qr/inspect")
    async def qr_login_inspect(
        body: QrLoginCredentials,
        request: Request,
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        del user
        service: QrLoginService = request.app.state.qr_login
        return service.inspect(body.ticket, body.secret)

    @app.post("/api/v1/auth/qr/approve")
    async def qr_login_approve(
        body: QrLoginCredentials,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        client_host = request.client.host if request.client else "unknown"
        allowed, retry_after = limiter.check(f"qr-approve:{user.get('id')}:{client_host}", 20, 5 * 60)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"扫码确认过于频繁，请在 {retry_after} 秒后重试",
            )
        service: QrLoginService = request.app.state.qr_login
        payload = service.approve(body.ticket, body.secret, str(user.get("id") or ""))
        await write_audit(
            request, rt,
            getattr(request.state, "request_id", ""),
            str(user.get("id") or ""),
            "auth.qr.approve",
            "qr-login",
            {},
        )
        return payload

    @app.post("/api/v1/auth/qr/exchange")
    async def qr_login_exchange(
        body: QrLoginCredentials,
        request: Request,
        rt: WebRuntime = Depends(runtime),
    ) -> Response:
        allowed, retry_after = limiter.check(f"qr-exchange:{body.ticket}", 120, 5 * 60)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"登录状态检查过于频繁，请在 {retry_after} 秒后重试",
            )
        service: QrLoginService = request.app.state.qr_login
        payload = service.exchange(body.ticket, body.secret)
        if payload.get("state") != "authenticated":
            return JSONResponse(payload)
        user = payload.pop("user")
        token = rt.web_auth.make_session(user)
        response = JSONResponse(
            {
                **payload,
                "user": rt.web_auth.safe_user(user),
            }
        )
        response.headers.append(
            "Set-Cookie",
            _cookie_for_request(
                rt.web_auth.session_cookie(token),
                _request_is_https(request, config.public_https),
            ),
        )
        await write_audit(
            request, rt,
            getattr(request.state, "request_id", ""),
            str(user.get("id") or ""),
            "auth.qr.exchange",
            "qr-login",
            {},
        )
        return response

    @app.post("/api/v1/auth/qr/cancel")
    async def qr_login_cancel(
        body: QrLoginCredentials,
        request: Request,
    ) -> dict[str, Any]:
        service: QrLoginService = request.app.state.qr_login
        return service.cancel(body.ticket, body.secret)

    @app.delete("/api/v1/users/{user_id}")
    async def delete_user_account(
        user_id: str,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        actor: dict[str, Any] = Depends(permission("users.manage")),
    ) -> dict[str, Any]:
        try:
            deleted = await asyncio.to_thread(
                rt.web_auth.delete_user,
                user_id,
                str(actor.get("id") or ""),
            )
        except ValueError as exc:
            message = str(exc)
            # B1:身份域错误带稳定 code(IdentityError);保留旧文案匹配作为
            # 非 IdentityError 同文本错误的兜底。
            code = getattr(exc, "code", "")
            not_found = code == "identity.user_not_found" or (not code and message == "用户不存在")
            raise HTTPException(status_code=404 if not_found else 409, detail=message) from exc
        personal_state_cleaned = True
        try:
            rt.repository.delete_user_personal_state(user_id)
            rt.web_catalog.remove_personal_follow_state(user_id)
        except Exception:
            personal_state_cleaned = False
            LOG.exception("deleted user personal-state cleanup failed user_id=%s", user_id)
        try:
            await write_audit(
                request, rt,
                getattr(request.state, "request_id", ""),
                str(actor.get("id") or ""),
                "user.delete",
                user_id,
                {
                    "role": deleted.get("role"),
                    "personal_state_cleaned": personal_state_cleaned,
                },
            )
        except Exception:
            LOG.exception("deleted user audit write failed user_id=%s", user_id)
        return {
            "ok": True,
            "deleted_user_id": user_id,
            "personal_state_cleaned": personal_state_cleaned,
            "users": rt.web_auth.list_users(),
        }

    @app.get("/api/v1/catalog")
    def catalog(
        request: Request,
        refresh: bool = False,
        force: bool = False,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> Response:
        # VULN-006: forcing an upstream rebuild is a privileged action in the
        # legacy policy (monitor.refresh / monitor.force_refresh); align here.
        if refresh and not rt.web_auth.has_permission(user, "monitor.refresh"):
            raise HTTPException(status_code=403, detail="权限不足，无法触发刷新")
        if force and not rt.web_auth.has_permission(user, "monitor.force_refresh"):
            raise HTTPException(status_code=403, detail="权限不足，无法强制重建")
        # 快照 MB 级: deepcopy+序列化+gzip 曾同步跑在事件循环上(实测 ~216ms/次, 
        # 每个打开的页面每 60s 轮询一次)。同步端点自动进线程池, 不再阻塞事件循环; 
        # 未过期的快照版本直接回缓存的 gzip 字节, 命中时近乎零开销。
        user_id = str(user.get("id") or "")
        is_admin = bool(rt.web_auth.is_admin(user))
        accepts_gzip = prefers_gzip(request.headers)
        cacheable = accepts_gzip and not refresh and not force
        # 版本取请求开始时的快照时间戳, 读取与写入用同一值; worker 刷新落定后
        # 时间戳前进, 旧条目自然失配, 不会把过期内容泄露给下一个周期。
        revision = rt.web_catalog.revision()
        follow_rev = _catalog_follow_rev(rt, user_id)

        def build_payload() -> dict[str, Any]:
            payload = rt.web_catalog.source.snapshot(refresh_now=refresh, force_refresh=force)
            annotated = rt.web_catalog.annotate(payload, user)
            for item in annotated.get("items") or []:
                if not isinstance(item, dict):
                    continue
                item["followed"] = bool(item.get("user_followed"))
                bangumi = item.get("bangumi_tv")
                if not isinstance(bangumi, dict):
                    bangumi = {}
                subject = bangumi.get("subject")
                if not isinstance(subject, dict):
                    subject = {}
                remote = _subject_cover(item)
                cached_cover = rt.web_playback.cached_cover(remote) if remote else None
                item["cover"] = cached_cover or remote or "/static/monitor-hero.png"
            return annotated if is_admin else _redact_server_details(annotated)

        if cacheable and revision > 0:
            cached = _catalog_cache_get(user_id, is_admin, revision, follow_rev)
            if cached is not None:
                return _catalog_cached_response(cached)
            # 快照版本前进(或重启后): 先回 10 分钟内的上一版 gzip 让页面秒开,
            # 后台线程重建; 追番戳变化不在此列(追番动作必须即时反映)。
            stale = _catalog_stale_serve(user_id, is_admin, follow_rev)
            if stale is not None:
                key = (user_id, is_admin)
                with _catalog_response_cache_lock:
                    spawn = key not in _catalog_rebuild_inflight
                    _catalog_rebuild_inflight.add(key)
                if spawn:
                    def _rebuild() -> None:
                        try:
                            _catalog_cache_put(user_id, is_admin, revision, follow_rev,
                                               gzip.compress(_json_bytes(build_payload()), compresslevel=5))
                        except Exception:
                            LOG.exception("catalog background rebuild failed user=%s", user_id)
                        finally:
                            with _catalog_response_cache_lock:
                                _catalog_rebuild_inflight.discard(key)
                    threading.Thread(target=_rebuild, name="catalog-rebuild", daemon=True).start()
                response = _catalog_cached_response(stale)
                response.headers["X-Catalog-Stale"] = "1"
                return response
            final = build_payload()
            body = gzip.compress(_json_bytes(final), compresslevel=5)
            _catalog_cache_put(user_id, is_admin, revision, follow_rev, body)
            return _catalog_cached_response(body)
        return JSONResponse(build_payload())

    app.include_router(build_media_root_management_router(runtime, media_manager))

    @app.get("/api/v1/storage/mounts")
    async def storage_mounts(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        return {"ok": True, "mounts": rt.media_library.mounts()}

    @app.get("/api/v1/storage/directories")
    def storage_directories(
        path: str = "",
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        return rt.media_library.browse(path or None)

    # ---- server port: admin-configurable with guarded auto restart ----

    @app.get("/api/v1/server/port")
    def get_server_port(
        request: Request,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        del request
        configured = configured_port(rt)
        effective = configured or config.port
        return {
            "ok": True,
            "effective_port": effective,
            "configured_port": configured,
            "env_port": config.port,
            "restart_pending": bool(configured and configured != config.port),
            "helper_installed": helper_available(),
            "service_name": SERVICE_NAME,
        }

    @app.post("/api/v1/server/port")
    async def set_server_port(
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        del user
        body = await request.json()
        try:
            port = int(body.get("port"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="端口必须是数字") from exc
        if not (1 <= port <= 65535):
            raise HTTPException(status_code=422, detail="端口范围 1-65535")
        current = configured_port(rt) or config.port
        if port == current:
            return {"ok": True, "changed": False, "message": "端口未变化。"}
        if port < 1024:
            raise HTTPException(status_code=422, detail="不建议使用 1024 以下的系统端口")
        bindable, _reason = port_bindable(port)
        if not bindable:
            raise HTTPException(status_code=409, detail=f"端口 {port} 当前已被占用，无法使用。")
        prev_port = current
        save_port(rt, port)
        restart_started = spawn_apply(prev_port, port, rt.config.state_db)
        return {
            "ok": True,
            "changed": True,
            "port": port,
            "restarting": restart_started,
            "message": (
                "端口已保存，服务正在重启并切换到新端口；若 30 秒后仍无法访问，会自动回滚到原端口。"
                if restart_started
                else "端口已保存，但自动重启助手未安装：请由管理员手动执行 systemctl restart "
                     f"{server_port_service_name()} 后生效。"
            ),
        }

    async def proxy_body(request: Request) -> dict[str, Any]:
        try:
            value = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="请求体必须为有效 JSON") from exc
        if not isinstance(value, dict):
            raise HTTPException(status_code=422, detail="请求体必须为对象")
        return value

    @app.get("/api/v1/settings/proxy")
    def proxy_settings_get(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        return request.app.state.proxy_settings.public()

    @app.put("/api/v1/settings/proxy")
    async def proxy_settings_put(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        body = await proxy_body(request)
        try:
            return await asyncio.to_thread(request.app.state.proxy_settings.save, body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/settings/proxy/test")
    async def proxy_settings_test(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        body = await proxy_body(request)
        target = body.pop("target", "bangumi")
        try:
            return await asyncio.to_thread(request.app.state.proxy_settings.test, body, target)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/settings/proxy/import-legacy")
    def proxy_settings_import(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        try:
            return request.app.state.proxy_settings.import_legacy()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ---- 首次安装引导: 完成度聚合 + qB 连接探测 ----

    @app.get("/api/v1/setup/status")
    def setup_status(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        """首装向导据此判断还差哪几步; 只回布尔与计数, 不回任何密钥明文。"""
        data = rt.configuration.private_payload()
        # Bind each get() once before isinstance narrowing: repeating the call
        # inside the condition defeats mypy narrowing (strict gate, 2026-10-11).
        raw_services = data.get("services")
        services = raw_services if isinstance(raw_services, dict) else {}
        qb_url = str(services.get("qb_url") or "").strip()
        raw_ai = data.get("ai")
        ai = raw_ai if isinstance(raw_ai, dict) else {}
        raw_providers = ai.get("providers")
        providers = raw_providers if isinstance(raw_providers, list) else []

        def _provider_ready(card: Any) -> bool:
            # 出厂自带 DeepSeek 地址+模型模板(无 key, 不可用), 不算已配置。
            return (
                isinstance(card, dict)
                and bool(str(card.get("base_url") or "").strip())
                and bool(str(card.get("model") or "").strip())
                and bool(str(card.get("api_key") or "").strip())
            )

        ai_configured = any(_provider_ready(card) for card in providers) or all(
            bool(str(ai.get(key) or "").strip()) for key in ("base_url", "model", "api_key")
        )
        media_root_count = 0
        if rt.media_library is not None:
            with suppress(Exception):
                media_root_count = len(rt.media_library.repository.list_roots())
        media_ready = media_root_count > 0
        qb_configured = bool(qb_url)
        return {
            "ok": True,
            "initialized": rt.web_auth.has_users(),
            "media_ready": media_ready,
            "media_root_count": media_root_count,
            "qb_configured": qb_configured,
            "qb_url": qb_url,
            "ai_configured": ai_configured,
            "done": qb_configured and media_ready,
        }

    @app.post("/api/v1/settings/test-qb")
    async def test_qb_connection(
        body: QbConnectionTest,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        """按提交值(留空回落已保存配置)探测 qBittorrent: 登录 + 版本握手。
        与 QbClient 同款直连语义(ProxyHandler({}), qB 流量绝不走代理)。"""
        services = rt.configuration.private_payload().get("services")
        services = services if isinstance(services, dict) else {}
        url = str(body.qb_url or services.get("qb_url") or "").strip().rstrip("/")
        if not url:
            raise HTTPException(status_code=400, detail="请先填写 qBittorrent 地址")
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="qBittorrent 地址需以 http:// 或 https:// 开头")
        username = str(body.qb_username if body.qb_username.strip() else services.get("qb_username") or "")
        password = str(body.qb_password or services.get("qb_password") or "")
        started = time.perf_counter()

        def probe() -> str:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            )
            login_req = urllib.request.Request(
                f"{url}/api/v2/auth/login",
                data=urllib.parse.urlencode({"username": username, "password": password}).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            with opener.open(login_req, timeout=8) as resp:
                if "Ok" not in resp.read().decode("utf-8", "replace"):
                    raise RuntimeError("登录被拒绝，请核对地址、用户名与密码")
            with opener.open(urllib.request.Request(f"{url}/api/v2/app/version"), timeout=8) as resp:
                return resp.read().decode("utf-8", "replace").strip()

        try:
            version = await asyncio.to_thread(probe)
        except urllib.error.URLError as exc:
            reason = exc.reason if isinstance(exc.reason, BaseException) else exc
            raise HTTPException(status_code=400, detail=f"qB 连接失败：{reason}") from None
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"qB 连接失败：{exc}") from None
        return {"ok": True, "version": version, "elapsed_ms": int((time.perf_counter() - started) * 1000)}

    @app.get("/api/v1/server/proxy")
    def get_builtin_proxy(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        return {"ok": True, "enabled": False, "running": False, "deprecated": True,
                "message": "本机监听已停用，请使用代理与网络设置", "settings_url": "/api/v1/settings/proxy"}

    @app.post("/api/v1/server/proxy")
    async def set_builtin_proxy(request: Request, _user: dict[str, Any] = Depends(administrator)) -> Any:
        body = await proxy_body(request)
        if type(body.get("enabled")) is not bool:
            raise HTTPException(status_code=422, detail="enabled 必须为布尔值")
        if body["enabled"]:
            raise HTTPException(status_code=410, detail="本机监听已停用，请在代理与网络中配置上游服务器")
        manager = request.app.state.builtin_proxy
        await asyncio.to_thread(manager.stop)
        await asyncio.to_thread(manager.save_settings, {"enabled": False, "allow_lan": False})
        return {"ok": True, "status": {"enabled": False, "running": False, "deprecated": True}}

    @app.post("/api/v1/media-roots/{root_id:int}/scan")
    async def scan_media_root(
        root_id: int,
        full: bool = False,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        job = rt.media_library.enqueue_scan([root_id], full=full, owner=user)
        return {"ok": True, "job": job}

    @app.post("/api/v1/media-roots/scan-all")
    async def scan_all_media_roots(
        full: bool = False,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        root_ids = [int(row["id"]) for row in rt.media_library.repository.list_roots(enabled_only=True)]
        return {"ok": True, "job": rt.media_library.enqueue_scan(root_ids, full=full, owner=user)}

    @app.post("/api/v1/media-roots/rescrape-all")
    async def rescrape_all_media_roots(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        """全部重新刮削: 后台逐条 force 重刮, 不做文件扫描。"""
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        root_ids = [int(row["id"]) for row in rt.media_library.repository.list_roots(enabled_only=True)]
        return {"ok": True, "job": rt.media_library.enqueue_scan(
            root_ids, full=False, rescrape_only=True, owner=user)}

    @app.get("/api/v1/scrape/reviews")
    async def scrape_reviews(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        return {
            "ok": True,
            "items": rt.media_library.repository.list_reviews(),
            "providers": rt.media_library.metadata_provider_status(),
        }

    @app.post("/api/v1/scrape/reviews/{item_id:int}/resolve")
    def resolve_scrape_review(
        item_id: int,
        body: ScrapeReviewResolve,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        item = rt.media_library.repository.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="待确认媒体不存在")
        if body.action == "rescrape":
            result = rt.media_library.scrape_item(item_id, force=True)
        elif body.action == "ignore":
            result = rt.media_library.repository.apply_item_metadata(
                item_id,
                {"title": item.get("folder_name") or item.get("title"), "metadata": item.get("metadata") or {}},
                state="ignored",
                confidence=0,
            )
        elif body.candidate_id:
            try:
                result = rt.media_library.resolve_candidate(body.candidate_id, expected_item_id=item_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="候选已经处理或不存在") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif body.provider and body.provider_id:
            try:
                result = rt.media_library.resolve_provider_id(item_id, body.provider, body.provider_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="待确认媒体不存在") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        else:
            raise HTTPException(status_code=422, detail="请选择一个刮削候选")
        rt.media_library.sync_review_jobs()
        return {"ok": True, "item": result}

    @app.post("/api/v1/series-reviews/{pair_key}/resolve")
    async def resolve_series_review(
        pair_key: str,
        body: SeriesReviewResolve,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        try:
            return rt.media_library.resolve_series_review(pair_key, body.same_series)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="系列归组请求无效") from exc

    @app.post("/api/v1/library/{library_key}/rescrape")
    def rescrape_library_item(
        library_key: str,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        item = rt.media_library.repository.get_item_by_library_key(library_key)
        if not item:
            raise HTTPException(status_code=404, detail="仅扫描媒体条目支持重新刮削")
        result = rt.media_library.scrape_item(int(item["id"]), force=True)
        rt.media_library.sync_review_jobs()
        return {"ok": True, "item": result}

    @app.patch("/api/v1/library/{library_key}/metadata")
    async def patch_library_metadata(
        library_key: str,
        body: LibraryManualMetadata,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        """手动刮削覆盖: 番剧 ID 重绑/名称/原名/年份; 空/0 值 = 清除该字段。"""
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        try:
            item = rt.media_library.apply_manual_metadata(library_key, body.model_dump(exclude_none=True))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="媒体条目不存在") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "item": item}

    @app.post("/api/v1/library/{library_key}/cover")
    async def upload_library_cover(
        library_key: str,
        request: Request,
        filename: str = "",
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        """上传自定义封面(JPG/PNG/WebP, 8MB 内), 存 static/media-covers 并挂 manual.cover。"""
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        declared = int(request.headers.get("Content-Length") or 0)
        if declared <= 0 or declared > 8 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="封面需在 8MB 以内")
        content = await request.body()
        if len(content) != declared:
            raise HTTPException(status_code=400, detail="上传内容不完整")
        try:
            item = rt.media_library.apply_manual_metadata(library_key, {}, cover=(filename, content))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="媒体条目不存在") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "item": item}

    @app.post("/api/v1/metadata/tmdb/test")
    def test_tmdb(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        return rt.media_library.tmdb.test()

    @app.get("/api/v1/downloads/active")
    async def downloads_active(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(permission("monitor.view")),
    ) -> dict[str, Any]:
        """任务页下载概览: 所有下载中/等待中的集, 聚合各自 qB 进度。

        一次 qb.torrents() 拿全部实时种子, 与快照里每集缓存的 qb_tasks 按
        hash join(不做逐文件解析——概览允许同种子各集共享种子进度, 详情页
        才做文件级精确)。失败返回空列表, 不影响任务页其余部分。
        """
        rows = await asyncio.to_thread(_downloads_active_cached, rt)
        return {"ok": True, "items": rows, "updated_at": _now_iso()}

    app.include_router(build_account_email_router(
        runtime, current_user, permission, limiter, lambda request: _request_is_https(request, config.public_https),
    ))

    app.include_router(build_watch_progress_router(runtime, current_user))

    app.include_router(build_watch_room_router(permission("monitor.view"), limiter))
    app.include_router(build_app_release_router(config.app_releases_dir, permission("monitor.view")))

    @app.get("/api/v1/media/image")
    async def feature_image(url: str, purpose: str, size: int | None = None, rt: WebRuntime = Depends(runtime),
                            _user: dict[str, Any] = Depends(current_user)) -> Response:
        from .api.image_response import feature_image_response
        return await feature_image_response(rt.images, url, purpose, size)

    app.include_router(build_bangumi_router(runtime, current_user))

    @app.get("/api/v1/library/{bangumi_id}/episodes")
    def episode_catalog(
        bangumi_id: int,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        del user
        persisted, _generated_at = rt.repository.load_status()
        if isinstance(persisted, dict) and persisted.get("items") is not None:
            # 播放页/剧集列表链路: 富化结果按版本缓存, 5 秒内重复请求不再重算。
            revision = (_generated_at, rt.repository.media_revision())
            payload = (rt.media_library.enrich_cached(persisted, revision) if rt.media_library is not None and revision else
                       rt.media_library.enrich_catalog(persisted) if rt.media_library is not None else persisted)
        else:
            payload = rt.web_catalog.source.snapshot(refresh_now=False, force_refresh=False)
        item = next((row for row in (payload or {}).get("items") or [] if int(row.get("id") or 0) == bangumi_id), None)
        if not item:
            raise HTTPException(status_code=404, detail="番剧不存在")
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        subject_id = int(subject.get("id") or 0)
        details = rt.web_playback.episodes(subject_id) if subject_id else []
        display_details = rt.download_status.display_numbering(
            [row for row in details if int(row.get("type") or 0) == 0],
        )
        display_by_episode = {row["official_episode"]: row["display_episode"] for row in display_details}
        cover_remote = _subject_cover(item)
        cover = rt.web_playback.cached_cover(cover_remote) if cover_remote else None
        detail_by_episode: dict[tuple[str, float], dict[str, Any]] = {}
        for detail in details:
            number = _episode_number(detail.get("sort") if detail.get("sort") is not None else detail.get("ep"))
            if number is not None:
                kind = "sp" if int(detail.get("type") or 0) == 1 else "tv"
                if int(detail.get("type") or 0) in {0, 1}:
                    detail_by_episode[(kind, number)] = detail
        rows = []
        status_groups = [
            ("tv", item.get("episode_statuses") or []),
            ("sp", item.get("special_episode_statuses") or []),
        ]
        for kind, statuses in status_groups:
            for episode in statuses:
                number = _episode_number(episode.get("episode"))
                if number is None:
                    continue
                official_number = episode.get("official_episode") or number
                detail = detail_by_episode.get((kind, official_number)) or {}
                display_number = episode.get("display_episode") or (display_by_episode.get(official_number, number) if kind == "tv" else number)
                # Decimal specials (10.5) resolve candidates through the same
                # epsilon matching as integer episodes.
                candidates = rt.web_playback.candidates(item, number, kind)
                files = [
                    {"index": int(row.get("index") or 0), "size": int(row.get("size") or 0)}
                    for row in candidates
                ]
                if not files:
                    files = [
                        {"index": int(row.get("index") or 0), "size": int(row.get("size") or 0)}
                        for row in episode.get("video_files") or []
                        if isinstance(row, dict)
                    ]
                image_remote = str(episode.get("image") or "")
                image = rt.web_playback.cached_cover(image_remote) if image_remote else ""
                # 刮削缺失/该集未匹配时回退到本地原始文件名, 不再显示空洞的「第 N 集」。
                local_file_name = next(
                    (
                        str(row.get("name") or "")
                        for row in episode.get("video_files") or []
                        if isinstance(row, dict) and row.get("name")
                    ),
                    "",
                )
                resolved_name = (
                    detail.get("name_cn") or detail.get("name") or episode.get("title")
                    or (Path(local_file_name).stem if local_file_name else "")
                )
                rows.append({
                    "episode": number,
                    "display_episode": display_number, **({"episode_end": episode["episode_end"]} if "episode_end" in episode else {}),
                    "official_episode": official_number,
                    "kind": kind,
                    "status": episode.get("status") or "unknown",
                    "name": resolved_name or (f"SP {display_number:g}" if kind == "sp" else f"第 {display_number:g} 集"),
                    # B2 目录码: 无任何元数据时的兜底集名(tv/sp), 前端按码渲染各语言。
                    "name_fallback": None if resolved_name else kind,
                    "name_original": detail.get("name") or episode.get("original_title") or "",
                    "airdate": detail.get("airdate") or episode.get("airdate") or episode.get("official_airdate"),
                    "description": detail.get("desc") or "",
                    "playable": bool(episode.get("status") == "complete" and files),
                    "file": int(files[0].get("index") or 0) if files else 0,
                    "thumbnail": image or (f"/api/v1/library/{bangumi_id}/episodes/{number:g}/thumbnail?file={int(files[0].get('index') or 0)}&kind={kind}&v=2" if files else cover or cover_remote),
                })
        rows.sort(key=lambda row: (row["kind"] != "tv", row["display_episode"], row["episode"]))
        return {
            "ok": True,
            "cover": cover or cover_remote,
            "series_key": item.get("series_key"),
            "series_title": item.get("series_title") or item.get("title"),
            "installment_kind": item.get("installment_kind") or "tv",
            "installment_label": item.get("installment_label") or f"第 {int(item.get('season') or 1)} 季",
            "series_entries": item.get("series_entries") or [],
            "items": rows,
        }

    @app.get("/api/v1/library/{bangumi_id}/cast")
    async def library_cast(
        bangumi_id: int,
        request: Request,
        user: dict[str, Any] = Depends(watch_access),
    ) -> JSONResponse:
        del user
        service: BangumiCreditsService = request.app.state.credits
        try:
            payload = await asyncio.to_thread(service.cast, bangumi_id, fetch=True)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=300, stale-while-revalidate=86400"},
        )

    @app.get("/api/v1/library/{bangumi_id}/staff")
    async def library_staff(
        bangumi_id: int,
        request: Request,
        user: dict[str, Any] = Depends(watch_access),
    ) -> JSONResponse:
        del user
        service: BangumiCreditsService = request.app.state.credits
        try:
            payload = await asyncio.to_thread(service.staff, bangumi_id, fetch=True)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=300, stale-while-revalidate=86400"},
        )

    @app.get("/api/v1/people/{person_id}/works")
    async def person_works(
        person_id: int,
        request: Request,
        user: dict[str, Any] = Depends(watch_access),
    ) -> JSONResponse:
        del user
        service: BangumiCreditsService = request.app.state.credits
        payload = await asyncio.to_thread(service.person_works, person_id, fetch=True)
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=300, stale-while-revalidate=86400"},
        )

    @app.get("/api/v1/library/{bangumi_id}/episodes/{episode}/thumbnail")
    def episode_thumbnail(
        bangumi_id: int,
        episode: float, request: Request,
        file: int = 0,
        width: int = 640,
        kind: str = "tv",
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> Response:
        from .api.image_response import episode_thumbnail_response
        try:
            target = rt.thumbnails.render(bangumi_id, episode, file, width, kind)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="视频文件不存在") from exc
        except MediaStorageHang:
            raise HTTPException(status_code=503, detail="媒体文件暂时无法读取（存储无响应），请稍后重试") from None
        except MediaStorageBusy:
            raise HTTPException(status_code=503, detail="媒体正在准备，请稍后重试") from None
        except ThumbnailUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return episode_thumbnail_response(request, target)

    app.include_router(build_preferences_router(runtime, current_user, permission))

    app.include_router(build_ui_fonts_router(runtime, permission))

    @app.get("/api/v1/jobs")
    # Sync endpoint: the job service takes the store lock for a consistent
    # read; cleanup persistence happens on a background thread, never inline.
    def jobs(rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return _job_service(rt).queries.list_for_user(JobActor.from_user(user))

    @app.post("/api/v1/jobs/action")
    def job_action(
        action: JobAction,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        return _job_service(rt).control.job_action(action.model_dump(), JobActor.from_user(user))

    @app.get("/api/v1/jobs/{job_id}/agent-trace")
    def job_agent_trace(
        job_id: str,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        # 任务列表「查看 AI 过程」: 还原 agent 下载/找番任务的思维链与检索
        # 过程。属主校验在 build_agent_job_trace 内完成(越权抛 ValueError)。
        from .services.agent import _redact_trace_text
        from .services.agent_trace import build_agent_job_trace

        # 内部 get(含 payload/owner_id, 与 AgentService._reconcile_run 同一
        # 读取口); 属主校验在 build_agent_job_trace 内完成。
        if rt.jobs is None:
            raise HTTPException(status_code=503, detail="任务服务未初始化")
        job = rt.jobs.agent.queries.get(job_id)
        if not isinstance(job, dict):
            raise HTTPException(status_code=404, detail="任务不存在")
        try:
            trace = build_agent_job_trace(
                job,
                repository=rt.repository,
                cache=rt.cache,
                viewer_id=str(user.get("id") or ""),
                # current_user 给的是 DB 原始行(只有 role, 无 is_admin 键),
                # .get("is_admin") 恒 False——管理员视图被静默降级
                # (安全扫描 2026-10-26 SEC-05)。
                viewer_is_admin=rt.web_auth.is_admin(user),
                redact=_redact_trace_text,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return {"ok": True, **trace}

    @app.get("/api/v1/notifications")
    def notifications(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        return rt.notifications.list(user)

    @app.post("/api/v1/notifications/read")
    def notifications_read(
        body: NotificationRead,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        return rt.notifications.read(body.model_dump(), user)

    @app.get("/api/v1/push/status")
    def push_status(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        """客户端推送注册状态 + 厂商通道就绪标志 + (管理员)密钥配置脱敏视图。"""
        from .services.vendor_push import any_provider_configured, redacted_push_config

        user_id = str(user.get("id") or "")
        config = rt.web_push.config()
        payload: dict[str, Any] = {
            "ok": True,
            "registration": rt.web_push.registration(user_id),
            # 全用户可见: 服务端厂商推送通道已配置(客户端据此呈现"厂商推送可用")。
            "server_ready": any_provider_configured(config),
        }
        if rt.web_auth.is_admin(user):
            payload["providers"] = redacted_push_config(config)
        return payload

    @app.post("/api/v1/push/register")
    def push_register(
        body: PushRegister,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        """厂商推送 SDK 拿到 regId 后注册到当前用户(每用户单通道, 后注册覆盖)。"""
        user_id = str(user.get("id") or "")
        record = rt.web_push.register(user_id, body.provider, body.reg_id)
        return {"ok": True, "registration": record}

    @app.post("/api/v1/push/unregister")
    def push_unregister(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        rt.web_push.unregister(str(user.get("id") or ""))
        return {"ok": True}

    @app.post("/api/v1/settings/push")
    def settings_push(
        patch: PushConfigPatch,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        """管理员配置厂商推送密钥; 空串=保留, null=清除; 响应永远脱敏。"""
        from .services.vendor_push import redacted_push_config

        rt.web_push.save_config(patch.model_dump(exclude_none=True, exclude_unset=True))
        return {"ok": True, "providers": redacted_push_config(rt.web_push.config())}

    @app.post("/api/v1/agent/threads")
    async def create_agent_thread(
        body: AgentThreadCreate,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        thread = service.create_thread(str(user.get("id") or ""), body.title)
        return {"ok": True, "thread": thread}

    @app.get("/api/v1/agent/threads")
    async def list_agent_threads(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return {"ok": True, "threads": rt.repository.list_agent_threads(str(user.get("id") or ""))}

    @app.get("/api/v1/agent/threads/{thread_id}")
    async def get_agent_thread(
        thread_id: str,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return service.thread_payload(thread_id, str(user.get("id") or ""))

    @app.post("/api/v1/agent/threads/{thread_id}/messages")
    async def create_agent_message(
        thread_id: str,
        body: AgentMessageCreate,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return service.enqueue(
            user,
            body.content,
            thread_id=thread_id,
            action_key=body.client_action_key,
            local_search=body.local_search,
        )

    @app.post("/api/v1/discover/ai-search")
    async def discover_ai_search(
        body: AgentDiscoverRequest,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return service.enqueue(
            user,
            body.content,
            thread_id=body.thread_id,
            action_key=body.client_action_key,
            local_search=body.local_search,
            images=list(body.images),
        )

    @app.get("/api/v1/agent/vision")
    async def agent_vision_capability(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return {"ok": True, **service.vision_capability()}

    @app.get("/api/v1/agent/memory")
    async def get_agent_memory(
        service: AgentService = Depends(agent_service),
        _user: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        # 全局记忆为所有对话共享; 按隐私要求管理员可随时查看全文。
        return {"ok": True, "memory": service.get_global_memory()}

    @app.delete("/api/v1/agent/memory")
    async def clear_agent_memory(
        service: AgentService = Depends(agent_service),
        _user: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        service.clear_global_memory()
        return {"ok": True}

    @app.post("/api/v1/agent/vision/probe")
    async def agent_vision_probe(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        result = await asyncio.to_thread(service.probe_vision)
        return {"ok": True, **result}

    @app.get("/api/v1/agent/images/{image_id}")
    async def get_agent_image(
        image_id: str,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
        rt: WebRuntime = Depends(runtime),
    ) -> Response:
        data_url = service.get_agent_image(
            image_id,
            str(user.get("id") or ""),
            # DB 原始行无 is_admin 键, 同 SEC-05: 用真实判定。
            is_admin=rt.web_auth.is_admin(user),
        )
        if not data_url:
            raise HTTPException(status_code=404, detail="图片不存在或已过期")
        try:
            header, encoded = data_url.split(",", 1)
            media_type = header[5:].split(";", 1)[0] or "image/jpeg"
            payload = base64.b64decode(encoded)
        except (ValueError, TypeError):
            raise HTTPException(status_code=404, detail="图片数据无效") from None
        return Response(content=payload, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/v1/agent/runs/{run_id}")
    async def get_agent_run(
        run_id: str,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        run = service.get_run(run_id, str(user.get("id") or ""))
        if not run:
            raise HTTPException(status_code=404, detail="Agent 任务不存在")
        return {"ok": True, "run": run}

    @app.get("/api/v1/agent/runs")
    async def list_agent_runs(
        limit: int = 20,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "runs": service.list_runs(str(user.get("id") or ""), max(1, min(limit, 100))),
        }

    @app.post("/api/v1/agent/runs/{run_id}/cancel")
    async def cancel_agent_run(
        run_id: str,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        owner_id = str(user.get("id") or "")
        run = rt.repository.get_agent_run(run_id, owner_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent 任务不存在")
        if run.get("status") not in ACTIVE_RUN_STATES:
            return {"ok": False, "cancel_failed": True, "message": "任务已经完成，无法取消", "run": run}
        job_id = str(run.get("job_id") or "")
        if job_id:
            result = await asyncio.to_thread(
                _job_service(rt).control.job_action, {"job_id": job_id, "action": "cancel"}, JobActor.from_user(user)
            )
        else:
            result = {"ok": True, "canceled": True}
        if result.get("canceled"):
            rt.repository.update_agent_run(run_id, status="canceled", completed_at=time.time())
        return {**result, "run": rt.repository.get_agent_run(run_id, owner_id)}

    app.include_router(build_quark_router(runtime, agent_service, quark_manager))

    app.include_router(build_pikpak_router(agent_service, permission))

    @app.post("/api/v1/agent/actions/confirm")
    async def confirm_agent_action(
        body: AgentActionConfirm,
        service: AgentService = Depends(agent_service),
        # 路由层只保留 agent.use 门禁; 业务权限按提案类型在 service 内校验
        # (订阅类→subscription.create, 重下/换源→download.retry), 避免一刀切
        # 的 subscription.create 与 retry 工具自身门禁不一致 (VULN-036)。
        user: dict[str, Any] = Depends(permission("agent.use")),
    ) -> dict[str, Any]:
        return service.confirm_action(user, body.run_id, body.proposal_id)

    @app.post("/api/v1/subscriptions")
    async def subscribe(
        body: SubscriptionRequest,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(permission("subscription.create")),
    ) -> dict[str, Any]:
        payload = body.model_dump()
        # The legacy domain calls this mode auto_select. Keep the modern
        # quick_auto contract while translating at the boundary.
        payload["auto_select"] = body.quick_auto
        if not body.quick_auto and body.subgroup_id is None:
            raise HTTPException(status_code=400, detail="手动追番必须选择字幕组")
        if body.allow_duplicate and not rt.web_auth.has_permission(user, "subscription.duplicate"):
            raise HTTPException(status_code=403, detail="权限不足，请联系管理员升级权限")
        payload["filters"] = ",".join(item.strip() for item in body.filters if item.strip())
        payload["duplicate_confirmed"] = body.allow_duplicate
        payload["_allow_duplicate_subscription"] = body.allow_duplicate
        # 任务创建走任务域服务; 记录追番关注是旧核心的领域能力(非任务管理),
        # 执行仍由 worker 经 LegacyJobExecutionAdapter 调旧执行函数。
        return submit_subscribe_job(
            _job_service(rt).submission,
            payload,
            user,
            record_follow=rt.subscriptions.record_follow,
            start_executor=None,
        )

    @app.get("/api/v1/events")
    async def events(request: Request, rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)) -> StreamingResponse:
        user_id = str(user.get("id") or "")
        with _SSE_LOCK:
            open_streams = _SSE_CONNECTIONS.get(user_id, 0)
            if open_streams >= _SSE_CONNECTION_LIMIT:
                raise HTTPException(status_code=429, detail="事件流连接数已达上限")
            _SSE_CONNECTIONS[user_id] = open_streams + 1

        actor = JobActor.from_user(user)

        async def generate() -> AsyncIterator[bytes]:
            try:
                last = ""
                started = time.monotonic()
                while not await request.is_disconnected() and time.monotonic() - started < 1500:
                    # The job service takes the store lock for a consistent
                    # read; run it in a thread so the SSE tick can never stall
                    # the loop.
                    payload = await asyncio.to_thread(_job_service(rt).queries.list_for_user, actor)
                    current = json.dumps(payload.get("jobs") or [], ensure_ascii=False, sort_keys=True)
                    if current != last:
                        last = current
                        yield f"event: jobs\ndata: {current}\n\n".encode()
                    else:
                        yield b": keepalive\n\n"
                    await asyncio.sleep(2)
                yield f"event: close\ndata: {json.dumps({'user_id': user_id})}\n\n".encode()
            finally:
                with _SSE_LOCK:
                    remaining = _SSE_CONNECTIONS.get(user_id, 1) - 1
                    if remaining <= 0:
                        _SSE_CONNECTIONS.pop(user_id, None)
                    else:
                        _SSE_CONNECTIONS[user_id] = remaining

        return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/diagnostics")
    async def diagnostics(
        rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(diagnostics_viewer)
    ) -> dict[str, Any]:
        del user
        payload, generated_at = rt.repository.load_status()
        return {
            "ok": True,
            "version": __version__,
            "database": str(rt.config.state_db),
            "journal_mode": "WAL",
            "status_cached": bool(payload),
            "status_age_seconds": max(0, time.time() - generated_at) if generated_at else None,
            "compatibility_url": "internal",
            "worker_lease": rt.repository.get_meta("worker_heartbeat"),
        }

    app.include_router(build_audit_router(runtime, diagnostics_viewer))

    async def compatibility_contract(request: Request) -> Response:
        # Route parameters cannot widen the finite contract registry.
        if not is_declared_path(request.url.path):
            return await unknown_api(request)
        rt: WebRuntime = request.app.state.runtime
        client: httpx.AsyncClient = request.app.state.compat_client
        query = request.url.query
        url = f"{rt.compatibility_url}{request.url.path}"
        if query:
            url += f"?{query}"
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in HOP_BY_HOP | {"host", "content-encoding"}
        }
        headers["x-request-id"] = request.state.request_id
        external_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if external_host:
            headers["host"] = external_host.split(",", 1)[0].strip()
        content: Any = None
        if request.method not in {"GET", "HEAD"}:
            content = request.stream()
        upstream_request = client.build_request(request.method, url, headers=headers, content=content)
        try:
            upstream = await client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            LOG.warning(
                "compatibility transport interrupted method=%s path=%s error=%s",
                request.method,
                request.url.path,
                type(exc).__name__,
            )
            return JSONResponse(
                {
                    "ok": False,
                    "error": "compatibility_service_interrupted",
                    "message": "上传处理连接提前中断，请重新打开剧集操作后重试；系统不会使用未完成的临时文件覆盖媒体。",
                },
                status_code=502,
            )
        response_headers = _safe_headers(upstream.headers)
        content_type = str(upstream.headers.get("content-type") or "").lower()
        try:
            content_length = max(0, int(upstream.headers.get("content-length") or 0))
        except (TypeError, ValueError):
            content_length = 0
        buffer_small_response = (
            content_type.startswith(("application/json", "text/"))
            and (content_length <= 2 * 1024 * 1024 or content_length == 0)
        )
        if buffer_small_response:
            try:
                body = await upstream.aread()
            except httpx.HTTPError as exc:
                await upstream.aclose()
                LOG.warning(
                    "compatibility response interrupted method=%s path=%s error=%s",
                    request.method,
                    request.url.path,
                    type(exc).__name__,
                )
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "compatibility_response_interrupted",
                        "message": "兼容服务响应提前中断，请重试当前操作。",
                    },
                    status_code=502,
                )
            await upstream.aclose()
            response = Response(content=body, status_code=upstream.status_code, headers=response_headers)
        else:
            response = StreamingResponse(
                upstream.aiter_raw(),
                status_code=upstream.status_code,
                headers=response_headers,
                background=BackgroundTask(upstream.aclose),
            )
        secure_cookie = _request_is_https(request, config.public_https)
        for cookie in upstream.headers.get_list("set-cookie"):
            response.headers.append("Set-Cookie", _cookie_for_request(cookie, secure_cookie))
        return response

    for contract_path in (*EXACT_PATHS, *PATTERN_PATHS):
        methods = ("GET", "HEAD") if contract_path.startswith("/static/") else COMPATIBILITY_METHODS
        app.add_api_route(contract_path, compatibility_contract, methods=list(methods), include_in_schema=False)

    @app.api_route("/api/{path:path}", methods=list(COMPATIBILITY_METHODS), include_in_schema=False)
    async def unknown_api(request: Request) -> Response:
        # This is a terminal response policy, with no executor or domain lookup
        # other than authentication. Keep the historical unknown-path contract.
        if request.method == "HEAD":
            return Response(status_code=404, media_type="text/plain")
        if request.method not in {"GET", "POST"}:
            return Response(unsupported_method_body(request.method), status_code=501,
                            headers={"Content-Type": "text/html;charset=utf-8"})
        rt: WebRuntime = request.app.state.runtime

        def json_terminal(payload: dict[str, Any], status: int) -> Response:
            return Response(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
                            status_code=status, headers={"Content-Type": "application/json; charset=utf-8",
                                                       "Cache-Control": "no-store"})

        external_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        if request.method == "POST" and not same_origin_post_allowed(
                external_host, request.headers.get("origin"), request.headers.get("referer")):
            return json_terminal({"ok": False, "error": "cross-origin POST rejected"}, 403)
        if not _public_user(rt, request):
            return json_terminal({"ok": False, "error": "authentication required", "auth_required": True,
                                  "initialized": rt.web_auth.has_users()}, 401)
        return Response("not found", status_code=404, media_type="text/plain", headers={"Cache-Control": "no-store"})

    @app.get("/legacy-entry")
    async def legacy_entry(
        request: Request,
        target: str = "subtitles",
        bangumi_id: int | None = None,
        episode: str | None = None,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> Response:
        del request, target, bangumi_id, episode, rt, user
        return JSONResponse(
            {"ok": False, "error": "legacy_ui_removed", "message": "旧版界面已停用，请使用新版对应功能。"},
            status_code=410,
        )

    @app.head("/legacy")
    @app.get("/legacy")
    async def legacy_page(request: Request) -> Response:
        del request
        return JSONResponse(
            {"ok": False, "error": "legacy_ui_removed", "message": "旧版界面已停用。"},
            status_code=410,
        )

    app.include_router(build_spa_router(config.frontend_dist))

    return app


app = create_app()


def run() -> None:
    config = AppConfig.from_env()
    # Admin-configured port (services.server_port) wins over the env default
    # once set; the systemd unit is kept in sync by the server-port helper.
    port = read_persisted_port_from_db(config.state_db) or config.port
    uvicorn.run(
        "ab_monitor.main:app",
        host=config.host,
        port=port,
        workers=1,
        proxy_headers=True,
        timeout_graceful_shutdown=12,
    )


if __name__ == "__main__":
    run()
