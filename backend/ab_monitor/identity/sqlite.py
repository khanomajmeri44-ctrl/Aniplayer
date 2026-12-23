from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar, cast

from ..persistence.locks import ProcessFileRLock
from .ports import AuthRepository, IdentityClock
from .service import AuthStore, SystemIdentityClock
from .storage import SqliteAuthStorage

P = ParamSpec('P')
T = TypeVar('T')


def _current_state(operation: Callable[Concatenate[AuthStore, P], T]) -> Callable[Concatenate[AuthStore, P], T]:
    """Serialize auth decisions with latest persisted state, including first setup.

    Nested service calls share the same snapshot; reads never persist. Refresh
    preserves existing user objects so a session epoch change updates references
    already returned by this instance rather than resurrecting old credentials.
    """
    @wraps(operation)
    def wrapped(self: AuthStore, /, *args: P.args, **kwargs: P.kwargs) -> T:
        store = cast(SqliteAuthStore, self)
        with store.process_lock:
            depth = getattr(store.state_context, 'depth', 0)
            if depth == 0:
                store.refresh_current()
            store.state_context.depth = depth + 1
            try:
                return operation(self, *args, **kwargs)
            finally:
                store.state_context.depth = depth
    return wrapped


class SqliteAuthStore(AuthStore):
    def __init__(self, repository: AuthRepository, legacy_path: Path, *, lock_path: Path, public_https: bool = True,
                 clock: IdentityClock | None = None) -> None:
        self.repository = repository
        self.public_https = public_https
        self.clock = clock if clock is not None else SystemIdentityClock()
        self.process_lock = ProcessFileRLock(lock_path)
        self.state_context = threading.local()
        self.storage = SqliteAuthStorage(repository, legacy_path)
        self.path = legacy_path
        self.lock = threading.Lock()
        self.data = {"version": 1, "session_secret": secrets.token_hex(32), "users": []}
        self.load_error = None
        with self.process_lock:
            value = self.repository.load_auth()
            if value is None and legacy_path.exists():
                try:
                    value = json.loads(legacy_path.read_text(encoding="utf-8"))
                except Exception as exc:  # pragma: no cover - reported by public auth state
                    self.load_error = f"{type(exc).__name__}: {exc}"
            if isinstance(value, dict):
                self.data.update(value)
                self.normalize_users()
                self.repository.save_auth(self.data)

    def refresh_current(self) -> None:
        value = self.repository.load_auth()
        if not isinstance(value, dict):
            return
        previous = {str(row.get('id')): row for row in self.data.get('users') or [] if isinstance(row, dict)}
        users = []
        for row in value.get('users') or []:
            if isinstance(row, dict) and str(row.get('id')) in previous:
                retained = previous[str(row.get('id'))]
                retained.clear()
                retained.update(row)
                users.append(retained)
            else:
                users.append(row)
        self.data = dict(value, users=users)

    # Explicit operations share current state; rules remain solely in AuthStore.
    has_users = _current_state(AuthStore.has_users)
    public_state = _current_state(AuthStore.public_state)
    list_users = _current_state(AuthStore.list_users)
    user_by_name = _current_state(AuthStore.user_by_name)
    user_by_id = _current_state(AuthStore.user_by_id)
    user_by_email = _current_state(AuthStore.user_by_email)
    authenticate = _current_state(AuthStore.authenticate)
    verify_session = _current_state(AuthStore.verify_session)
    make_session = _current_state(AuthStore.make_session)
    make_guest_session = _current_state(AuthStore.make_guest_session)
    resolve_guest_device = _current_state(AuthStore.resolve_guest_device)
    guest_device_cookie = _current_state(AuthStore.guest_device_cookie)
    guest_access_enabled = _current_state(AuthStore.guest_access_enabled)
    set_guest_access = _current_state(AuthStore.set_guest_access)
    create_first_user = _current_state(AuthStore.create_first_user)
    create_user = _current_state(AuthStore.create_user)
    update_user = _current_state(AuthStore.update_user)
    delete_user = _current_state(AuthStore.delete_user)
    bump_session_epoch = _current_state(AuthStore.bump_session_epoch)
    set_user_email = _current_state(AuthStore.set_user_email)
    clear_user_email = _current_state(AuthStore.clear_user_email)
    user_email_taken = _current_state(AuthStore.user_email_taken)
    set_user_email_push = _current_state(AuthStore.set_user_email_push)

    def load(self) -> None:
        return None

    def save(self) -> None:
        with self.process_lock:
            self.repository.save_auth(self.data)

    def get_user_daily_traffic_limit(self, user: dict[str, Any]) -> float:
        preferences = self.repository.get_preferences(str(user.get("id") or ""))
        return float(self.validate_daily_traffic_limit(preferences.get("daily_traffic_limit_gb") or 0))

    def set_user_daily_traffic_limit(self, user: dict[str, Any], value: Any) -> None:
        self.repository.patch_preferences(
            str(user.get("id") or ""),
            {"daily_traffic_limit_gb": self.validate_daily_traffic_limit(value)},
        )

    def traffic_status(self, user: dict[str, Any]) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        preferences = self.repository.get_preferences(user_id)
        date_key = self.clock.today().isoformat()
        used = int(preferences.get("daily_traffic_used_bytes") or 0) if preferences.get("daily_traffic_date") == date_key else 0
        return {
            "daily_traffic_limit_gb": self.validate_daily_traffic_limit(preferences.get("daily_traffic_limit_gb") or 0),
            "daily_traffic_used_bytes": max(0, used),
            "daily_traffic_date": date_key,
        }

    def record_traffic(self, user: dict[str, Any], byte_count: int) -> None:
        if self.is_admin(user) or byte_count <= 0:
            return
        user_id = str(user.get("id") or "")
        date_key = self.clock.today().isoformat()
        with self.process_lock:
            preferences = self.repository.get_preferences(user_id)
            used = int(preferences.get("daily_traffic_used_bytes") or 0) if preferences.get("daily_traffic_date") == date_key else 0
            self.repository.patch_preferences(
                user_id,
                {"daily_traffic_date": date_key, "daily_traffic_used_bytes": used + int(byte_count)},
            )

    def session_cookie(self, token: str) -> str:
        secure = "; Secure" if bool(getattr(self, "public_https", True)) else ""
        return (
            f"{self.COOKIE_NAME}={token}; Path=/; Max-Age={self.SESSION_SECONDS}; "
            f"HttpOnly; SameSite=Strict{secure}"
        )

    def clear_cookie(self) -> str:
        secure = "; Secure" if bool(getattr(self, "public_https", True)) else ""
        return f"{self.COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict{secure}"
