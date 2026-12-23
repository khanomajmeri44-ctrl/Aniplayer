from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, cast

from .policy import ALL_PERMISSIONS, DEFAULT_USER_PERMISSIONS, PERMISSION_GROUPS, PERMISSION_TREE
from .ports import AuthStorage, IdentityClock
from .storage import FileAuthStorage


class IdentityError(ValueError):
    """带稳定错误码的身份域错误(B1 全栈 i18n)。

    仍是 ValueError:既有全局异常处理器与调用方 try/except ValueError 语义
    不变;str(exc) 在 raise 时按请求 locale 渲染(消息键见 i18n 目录
    identity 域,文本与既有 raise 逐字一致)。
    """

    def __init__(self, code: str, params: dict[str, Any] | None = None) -> None:
        from ..i18n import t

        super().__init__(t(code, **(params or {})))
        self.code = code
        self.params = params or {}


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def today() -> dt.date:
    return dt.datetime.now().date()


class SystemIdentityClock:
    def time(self) -> float:
        return time.time()

    def now_iso(self) -> str:
        return now_iso()

    def today(self) -> dt.date:
        return today()


class AuthStore:
    COOKIE_NAME = "ab_monitor_session"
    GUEST_DEVICE_COOKIE = "ab_monitor_guest_device"
    SESSION_SECONDS = 7 * 24 * 60 * 60
    GUEST_DEVICE_SECONDS = 365 * 24 * 60 * 60
    HASH_ITERATIONS = 260_000
    GUEST_USERNAME = "访客"

    def __init__(self, path: Path, *, storage: AuthStorage | None = None, clock: IdentityClock | None = None) -> None:
        self.path = path
        self.storage = storage if storage is not None else FileAuthStorage(path)
        self.clock = clock if clock is not None else SystemIdentityClock()
        self.lock = threading.Lock()
        self.data: dict[str, Any] = {"version": 1, "session_secret": secrets.token_hex(32), "users": []}
        self.load_error: str | None = None
        self.load()

    def load(self) -> None:
        try:
            value = self.storage.read()
            if value is None:
                return
            if not isinstance(value, dict):
                raise ValueError("auth store must be a JSON object")
            self.data.update(value)
            changed = False
            if not self.data.get("session_secret"):
                self.data["session_secret"] = secrets.token_hex(32)
                changed = True
            if self.normalize_users():
                changed = True
            if changed:
                self.save()
        except Exception as exc:
            self.load_error = f"{type(exc).__name__}: {exc}"

    def normalize_users(self) -> bool:
        changed = False
        users = self.data.get("users")
        if not isinstance(users, list):
            self.data["users"] = []
            return True
        for index, user in enumerate(users):
            if not isinstance(user, dict):
                continue
            if not user.get("role"):
                user["role"] = "admin" if index == 0 else "user"
                changed = True
            if "enabled" not in user:
                user["enabled"] = True
                changed = True
            if user.get("role") == "admin":
                if set(user.get("permissions") or []) != set(ALL_PERMISSIONS):
                    user["permissions"] = list(ALL_PERMISSIONS)
                    changed = True
            else:
                # "permissions": null 时 get(key, default) 返回 None 而非默认值,
                # 迭代曾抛 TypeError——AuthStore.load 有兜底(fail-closed 砖化),
                # SqliteAuthStore 构造路径没有, 服务会起不来; 统一按缺失处理。
                raw_permissions = user.get("permissions")
                if not isinstance(raw_permissions, list):
                    raw_permissions = list(DEFAULT_USER_PERMISSIONS)
                cleaned = [perm for perm in raw_permissions if perm in ALL_PERMISSIONS]
                if user.get("permissions") != cleaned:
                    user["permissions"] = cleaned
                    changed = True
        return changed

    def save(self) -> None:
        with self.lock:
            self.storage.write(self.data)

    def has_users(self) -> bool:
        if self.load_error:
            return True
        return bool(self.data.get("users"))

    def public_state(self, user: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "ok": True,
            "initialized": self.has_users(),
            "authenticated": bool(user),
            "user": self.safe_user(user) if user else None,
            "email": str(user.get("email") or "") if user else "",
            "permissions": PERMISSION_GROUPS,
            "permission_tree": PERMISSION_TREE,
            "auth_error": "auth store could not be loaded" if self.load_error else None,
        }

    def safe_user(self, user: dict[str, Any] | None) -> dict[str, Any] | None:
        if not user:
            return None
        permissions = self.effective_permissions(user)
        email = str(user.get("email") or "")
        local = email.split("@", 1)[0] if email else ""
        return {
            "id": user.get("id"),
            "username": user.get("username"),
            "role": user.get("role") or "user",
            "enabled": bool(user.get("enabled", True)),
            "permissions": permissions,
            "is_admin": self.is_admin(user),
            "created_at": user.get("created_at"),
            "email_push_enabled": bool(user.get("email_push_enabled")),
            # 列表/管理视图只见掩码; 本人 auth/state 视图由 auth_state 补全量。
            "email": (f"{local[:1]}***@{email.split('@', 1)[1]}" if email else ""),
            **self.traffic_status(user),
        }

    def set_user_email(self, user_id: str, email: str) -> str:
        email = str(email or "").strip().lower()
        if len(email) > 254 or not re.match(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$", email):
            raise ValueError("邮箱格式无效")
        with self.lock:
            user = self.user_by_id(user_id)
            if not user:
                raise ValueError("用户不存在")
            for other in self.data.get("users") or []:
                if str(other.get("id")) != str(user_id) and str(other.get("email") or "").lower() == email:
                    raise ValueError("该邮箱已被其他账户绑定")
            user["email"] = email
            user["updated_at"] = self.clock.now_iso()
        self.save()
        return email

    def clear_user_email(self, user_id: str) -> None:
        with self.lock:
            user = self.user_by_id(user_id)
            if not user:
                raise ValueError("用户不存在")
            if not user.pop("email", None):
                return
            user["updated_at"] = self.clock.now_iso()
        self.save()

    def user_email_taken(self, email: str, exclude_user_id: str) -> bool:
        email = str(email or "").strip().lower()
        return any(
            str(other.get("email") or "").lower() == email and str(other.get("id")) != str(exclude_user_id)
            for other in self.data.get("users") or []
        )

    def set_user_email_push(self, user_id: str, enabled: bool) -> bool:
        with self.lock:
            user = self.user_by_id(user_id)
            if not user:
                raise ValueError("用户不存在")
            if enabled and not user.get("email"):
                raise ValueError("请先绑定邮箱")
            user["email_push_enabled"] = bool(enabled)
            user["updated_at"] = self.clock.now_iso()
        self.save()
        return bool(enabled)

    def list_users(self) -> list[dict[str, Any]]:
        return [cast(dict[str, Any], self.safe_user(user)) for user in self.data.get("users", []) if isinstance(user, dict)]

    def is_admin(self, user: dict[str, Any] | None) -> bool:
        return bool(user and user.get("role") == "admin")

    def guest_user(self, device_id: str) -> dict[str, Any]:
        return {
            "id": f"guest:{device_id}",
            "username": self.GUEST_USERNAME,
            "role": "guest",
            "enabled": True,
            "permissions": [],
            "guest_device": device_id,
        }

    def resolve_guest_device(self, token: str | None) -> str:
        if token and "." in token:
            device_id, signature = token.split(".", 1)
            if re.fullmatch(r"[a-f0-9]{32}", device_id):
                expected = hmac.new(
                    str(self.data.get("session_secret")).encode("utf-8"),
                    f"guest-device:{device_id}".encode("ascii"),
                    hashlib.sha256,
                ).digest()
                try:
                    if hmac.compare_digest(self._unb64(signature), expected):
                        return device_id
                except Exception:
                    pass
        return secrets.token_hex(16)

    def guest_device_token(self, device_id: str) -> str:
        signature = hmac.new(
            str(self.data.get("session_secret")).encode("utf-8"),
            f"guest-device:{device_id}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{device_id}.{self._b64(signature)}"

    def guest_device_cookie(self, device_id: str) -> str:
        token = self.guest_device_token(device_id)
        return (
            f"{self.GUEST_DEVICE_COOKIE}={token}; Path=/; Max-Age={self.GUEST_DEVICE_SECONDS}; "
            "HttpOnly; SameSite=Strict"
        )

    def guest_access_enabled(self) -> bool:
        return bool(self.data.get("guest_access", False))

    def guest_epoch(self) -> int:
        try:
            return int(self.data.get("guest_epoch") or 0)
        except (TypeError, ValueError):
            return 0

    def set_guest_access(self, enabled: bool) -> bool:
        with self.lock:
            self.data["guest_access"] = bool(enabled)
            # Every toggle revokes previously issued guest sessions; re-enabling
            # must not resurrect a cookie handed out before access was closed.
            self.data["guest_epoch"] = self.guest_epoch() + 1
        self.save()
        return bool(enabled)

    def make_guest_session(self, device_id: str) -> str:
        now = int(self.clock.time())
        payload = {
            "gst": True,
            "gid": device_id,
            "ge": self.guest_epoch(),
            "iat": now,
            "exp": now + self.SESSION_SECONDS,
        }
        body = self._b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        sig = hmac.new(str(self.data.get("session_secret")).encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        return f"{body}.{self._b64(sig)}"

    def effective_permissions(self, user: dict[str, Any] | None) -> list[str]:
        if not user:
            return []
        if self.is_admin(user):
            return list(ALL_PERMISSIONS)
        return [perm for perm in user.get("permissions", []) if perm in ALL_PERMISSIONS]

    def has_permission(self, user: dict[str, Any] | None, permission: str) -> bool:
        return permission in self.effective_permissions(user)

    def validate_daily_traffic_limit(self, value: Any) -> float:
        try:
            limit = float(value or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("每日流量限制必须是数字") from exc
        if not math.isfinite(limit) or limit < 0 or limit > 100_000:
            raise ValueError("每日流量限制需在 0-100000 GB 之间")
        return round(limit, 3)

    def get_user_daily_traffic_limit(self, user: dict[str, Any]) -> float:
        return self.validate_daily_traffic_limit(user.get("daily_traffic_limit_gb") or 0)

    def set_user_daily_traffic_limit(self, user: dict[str, Any], value: Any) -> None:
        user["daily_traffic_limit_gb"] = self.validate_daily_traffic_limit(value)

    def traffic_status(self, user: dict[str, Any]) -> dict[str, Any]:
        date_key = self.clock.today().isoformat()
        used = int(user.get("daily_traffic_used_bytes") or 0) if user.get("daily_traffic_date") == date_key else 0
        return {
            "daily_traffic_limit_gb": self.get_user_daily_traffic_limit(user),
            "daily_traffic_used_bytes": max(0, used),
            "daily_traffic_date": date_key,
        }

    def traffic_remaining_bytes(self, user: dict[str, Any]) -> int | None:
        if self.is_admin(user):
            return None
        status = self.traffic_status(user)
        limit = float(status["daily_traffic_limit_gb"] or 0)
        if limit <= 0:
            return None
        return max(0, int(limit * 1024**3) - int(status["daily_traffic_used_bytes"]))

    def record_traffic(self, user: dict[str, Any], byte_count: int) -> None:
        if self.is_admin(user) or byte_count <= 0:
            return
        date_key = self.clock.today().isoformat()
        with self.lock:
            if user.get("daily_traffic_date") != date_key:
                user["daily_traffic_date"] = date_key
                user["daily_traffic_used_bytes"] = 0
            user["daily_traffic_used_bytes"] = int(user.get("daily_traffic_used_bytes") or 0) + int(byte_count)
        self.save()

    def validate_username(self, username: str) -> str:
        value = re.sub(r"\s+", "", username or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", value):
            raise ValueError("用户名需为 3-32 位字母、数字、点、下划线或短横线")
        return value

    def validate_password(self, password: str) -> str:
        if len(password or "") < 8:
            raise ValueError("密码至少需要 8 位")
        return password

    def validate_permissions(self, permissions: Any) -> list[str]:
        if permissions is None:
            permissions = DEFAULT_USER_PERMISSIONS
        if not isinstance(permissions, list):
            raise ValueError("权限必须是数组")
        cleaned: list[str] = []
        for permission in permissions:
            value = str(permission or "").strip()
            if value in ALL_PERMISSIONS and value not in cleaned:
                cleaned.append(value)
        return cleaned

    def password_hash(self, password: str) -> str:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, self.HASH_ITERATIONS)
        salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
        hash_b64 = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return f"pbkdf2_sha256${self.HASH_ITERATIONS}${salt_b64}${hash_b64}"

    def verify_password(self, password: str, stored: str) -> bool:
        try:
            algo, iterations, salt_b64, hash_b64 = stored.split("$", 3)
            if algo != "pbkdf2_sha256":
                return False
            salt = base64.urlsafe_b64decode(salt_b64 + "=" * (-len(salt_b64) % 4))
            expected = base64.urlsafe_b64decode(hash_b64 + "=" * (-len(hash_b64) % 4))
            digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
            return hmac.compare_digest(digest, expected)
        except Exception:
            return False

    def create_first_user(self, username: str, password: str) -> dict[str, Any]:
        if self.load_error:
            raise ValueError("auth store could not be loaded; refuse to create a replacement admin account")
        with self.lock:
            if self.has_users():
                raise ValueError("已经创建过账户，请直接登录")
            username = self.validate_username(username)
            password = self.validate_password(password)
            user = {
                "id": secrets.token_hex(8),
                "username": username,
                "role": "admin",
                "enabled": True,
                "permissions": list(ALL_PERMISSIONS),
                "password_hash": self.password_hash(password),
                "created_at": self.clock.now_iso(),
            }
            self.data["users"] = [user]
        self.save()
        return user

    def create_user(
        self, username: str, password: str, permissions: Any = None, daily_traffic_limit_gb: Any = 0
    ) -> dict[str, Any]:
        with self.lock:
            username = self.validate_username(username)
            password = self.validate_password(password)
            if self.user_by_name(username):
                raise ValueError("用户名已存在")
            user = {
                "id": secrets.token_hex(8),
                "username": username,
                "role": "user",
                "enabled": True,
                "permissions": self.validate_permissions(permissions),
                "password_hash": self.password_hash(password),
                "created_at": self.clock.now_iso(),
                "daily_traffic_limit_gb": self.validate_daily_traffic_limit(daily_traffic_limit_gb),
            }
            self.data.setdefault("users", []).append(user)
        self.save()
        self.set_user_daily_traffic_limit(user, daily_traffic_limit_gb)
        return user

    def update_user(
        self,
        user_id: str,
        permissions: Any = None,
        enabled: bool | None = None,
        password: str | None = None,
        actor_id: str | None = None,
        daily_traffic_limit_gb: Any = None,
    ) -> dict[str, Any]:
        with self.lock:
            user = self.user_by_id(user_id)
            if not user:
                raise ValueError("用户不存在")
            if user.get("role") == "admin":
                if enabled is False:
                    raise ValueError("不能停用管理员账户")
                user["permissions"] = list(ALL_PERMISSIONS)
            else:
                if permissions is not None:
                    user["permissions"] = self.validate_permissions(permissions)
                if enabled is not None:
                    if actor_id and str(user.get("id")) == str(actor_id) and not enabled:
                        raise ValueError("不能停用当前登录账户")
                    user["enabled"] = bool(enabled)
                if daily_traffic_limit_gb is not None:
                    self.set_user_daily_traffic_limit(user, daily_traffic_limit_gb)
            if password:
                password = self.validate_password(password)
                user["password_hash"] = self.password_hash(password)
                # VULN-004: a password change revokes every outstanding session.
                user["session_epoch"] = int(user.get("session_epoch") or 0) + 1
            user["updated_at"] = self.clock.now_iso()
        self.save()
        return user

    def delete_user(self, user_id: str, actor_id: str | None = None) -> dict[str, Any]:
        target_id = str(user_id or "").strip()
        if not target_id:
            raise IdentityError("identity.user_not_found")
        with self.lock:
            users = self.data.get("users") or []
            index = next(
                (position for position, item in enumerate(users) if str(item.get("id") or "") == target_id),
                None,
            )
            if index is None:
                raise IdentityError("identity.user_not_found")
            user = users[index]
            if actor_id and str(actor_id) == target_id:
                raise IdentityError("identity.cannot_delete_self")
            if user.get("role") == "admin":
                admin_count = sum(1 for item in users if item.get("role") == "admin")
                if admin_count <= 1:
                    raise IdentityError("identity.cannot_delete_last_admin")
            deleted = copy.deepcopy(user)
            del users[index]
            self.data["users"] = users
        self.save()
        return cast(dict[str, Any], deleted)

    def user_by_name(self, username: str) -> dict[str, Any] | None:
        for user in self.data.get("users") or []:
            if str(user.get("username", "")).lower() == str(username or "").lower():
                return cast(dict[str, Any], user)
        return None

    def user_by_id(self, user_id: str) -> dict[str, Any] | None:
        for user in self.data.get("users") or []:
            if str(user.get("id")) == str(user_id):
                return cast(dict[str, Any], user)
        return None

    def user_by_email(self, email: str) -> dict[str, Any] | None:
        email = str(email or "").strip().lower()
        if not email:
            return None
        for user in self.data.get("users") or []:
            if str(user.get("email") or "").lower() == email:
                return cast(dict[str, Any], user)
        return None

    def authenticate(self, username: str, password: str) -> dict[str, Any]:
        if self.load_error:
            raise ValueError("auth store could not be loaded")
        user = self.user_by_name(username)
        if not user or not self.verify_password(password or "", str(user.get("password_hash") or "")):
            raise ValueError("用户名或密码错误")
        if not bool(user.get("enabled", True)):
            raise ValueError("账户已被停用")
        return user

    def _b64(self, raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    def _unb64(self, value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    def bump_session_epoch(self, user_id: str) -> None:
        """Invalidate every outstanding session of one user (VULN-004)."""
        # save() re-acquires self.lock (a plain Lock): persist outside the with.
        with self.lock:
            for user in self.data.get("users") or []:
                if str(user.get("id") or "") == str(user_id):
                    user["session_epoch"] = int(user.get("session_epoch") or 0) + 1
                    break
        self.save()

    def make_session(self, user: dict[str, Any]) -> str:
        now = int(self.clock.time())
        payload = {
            "uid": user.get("id"),
            "username": user.get("username"),
            "iat": now,
            "exp": now + self.SESSION_SECONDS,
            "sv": int(user.get("session_epoch") or 0),
        }
        body = self._b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        sig = hmac.new(str(self.data.get("session_secret")).encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        return f"{body}.{self._b64(sig)}"

    def verify_session(self, token: str | None) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        try:
            body, sig = token.split(".", 1)
            expected = hmac.new(str(self.data.get("session_secret")).encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
            provided = self._unb64(sig)
            if not hmac.compare_digest(provided, expected):
                return None
            payload = json.loads(self._unb64(body).decode("utf-8"))
            if int(payload.get("exp") or 0) < int(self.clock.time()):
                return None
            if payload.get("gst"):
                device_id = str(payload.get("gid") or "")
                if not re.fullmatch(r"[a-f0-9]{32}", device_id):
                    return None
                if not bool(self.data.get("guest_access", False)):
                    return None
                if int(payload.get("ge") or 0) != self.guest_epoch():
                    return None
                return self.guest_user(device_id)
            user = self.user_by_id(str(payload.get("uid") or ""))
            if not user or not bool(user.get("enabled", True)):
                return None
            if int(payload.get("sv") or 0) != int(user.get("session_epoch") or 0):
                return None
            return user
        except Exception:
            return None

    def session_cookie(self, token: str) -> str:
        return (
            f"{self.COOKIE_NAME}={token}; Path=/; Max-Age={self.SESSION_SECONDS}; "
            "HttpOnly; SameSite=Strict"
        )

    def clear_cookie(self) -> str:
        return f"{self.COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"
