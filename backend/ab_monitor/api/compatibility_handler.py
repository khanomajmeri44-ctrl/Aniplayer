"""Historical HTTP contracts implemented by declared modern domain bindings.

This module owns only HTTP parsing, authentication, response and streaming rules.
It does not load the standalone core or construct/retain a Monitor.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import http.server
import json
import logging
import math
import mimetypes
import re
import shutil
import threading
import time
import traceback
import urllib.parse
from typing import Any, ClassVar, cast

from ..capabilities.web import WebAuthCapabilities
from ..configuration.effective import limited_settings_payload
from ..identity.policy import DEFAULT_USER_PERMISSIONS, PERMISSION_GROUPS, PERMISSION_TREE
from ..media_storage import SubtitleSnapshotChanged
from ..persistence.clock import now_iso
from ..playback.files import PlaybackSourceChanged
from ..playback.font_rules import FontConflictError
from ..playback.request_timing import playback_headers_ready, playback_trace
from ..uploads.rules import UploadSizeMismatchError
from .compatibility_ports import CompatibilityCapabilities
from .guest_policy import GUEST_FORBIDDEN_DETAIL, guest_request_allowed
from .hls_stream import serve_hls_artifact
from .http_rules import (
    ERROR_RESPONSE_TEMPLATE,
    redact_server_details,
    same_origin_post_allowed,
    scrub_internal_payload,
)
from .subtitle_vtt import send_subtitle_vtt
from .transcode_start import start_transcode
from .upload_compat_params import parse_compat_upload_params
from .video_metadata import read_subtitle_vtt, serve_metadata
from .video_stream import serve_video as serve_original_video

APP_VERSION = "0.1.1"


def json_response(
    handler: CompatibilityHandler,
    payload: Any,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> None:
    if status >= 400:
        payload = scrub_internal_payload(payload, handler.services.private_paths())  # VULN-014
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    for key, value in (headers or {}).items():
        handler.send_header(key, value)
    handler.send_header("Content-Length", str(len(data)))
    playback_headers_ready(status)
    handler.end_headers()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        handler.wfile.write(data)


def text_response(
    handler: CompatibilityHandler,
    body: str,
    content_type: str = "text/html; charset=utf-8",
    status: int = 200,
    headers: dict[str, str] | None = None,
    *,
    include_body: bool = True,
) -> None:
    data = body.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    playback_headers_ready(status)
    handler.end_headers()
    if include_body:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            handler.wfile.write(data)


class CompatibilityHandler(http.server.BaseHTTPRequestHandler):
    services: CompatibilityCapabilities
    error_message_format = ERROR_RESPONSE_TEMPLATE

    @property
    def web_auth(self) -> WebAuthCapabilities:
        return self.services.web_auth

    operation_lock = threading.Lock()
    operation_inflight: ClassVar[set[str]] = set()
    login_lock = threading.Lock()
    login_failures: ClassVar[dict[str, list[float]]] = {}
    LOGIN_LIMIT = 8
    LOGIN_WINDOW_SECONDS = 5 * 60
    LOGIN_BUCKET_LIMIT = 4096

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.path.startswith("/api/transcode/hls/") or self.path == "/api/transcode/heartbeat":
            return
        print(f"{self.address_string()} - {fmt % args}")

    def cookie_value(self, name: str) -> str | None:
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == name:
                return urllib.parse.unquote(value)
        return None

    def current_user(self) -> dict[str, Any] | None:
        if not hasattr(self, "_session_user_resolved"):
            self._session_user_resolved = True
            self._session_user = self.web_auth.verify_session(self.cookie_value(self.web_auth.COOKIE_NAME))
        return self._session_user

    def login_rate_key(self, username: str) -> str:
        client_ip = str(self.client_address[0] if self.client_address else "")
        normalized_user = re.sub(r"\s+", "", username or "").lower()[:64]
        return f"{client_ip}:{normalized_user}"

    def login_rate_limited(self, username: str) -> bool:
        cutoff = time.time() - self.LOGIN_WINDOW_SECONDS
        key = self.login_rate_key(username)
        with self.login_lock:
            self.prune_login_failures_locked(cutoff)
            attempts = [ts for ts in self.login_failures.get(key, []) if ts >= cutoff]
            if attempts:
                self.login_failures[key] = attempts
            else:
                self.login_failures.pop(key, None)
            return len(attempts) >= self.LOGIN_LIMIT

    @classmethod
    def prune_login_failures_locked(cls, cutoff: float) -> None:
        """Drop stale per-(ip, username) buckets so unauthenticated probes cannot grow memory forever."""
        stale = [key for key, attempts in cls.login_failures.items() if not attempts or attempts[-1] < cutoff]
        for key in stale:
            cls.login_failures.pop(key, None)
        overflow = len(cls.login_failures) - cls.LOGIN_BUCKET_LIMIT
        if overflow > 0:
            oldest = sorted(
                cls.login_failures,
                key=lambda key: cls.login_failures[key][-1] if cls.login_failures[key] else 0.0,
            )[:overflow]
            for key in oldest:
                cls.login_failures.pop(key, None)

    def record_login_failure(self, username: str) -> None:
        cutoff = time.time() - self.LOGIN_WINDOW_SECONDS
        key = self.login_rate_key(username)
        with self.login_lock:
            attempts = [ts for ts in self.login_failures.get(key, []) if ts >= cutoff]
            attempts.append(time.time())
            self.login_failures[key] = attempts[-self.LOGIN_LIMIT :]
            self.prune_login_failures_locked(cutoff)

    def clear_login_failures(self, username: str) -> None:
        key = self.login_rate_key(username)
        with self.login_lock:
            self.login_failures.pop(key, None)

    def auth_required(self) -> bool:
        user = self.current_user()
        if user:
            return False
        json_response(
            self,
            {
                "ok": False,
                "error": "authentication required",
                "auth_required": True,
                "initialized": self.web_auth.has_users(),
            },
            status=401,
        )
        return True

    def require_permission(self, permission: str) -> dict[str, Any] | None:
        user = self.current_user()
        if not user:
            json_response(
                self,
                {
                    "ok": False,
                    "error": "authentication required",
                    "auth_required": True,
                    "initialized": self.web_auth.has_users(),
                },
                status=401,
            )
            return None
        if not self.web_auth.has_permission(user, permission):
            logging.getLogger("ab_monitor.auth").warning(
                "permission denied user=%s permission=%s", user.get("id"), permission
            )
            json_response(
                self,
                {
                    "ok": False,
                    "error": "权限不足，请联系管理员升级权限",
                },
                status=403,
            )
            return None
        return user

    def guest_access_denied(self, path: str) -> bool:
        user = self.current_user()
        if not user or user.get("role") != "guest":
            return False
        if guest_request_allowed(self.command, path):
            return False
        json_response(self, {"ok": False, "error": GUEST_FORBIDDEN_DETAIL}, status=403)
        return True

    def require_watch_access(self) -> dict[str, Any] | None:
        user = self.current_user()
        if not user:
            json_response(
                self,
                {
                    "ok": False,
                    "error": "authentication required",
                    "auth_required": True,
                    "initialized": self.web_auth.has_users(),
                },
                status=401,
            )
            return None
        if user.get("role") != "guest" and not self.web_auth.has_permission(user, "monitor.view"):
            logging.getLogger("ab_monitor.auth").warning(
                "permission denied user=%s permission=monitor.view", user.get("id")
            )
            json_response(self, {"ok": False, "error": "权限不足，请联系管理员升级权限"}, status=403)
            return None
        return user

    def operation_key(self, prefix: str, payload: Any) -> str:
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
        digest = hashlib.sha256(data.encode("utf-8")).hexdigest()
        user = self.current_user() or {}
        return f"{prefix}:{user.get('id') or 'anon'}:{digest}"

    def begin_operation(self, key: str) -> bool:
        with self.operation_lock:
            if key in self.operation_inflight:
                json_response(self, {"ok": False, "error": "duplicate operation in progress"}, status=409)
                return False
            self.operation_inflight.add(key)
            return True

    def end_operation(self, key: str | None) -> None:
        if not key:
            return
        with self.operation_lock:
            self.operation_inflight.discard(key)

    def parse_bool_field(self, value: Any, name: str) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes", "on"}:
                return True
            if lowered in {"false", "0", "no", "off"}:
                return False
        raise ValueError(f"{name} 必须是布尔值")

    def same_origin_post_allowed(self) -> bool:
        return same_origin_post_allowed(self.headers.get("Host") or "", self.headers.get("Origin"),
                                        self.headers.get("Referer"))

    def reject_cross_origin_post(self) -> bool:
        if self.same_origin_post_allowed():
            return False
        json_response(
            self,
            {"ok": False, "error": "cross-origin POST rejected"},
            status=403,
        )
        return True

    def handle_auth_get(self, path: str) -> bool:
        if path != "/api/auth/state":
            return False
        json_response(self, self.web_auth.public_state(self.current_user()))
        return True

    def handle_user_get(self, path: str) -> bool:
        if path != "/api/users":
            return False
        if not self.require_permission("users.manage"):
            return True
        json_response(
            self,
            {
                "ok": True,
                "users": self.web_auth.list_users(),
                "permissions": PERMISSION_GROUPS,
                "permission_tree": PERMISSION_TREE,
                "default_permissions": DEFAULT_USER_PERMISSIONS,
            },
        )
        return True

    def handle_user_post(self, path: str) -> bool:
        if path not in {"/api/users", "/api/users/update"}:
            return False
        actor = self.require_permission("users.manage")
        if not actor:
            return True
        op_key = None
        try:
            body = self.read_json_body(max_bytes=8192)
            op_key = self.operation_key(f"user:{path}", {k: v for k, v in body.items() if k != "password"})
            if not self.begin_operation(op_key):
                return True
            if path == "/api/users":
                user = self.web_auth.create_user(
                    str(body.get("username") or ""),
                    str(body.get("password") or ""),
                    cast(list[str], body.get("permissions")),
                    body.get("daily_traffic_limit_gb", 0),
                )
                json_response(
                    self, {"ok": True, "user": self.web_auth.safe_user(user), "users": self.web_auth.list_users()}
                )
            else:
                user = self.services.update_user(
                    str(body.get("user_id") or ""),
                    permissions=body.get("permissions") if "permissions" in body else None,
                    enabled=self.parse_bool_field(body.get("enabled"), "enabled") if "enabled" in body else None,
                    password=str(body.get("password") or "") or None,
                    actor_id=str(actor.get("id") or ""),
                    daily_traffic_limit_gb=body.get("daily_traffic_limit_gb")
                    if "daily_traffic_limit_gb" in body
                    else None,
                )
                json_response(
                    self, {"ok": True, "user": self.web_auth.safe_user(user), "users": self.web_auth.list_users()}
                )
        except Exception as exc:
            json_response(self, {"ok": False, "error": str(exc)}, status=400)
        finally:
            self.end_operation(op_key)
        return True

    def handle_settings_get(self, path: str) -> bool:
        if path != "/api/settings":
            return False
        if self.auth_required():
            return True
        payload = self.services.configuration.app_settings_payload()
        user = self.current_user() or {}
        if self.web_auth.has_permission(user, "settings.manage"):
            json_response(self, payload)
        else:
            # 普通用户只拿到个人界面所需的键, 不暴露 qB/NAS 路径等服务内部。
            json_response(self, limited_settings_payload(payload))
        return True

    def handle_settings_post(self, path: str) -> bool:
        if path not in {"/api/settings", "/api/settings/test-ai", "/api/settings/test-opensubtitles"}:
            return False
        if not self.require_permission("settings.manage"):
            return True
        op_key = None
        try:
            body = self.read_json_body(max_bytes=8192)
            scrubbed = copy.deepcopy(body)
            if isinstance(scrubbed.get("ai"), dict) and "api_key" in scrubbed["ai"]:
                scrubbed["ai"]["api_key"] = "***"
            if isinstance(scrubbed.get("subtitles"), dict) and "opensubtitles_api_key" in scrubbed["subtitles"]:
                scrubbed["subtitles"]["opensubtitles_api_key"] = "***"
            if path == "/api/settings/test-ai":
                prefix = "settings-test-ai"
            elif path == "/api/settings/test-opensubtitles":
                prefix = "settings-test-opensubtitles"
            else:
                prefix = "settings"
            op_key = self.operation_key(prefix, scrubbed)
            if not self.begin_operation(op_key):
                return True
            if path == "/api/settings/test-ai":
                payload = self.services.configuration.test_ai_settings_payload(body)
            elif path == "/api/settings/test-opensubtitles":
                payload = self.services.opensubtitles.test_opensubtitles_settings_payload(body)
            else:
                payload = self.services.configuration.update_app_settings_payload(body)
            json_response(self, payload)
        except Exception as exc:
            json_response(self, {"ok": False, "error": str(exc)}, status=400)
        finally:
            self.end_operation(op_key)
        return True

    def handle_auth_post(self, path: str) -> bool:
        if path == "/api/auth/logout":
            json_response(
                self,
                {"ok": True, "initialized": self.web_auth.has_users(), "authenticated": False},
                headers={"Set-Cookie": self.web_auth.clear_cookie()},
            )
            return True
        if path not in {"/api/auth/setup", "/api/auth/login"}:
            return False
        username = ""
        try:
            body = self.read_json_body(max_bytes=4096)
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
            if path == "/api/auth/setup":
                user = self.web_auth.create_first_user(username, password)
            else:
                if self.login_rate_limited(username):
                    json_response(self, {"ok": False, "error": "登录失败次数过多，请稍后再试"}, status=429)
                    return True
                if not self.web_auth.has_users():
                    raise ValueError("请先创建第一个账户")
                user = self.web_auth.authenticate(username, password)
                self.clear_login_failures(username)
            token = self.web_auth.make_session(user)
            json_response(
                self,
                self.web_auth.public_state(user),
                headers={"Set-Cookie": self.web_auth.session_cookie(token)},
            )
        except Exception as exc:
            if path == "/api/auth/login":
                self.record_login_failure(username)
            json_response(self, {"ok": False, "error": str(exc)}, status=400)
        return True

    def read_json_body(self, max_bytes: int = 16384) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length") or "0")
        if content_length <= 0:
            return {}
        if content_length > max_bytes:
            raise ValueError("请求体过大")
        raw = self.rfile.read(content_length)
        if not raw:
            return {}
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON 请求体必须是对象")
        return value

    def serve_static(self, path: str, include_body: bool = True) -> None:
        rel = urllib.parse.unquote(path[len("/static/") :]).lstrip("/")
        # Thumbnail frames are private; covers and icons remain public.
        if rel.startswith("episode-thumbnails/") and self.auth_required():
            return
        root = self.services.static_root().resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            text_response(self, "forbidden", "text/plain; charset=utf-8", status=403)
            return
        if not target.is_file():
            text_response(self, "not found", "text/plain; charset=utf-8", status=404)
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if rel.startswith("episode-thumbnails/"):
            # 已鉴权内容不进共享缓存。
            self.send_header("Cache-Control", "private, max-age=3600")
        else:
            self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        if include_body:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(target.read_bytes())

    def serve_system_font(self, parsed: urllib.parse.ParseResult, include_body: bool = True) -> None:
        if self.auth_required():
            return
        query = urllib.parse.parse_qs(parsed.query)
        font_id = query.get("id", [""])[0]
        try:
            target = self.services.fonts.resolve_system_font_path(font_id)
        except FileNotFoundError:
            text_response(self, "not found", "text/plain; charset=utf-8", status=404)
            return
        except Exception as exc:
            text_response(self, str(exc), "text/plain; charset=utf-8", status=400)
            return
        ctype = mimetypes.guess_type(str(target))[0] or "font/ttf"
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        if include_body:
            try:
                with target.open("rb") as handle:
                    shutil.copyfileobj(handle, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                pass

    @staticmethod
    def _parse_episode_param(raw: Any) -> int | float:
        value = float(str(raw if raw not in (None, "") else "0").strip())
        if not math.isfinite(value):
            raise ValueError("缺少有效的番剧或集数参数")
        return int(value) if value.is_integer() else value

    def video_query_payload(self, parsed: urllib.parse.ParseResult) -> tuple[int, int | float, int, str]:
        query = urllib.parse.parse_qs(parsed.query)
        bangumi_id = int(query.get("bangumi_id", ["0"])[0] or 0)
        episode = self._parse_episode_param(query.get("episode", ["0"])[0])
        file_index = int(query.get("file", ["0"])[0] or 0)
        # SP N 与正片第 N 集共用集号: kind 决定候选文件组, 缺省 tv 保持旧链路兼容。
        episode_kind = str(query.get("kind", ["tv"])[0] or "tv")
        if episode_kind not in {"tv", "sp"}:
            raise ValueError("kind 只支持 tv 或 sp")
        if bangumi_id <= 0 or not query.get("episode", [""])[0].strip() or episode < 0:
            raise ValueError("缺少有效的番剧或集数参数")
        if file_index < 0:
            raise ValueError("视频文件序号无效")
        return bangumi_id, episode, file_index, episode_kind

    def serve_video(self, parsed: urllib.parse.ParseResult, include_body: bool = True) -> None:
        with playback_trace(self.headers.get("X-Request-ID", "")):
            # Preserve legacy unbound calls with the reviewed handler facade.
            CompatibilityHandler._serve_video(self, parsed, include_body)

    def _serve_video(self, parsed: urllib.parse.ParseResult, include_body: bool = True) -> None:
        serve_original_video(self, parsed, include_body)

    def serve_transcode_hls(self, path: str, include_body: bool = True, *, query: str = "") -> None:
        serve_hls_artifact(self, path, include_body, query=query)

    def _viewer_subtitle_style(self) -> dict[str, Any] | None:
        user = self.current_user()
        if not user or str(user.get("role") or "") == "guest":
            return None
        uid = str(user.get("id") or "").strip()
        if not uid:
            return None
        reader = getattr(self.services, "user_subtitle_style", None)
        if not callable(reader):
            return None
        try:
            style = reader(uid)
            return style if isinstance(style, dict) and style else None
        except Exception:
            return None

    def serve_subtitle_vtt(self, parsed: urllib.parse.ParseResult, include_body: bool = True) -> None:
        try:
            query = urllib.parse.parse_qs(parsed.query)
            subtitle_id = query.get("subtitle", [""])[0]
            viewer_style = self._viewer_subtitle_style()
            body = read_subtitle_vtt(self, parsed, self.video_query_payload(parsed), subtitle_id, viewer_style)
            send_subtitle_vtt(self, body, query, include_body=include_body)
        except SubtitleSnapshotChanged as exc:
            text_response(self, str(exc), "text/plain; charset=utf-8", status=409,
                          headers={"X-AB-Error": "subtitle-changed"}, include_body=include_body)
        except PlaybackSourceChanged as exc:
            text_response(self, str(exc), "text/plain; charset=utf-8", status=409, include_body=include_body)
        except FileNotFoundError as exc:
            text_response(self, str(exc), "text/plain; charset=utf-8", status=404, include_body=include_body)
        except Exception as exc:
            text_response(self, f"{type(exc).__name__}: {exc}", "text/plain; charset=utf-8", status=400, include_body=include_body)

    def _enter_ui_locale(self) -> None:
        """B1 全栈 i18n:兼容服务入口解析界面语言(外层 FastAPI 的
        ContextVar 不随 HTTP 转发过来;转发侧已透传头与查询串)。每个请求
        必设,无需 reset(线程复用时下一请求覆盖)。"""
        from ..i18n import LOCALE as UI_LOCALE
        from ..i18n import resolve_locale

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query).get("ui_locale", [""])
        UI_LOCALE.set(resolve_locale(
            x_ui_locale=self.headers.get("X-UI-Locale"),
            ui_locale=query[0] if query and query[0] else None,
            accept_language=self.headers.get("Accept-Language"),
        ))

    def do_HEAD(self) -> None:
        self._enter_ui_locale()
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/") and self.guest_access_denied(parsed.path):
            return
        if parsed.path in {"/", "/watch"}:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed.path == "/favicon.ico":
            self.serve_static("/static/favicon.ico", include_body=False)
            return
        if parsed.path.startswith("/static/"):
            self.serve_static(parsed.path, include_body=False)
            return
        if parsed.path == "/api/subtitle-fonts/system":
            self.serve_system_font(parsed, include_body=False)
            return
        if parsed.path == "/api/video":
            if self.require_watch_access():
                self.serve_video(parsed, include_body=False)
            return
        if parsed.path == "/api/subtitles/vtt":
            if self.require_watch_access():
                self.serve_subtitle_vtt(parsed, include_body=False)
            return
        if parsed.path.startswith("/api/transcode/hls/"):
            if self.require_watch_access():
                self.serve_transcode_hls(parsed.path, include_body=False, query=parsed.query)
            return
        if parsed.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self._enter_ui_locale()
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/") and self.guest_access_denied(parsed.path):
            return
        if parsed.path in {"/", "/watch"}:
            text_response(self, "legacy UI removed", "text/plain; charset=utf-8", status=410)
            return
        if parsed.path == "/favicon.ico":
            self.serve_static("/static/favicon.ico")
            return
        if parsed.path.startswith("/static/"):
            self.serve_static(parsed.path)
            return
        if parsed.path == "/api/subtitle-fonts/system":
            self.serve_system_font(parsed)
            return
        if parsed.path == "/health":
            json_response(self, {"ok": True, "version": APP_VERSION, "time": now_iso()})
            return
        if self.handle_auth_get(parsed.path):
            return
        if self.handle_user_get(parsed.path):
            return
        if self.handle_settings_get(parsed.path):
            return
        if parsed.path == "/api/jobs":
            user = self.current_user()
            if not user:
                self.auth_required()
                return
            try:
                json_response(self, self.services.jobs.list_owned(user))
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=500)
            return
        if parsed.path == "/api/video/meta":
            serve_metadata(self, parsed)
            return
        if parsed.path == "/api/video":
            if not self.require_watch_access():
                return
            self.serve_video(parsed)
            return
        if parsed.path == "/api/subtitles":
            serve_metadata(self, parsed, subtitles=True)
            return
        if parsed.path == "/api/subtitles/vtt":
            if not self.require_watch_access():
                return
            self.serve_subtitle_vtt(parsed)
            return
        if parsed.path == "/api/transcode/status":
            if not self.require_watch_access():
                return
            query = urllib.parse.parse_qs(parsed.query)
            try:
                key = query.get("key", [""])[0]
                client_id = query.get("client_id", [""])[0]
                json_response(self, self.services.transcodes.transcode_status_payload(key, client_id=client_id))
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/transcode/active":
            # 只读活动转码列表:隔离环境清理与验收脚本使用,不含路径。
            if not self.require_watch_access():
                return
            try:
                active_keys = sorted(self.services.transcode_store.collect_active_transcode_keys_locked())
                items = []
                for active_key in active_keys[:20]:
                    status = self.services.transcode_store.read_transcode_status(active_key)
                    items.append(
                        {
                            "key": active_key,
                            "status": status.get("status"),
                            "ready": bool(status.get("ready")),
                            "transcoded_until": status.get("transcoded_until"),
                            "client_count": status.get("client_count"),
                            "active_count": status.get("active_count"),
                        }
                    )
                json_response(self, {"ok": True, "items": items, "count": len(items)})
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path.startswith("/api/transcode/hls/"):
            if not self.require_watch_access():
                return
            self.serve_transcode_hls(parsed.path, query=parsed.query)
            return
        if parsed.path == "/api/mikan/calendar":
            if not self.require_permission("mikan.browse"):
                return
            query = urllib.parse.parse_qs(parsed.query)
            day = query.get("day", [None])[0]
            force = query.get("refresh", ["0"])[0] in {"1", "true", "yes"}
            try:
                payload = self.services.browse.mikan_calendar_payload(day=day, force_refresh=force)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/mikan/search":
            if not self.require_permission("mikan.browse"):
                return
            query = urllib.parse.parse_qs(parsed.query)
            force = query.get("refresh", ["0"])[0] in {"1", "true", "yes"}
            try:
                payload = self.services.browse.mikan_search_payload(query.get("q", [""])[0], force_refresh=force)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        detail_match = re.fullmatch(r"/api/mikan/bangumi/(\d+)", parsed.path)
        if detail_match:
            if not self.require_permission("mikan.browse"):
                return
            query = urllib.parse.parse_qs(parsed.query)
            force = query.get("refresh", ["0"])[0] in {"1", "true", "yes"}
            subgroup_id = query.get("subgroup_id", [None])[0]
            try:
                payload = self.services.browse.mikan_detail_payload(
                    int(detail_match.group(1)),
                    subgroup_id=int(subgroup_id) if subgroup_id else None,
                    force_refresh=force,
                )
                payload["ok"] = True
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/replacement/options":
            if not self.require_permission("download.replace"):
                return
            query = urllib.parse.parse_qs(parsed.query)
            body: dict[str, Any] = {
                "bangumi_id": query.get("bangumi_id", ["0"])[0],
                "episode": query.get("episode", [None])[0],
                "episodes": [
                    item for part in query.get("episodes", []) for item in str(part).split(",") if item.strip()
                ],
                "scope": query.get("scope", ["single"])[0],
            }
            if query.get("force_refresh", ["0"])[0] in {"1", "true", "yes"}:
                body["force_refresh"] = True
            try:
                payload = self.services.downloads.replacement_options_payload(body)
                json_response(self, payload)
            except ValueError as exc:
                # 领域校验错误是我们自己的中文文案(不含 qB/媒体路径), 原样透出
                # 让用户看到具体失败原因(「显示具体错误原因」2026-11-30)。
                json_response(self, {"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                # 其余异常仍可能带 qB/媒体路径细节: 只回异常类型, 文案不外带
                # (安全扫描 2026-10-26 SEC-04, 与 /api/status 异常路径同款)。
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}"}, status=400)
            return
        if parsed.path == "/api/status":
            query = urllib.parse.parse_qs(parsed.query)
            refresh_now = query.get("refresh", ["0"])[0] in {"1", "true", "yes"}
            force = query.get("force", ["0"])[0] in {"1", "true", "yes"}
            required_permission = (
                "monitor.force_refresh" if force else "monitor.refresh" if refresh_now else "monitor.view"
            )
            user = self.require_permission(required_permission)
            if not user:
                return
            try:
                payload = self.services.catalog.status_snapshot(refresh_now=refresh_now, force_refresh=force)
                payload = self.services.follows.annotate_user_follows(payload, user)
                if not self.web_auth.is_admin(user):
                    payload = redact_server_details(payload)
                json_response(self, payload)
            except Exception as exc:
                # 成功路径对非管理员脱敏, 异常文案同样不得外带服务器路径
                # 等细节(安全扫描 2026-10-26 SEC-04); 类型名保留便于排障。
                is_admin = self.web_auth.is_admin(user)
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}" if is_admin else f"{type(exc).__name__}",
                        **({"trace": traceback.format_exc()} if is_admin else {}),
                    },
                    status=500,
                )
            return
        if parsed.path.startswith("/api/") and self.auth_required():
            return
        text_response(self, "not found", "text/plain; charset=utf-8", status=404)

    def do_POST(self) -> None:
        self._enter_ui_locale()
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path.startswith("/api/") and self.guest_access_denied(parsed.path):
            return
        if self.reject_cross_origin_post():
            return
        if self.handle_auth_post(parsed.path):
            return
        if self.handle_user_post(parsed.path):
            return
        if self.handle_settings_post(parsed.path):
            return
        if parsed.path == "/api/jobs":
            user = self.current_user()
            if not user:
                self.auth_required()
                return
            try:
                body = self.read_json_body()
                payload = self.services.jobs.apply_action(body, user)
                status = 409 if payload.get("cancel_failed") else 200
                json_response(self, payload, status=status)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/transcode/start":
            start_transcode(self)
            return
        if parsed.path == "/api/transcode/stop":
            if not self.require_watch_access():
                return
            try:
                body = self.read_json_body(max_bytes=4096)
                payload = self.services.transcodes.stop_transcode_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/transcode/heartbeat":
            if not self.require_watch_access():
                return
            try:
                body = self.read_json_body(max_bytes=4096)
                payload = self.services.transcodes.transcode_heartbeat_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            return
        if parsed.path == "/api/subtitles/upload":
            if not self.require_permission("subtitle.upload"):
                return
            op_key = None
            try:
                bangumi_id, episode, file_index, episode_kind = self.video_query_payload(parsed)
                filename = query.get("filename", [""])[0] or self.headers.get("X-File-Name", "")
                content_length = int(self.headers.get("Content-Length") or "0")
                op_key = self.operation_key(
                    "subtitle-upload",
                    {
                        "bangumi_id": bangumi_id,
                        "episode": episode,
                        "file": file_index,
                        "filename": filename,
                        "content_length": content_length,
                    },
                )
                if not self.begin_operation(op_key):
                    return
                payload = self.services.subtitles.upload_subtitle_payload(
                    bangumi_id,
                    episode,
                    file_index,
                    filename,
                    content_length,
                    self.rfile,
                    episode_kind,
                )
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/settings/subtitle-fonts/upload":
            if not self.require_permission("settings.manage"):
                return
            op_key = None
            try:
                filename = query.get("filename", [""])[0] or self.headers.get("X-File-Name", "")
                conflict = query.get("conflict", ["error"])[0]
                content_length = int(self.headers.get("Content-Length") or "0")
                op_key = self.operation_key(
                    "subtitle-font-upload",
                    {"filename": filename, "conflict": conflict, "content_length": content_length},
                )
                if not self.begin_operation(op_key):
                    return
                payload = self.services.fonts.upload_subtitle_font_payload(
                    filename, content_length, self.rfile, conflict=conflict
                )
                json_response(self, payload)
            except FontConflictError as exc:
                json_response(
                    self,
                    {"ok": False, "conflict": True, "duplicates": exc.duplicates, "error": "font already exists"},
                    status=409,
                )
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/subtitles/delete":
            if not self.require_permission("subtitle.upload"):
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=4096)
                op_key = self.operation_key("subtitle-delete", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.subtitles.delete_subtitle_payload(
                    int(body.get("bangumi_id") or 0),
                    self._parse_episode_param(body.get("episode")),
                    int(body.get("file") or 0),
                    str(body.get("subtitle") or ""),
                    str(body.get("episode_kind") or "tv"),
                )
                json_response(self, payload)
            except FileNotFoundError as exc:
                json_response(self, {"ok": False, "error": str(exc)}, status=404)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/subtitles/opensubtitles":
            if not self.require_permission("subtitle.search"):
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=4096)
                op_key = self.operation_key("subtitle-opensubtitles", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.opensubtitles.download_opensubtitles_payload(
                    int(body.get("bangumi_id") or 0),
                    self._parse_episode_param(body.get("episode")),
                    int(body.get("file") or 0),
                    str(body.get("episode_kind") or "tv"),
                )
                json_response(self, payload)
            except FileNotFoundError as exc:
                json_response(self, {"ok": False, "error": str(exc)}, status=404)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/mikan/refresh":
            if not self.require_permission("mikan.refresh"):
                return
            op_key = self.operation_key("mikan-refresh", {})
            if not self.begin_operation(op_key):
                return
            try:
                payload = self.services.browse.refresh_mikan_payload()
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/ab/subscribe":
            user = self.require_permission("subscription.create")
            if not user:
                return
            op_key = None
            try:
                body = self.read_json_body()
                allow_duplicate = (
                    self.parse_bool_field(body.get("allow_duplicate_subscription"), "allow_duplicate_subscription")
                    if "allow_duplicate_subscription" in body
                    else False
                )
                if allow_duplicate and not self.web_auth.has_permission(user, "subscription.duplicate"):
                    json_response(
                        self,
                        {
                            "ok": False,
                            "error": "权限不足，请联系管理员升级权限",
                        },
                        status=403,
                    )
                    return
                body["_allow_duplicate_subscription"] = allow_duplicate
                background = (
                    self.parse_bool_field(body.get("background"), "background") if "background" in body else False
                )
                if background:
                    body.pop("background", None)
                    payload = self.services.jobs.submit_subscription(body, user)
                    json_response(self, payload, status=202)
                    return
                op_key = self.operation_key("subscribe", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.subscriptions.subscribe_mikan_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/user-follow":
            user = self.require_permission("monitor.view")
            if not user:
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=4096)
                op_key = self.operation_key("user-follow", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.follows.user_follow_payload(body, user)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/replacement/download":
            user = self.require_permission("download.replace")
            if not user:
                return
            op_key = None
            try:
                body = self.read_json_body()
                # 追加源(append)保留旧任务继续下载、只新增任务, 属「允许重复下载」权限范围。
                append = self.parse_bool_field(body.get("append"), "append") if "append" in body else False
                if append and not self.web_auth.has_permission(user, "subscription.duplicate"):
                    json_response(
                        self,
                        {
                            "ok": False,
                            "error": "权限不足，请联系管理员升级权限",
                        },
                        status=403,
                    )
                    return
                dry_run = self.parse_bool_field(body.get("dry_run"), "dry_run") if "dry_run" in body else False
                if not dry_run:
                    op_key = self.operation_key("replacement-download", body)
                    if not self.begin_operation(op_key):
                        return
                payload = self.services.downloads.replacement_download_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/retry-download":
            if not self.require_permission("download.retry"):
                return
            op_key = None
            try:
                body = self.read_json_body()
                if query.get("torrent_id"):
                    body["torrent_id"] = int(query.get("torrent_id", ["0"])[0])
                if query.get("dry_run"):
                    body["dry_run"] = query.get("dry_run", ["0"])[0] in {"1", "true", "yes"}
                op_key = self.operation_key("retry-download", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.downloads.retry_download_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    status=400,
                )
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/upload-filename-check":
            if not self.require_permission("upload.submit"):
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=4096)
                op_key = self.operation_key("upload-filename-check", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.planning.upload_filename_check_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    status=400,
                )
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/upload-preflight":
            if not self.require_permission("upload.submit"):
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=8192)
                op_key = self.operation_key("upload-preflight", body)
                if not self.begin_operation(op_key):
                    return
                payload = self.services.planning.upload_preflight_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    status=400,
                )
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/bulk-upload-plan":
            if not self.require_permission("upload.submit"):
                return
            op_key = None
            try:
                body = self.read_json_body(max_bytes=256 * 1024)
                op_key = self.operation_key(
                    "bulk-upload-plan",
                    {
                        "bangumi_id": body.get("bangumi_id"),
                        "file_count": len(body.get("files") or []),
                    },
                )
                if not self.begin_operation(op_key):
                    return
                payload = self.services.planning.bulk_upload_plan_payload(body)
                json_response(self, payload)
            except Exception as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    status=400,
                )
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/upload-source":
            user = self.require_permission("upload.submit")
            if not user:
                return
            filename = query.get("filename", [""])[0] or self.headers.get("X-File-Name", "")
            try:
                up = parse_compat_upload_params(query)
            except ValueError as exc:
                text_response(self, str(exc), "text/plain; charset=utf-8", status=400)
                return
            overwrite, confirm_size_mismatch, conflict_policy = up.overwrite, up.confirm_size_mismatch, up.conflict_policy
            validation_warnings = [
                item.strip() for item in (query.get("validation_warnings", [""])[0] or "").split(",") if item.strip()
            ][:8]
            payload = {
                "source_url": query.get("source_url", [""])[0],
                "source_hash": query.get("source_hash", [""])[0],
            }
            try:
                if query.get("torrent_id"):
                    payload["torrent_id"] = int(query.get("torrent_id", ["0"])[0])
                if query.get("bangumi_id"):
                    payload["bangumi_id"] = int(query.get("bangumi_id", ["0"])[0])
                if query.get("episode"):
                    payload["episode"] = int(query.get("episode", ["0"])[0])
            except ValueError:
                # 畸形查询参数必须回 400, 不能让 do_POST 裸抛(连接直接断开)。
                text_response(self, "invalid numeric query parameter", "text/plain; charset=utf-8", status=400)
                return
            op_key = None
            try:
                content_length = int(self.headers.get("Content-Length") or "0")
                op_key = self.operation_key(
                    "upload-source",
                    {"payload": payload, "filename": filename, "content_length": content_length},
                )
                if not self.begin_operation(op_key):
                    return
                result = self.services.uploads.upload_for_source(
                    finalization_user={"id": user.get("id"), "username": user.get("username")},
                    payload=payload,
                    filename=filename,
                    content_length=content_length,
                    stream=self.rfile,
                    overwrite=overwrite,
                    confirm_size_mismatch=confirm_size_mismatch,
                    confirm_combined_replace=up.confirm_combined_replace,
                    conflict_policy=conflict_policy,
                    validation={
                        "method": "metadata_preflight",
                        "warnings": validation_warnings,
                        "confirmed_size_mismatch": confirm_size_mismatch,
                        "conflict_policy": conflict_policy,
                    },
                )
                finalize = result.pop("_qb_finalize", {})
                job_result = result.pop("_qb_finalize_job", None) or self.services.jobs.submit_finalization(
                    finalize.get("torrent_hashes") or [],
                    user,
                    str(result.get("title") or filename or "本地换源"),
                    save_path=str(finalize.get("save_path") or ""),
                    reannounce=bool(finalize.get("reannounce")),
                    start_thread=False,
                    **({"expected_tasks": finalize["expected_tasks"]} if "expected_tasks" in finalize else {}),
                )
                if job_result.get("background"):
                    result["background"] = True
                    result["job"] = job_result.get("job")
                else:
                    self.services.catalog.start_background_refresh(force_refresh=False)
                json_response(self, result)
            except UploadSizeMismatchError as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": str(exc),
                        "size_mismatch": True,
                        "expected_size": exc.expected_size,
                        "upload_size": exc.upload_size,
                        "target_name": exc.target_name,
                    },
                    status=409,
                )
            except Exception as exc:
                json_response(
                    self,
                    {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    status=400,
                )
            finally:
                self.end_operation(op_key)
            return
        if parsed.path == "/api/upload-episode":
            user = self.require_permission("upload.submit")
            if not user:
                return
            filename = query.get("filename", [""])[0] or self.headers.get("X-File-Name", "")
            try:
                up = parse_compat_upload_params(query)
                bangumi_id = int(query.get("bangumi_id", ["0"])[0] or 0)
                episode = int(query.get("episode", ["0"])[0] or 0)
            except ValueError as exc:
                text_response(self, str(exc), "text/plain; charset=utf-8", status=400)
                return
            validation_warnings = [
                item.strip() for item in (query.get("validation_warnings", [""])[0] or "").split(",") if item.strip()
            ][:8]
            op_key = None
            try:
                content_length = int(self.headers.get("Content-Length") or "0")
                op_key = self.operation_key(
                    "upload-episode",
                    {"bangumi_id": bangumi_id, "episode": episode, "episode_kind": up.episode_kind, "filename": filename, "content_length": content_length},
                )
                if not self.begin_operation(op_key):
                    return
                payload = self.services.uploads.upload_for_episode_file(
                    finalization_user={"id": user.get("id"), "username": user.get("username")},
                    bangumi_id=bangumi_id, episode=episode, episode_kind=up.episode_kind,
                    episode_kind_explicit=up.episode_kind_explicit, filename=filename, content_length=content_length,
                    stream=self.rfile, conflict_policy=up.conflict_policy, overwrite=up.overwrite,
                    confirm_combined_replace=up.confirm_combined_replace,
                    validation={"method": "bulk_episode_upload", "warnings": validation_warnings, "conflict_policy": up.conflict_policy},
                )
                finalize = payload.pop("_qb_finalize", {})
                job_result = payload.pop("_qb_finalize_job", None) or self.services.jobs.submit_finalization(
                    finalize.get("torrent_hashes") or [],
                    user,
                    f"第 {episode} 集 · {filename}",
                    save_path=str(finalize.get("save_path") or ""),
                    reannounce=bool(finalize.get("reannounce")),
                    start_thread=False,
                    **({"expected_tasks": finalize["expected_tasks"]} if "expected_tasks" in finalize else {}),
                )
                if job_result.get("background"):
                    payload["background"] = True
                    payload["job"] = job_result.get("job")
                else:
                    self.services.catalog.start_background_refresh(force_refresh=False)
                json_response(self, payload)
            except Exception as exc:
                json_response(self, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)
            finally:
                self.end_operation(op_key)
            return
        if parsed.path != "/api/upload":
            if parsed.path.startswith("/api/") and self.auth_required():
                return
            text_response(self, "not found", "text/plain; charset=utf-8", status=404)
            return
        user = self.require_permission("upload.submit")
        if not user:
            return
        torrent_hash = query.get("hash", [""])[0]
        filename = query.get("filename", [""])[0] or self.headers.get("X-File-Name", "")
        try:
            up = parse_compat_upload_params(query)
        except ValueError as exc:
            text_response(self, str(exc), "text/plain; charset=utf-8", status=400)
            return
        overwrite, confirm_size_mismatch, conflict_policy = up.overwrite, up.confirm_size_mismatch, up.conflict_policy
        validation_warnings = [
            item.strip() for item in (query.get("validation_warnings", [""])[0] or "").split(",") if item.strip()
        ][:8]
        op_key = None
        try:
            content_length = int(self.headers.get("Content-Length") or "0")
            op_key = self.operation_key(
                "upload",
                {"hash": torrent_hash, "filename": filename, "overwrite": overwrite, "content_length": content_length},
            )
            if not self.begin_operation(op_key):
                return
            payload = self.services.uploads.upload_for_torrent(
                finalization_user={"id": user.get("id"), "username": user.get("username")},
                torrent_hash=torrent_hash,
                filename=filename,
                content_length=content_length,
                stream=self.rfile,
                overwrite=overwrite,
                confirm_size_mismatch=confirm_size_mismatch,
                confirm_combined_replace=up.confirm_combined_replace,
                conflict_policy=conflict_policy,
                validation={
                    "method": "metadata_preflight",
                    "warnings": validation_warnings,
                    "confirmed_size_mismatch": confirm_size_mismatch,
                    "conflict_policy": conflict_policy,
                },
            )
            finalize = payload.pop("_qb_finalize", {})
            job_result = payload.pop("_qb_finalize_job", None) or self.services.jobs.submit_finalization(
                finalize.get("torrent_hashes") or [],
                user,
                str(payload.get("torrent") or filename or "本地上传"),
                save_path=str(finalize.get("save_path") or ""),
                reannounce=bool(finalize.get("reannounce")),
                start_thread=False,
                **({"expected_tasks": finalize["expected_tasks"]} if "expected_tasks" in finalize else {}),
            )
            if job_result.get("background"):
                payload["background"] = True
                payload["job"] = job_result.get("job")
            else:
                self.services.catalog.start_background_refresh(force_refresh=False)
            json_response(self, payload)
        except UploadSizeMismatchError as exc:
            json_response(
                self,
                {
                    "ok": False,
                    "error": str(exc),
                    "size_mismatch": True,
                    "expected_size": exc.expected_size,
                    "upload_size": exc.upload_size,
                    "target_name": exc.target_name,
                },
                status=409,
            )
        except Exception as exc:
            json_response(
                self,
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                status=400,
            )
        finally:
            self.end_operation(op_key)
