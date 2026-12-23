from __future__ import annotations

import contextlib
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, delete, event, func, inspect, literal, or_, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from ..persistence.execution import background_write_control, check_background_write
from ..persistence.locks import LockBusy, ProcessFileRLock
from ..uploads.session_part import PART_IDENTITY, UploadSessionPart
from .audit import audit_payload, trim_events
from .catalog_revision import install_catalog_revision
from .models import (
    AgentExternalFollow,
    AgentMessage,
    AgentRun,
    AgentThread,
    AppSettingsRecord,
    AuditEvent,
    Base,
    CacheEntry,
    DanmuCredential,
    InviteCode,
    MediaFile,
    MetaEntry,
    QrLoginTicket,
    ResumableUpload,
    StatusSnapshot,
    UserPreference,
    UserRecord,
    WorkerLease,
)

CACHE_QUERY_CHUNK = 400


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load(value: str | None, default: Any) -> Any:
    if not value:
        return copy.deepcopy(default)
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return copy.deepcopy(default)


class StateRepository:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_pre_ping=True,
        )

        @event.listens_for(self.engine, "connect")
        def _configure(connection: Any, _record: Any) -> None:
            cursor = connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

        @event.listens_for(self.engine, "before_cursor_execute")
        def _background_statement(_connection: Any, _cursor: Any, statement: str,
                                  _parameters: Any, _context: Any, _many: bool) -> None:
            # Reads remain available to the lease checkpoint itself. Fence raw
            # SQL and ORM writes as well as the declared external adapters.
            if statement.lstrip().split(None, 1)[0].upper() not in {"SELECT", "PRAGMA", "EXPLAIN"}:
                check_background_write()

        @event.listens_for(self.sessions, "before_commit")
        def _background_commit(_session: Session) -> None:
            check_background_write()

        @event.listens_for(self.engine, "commit")
        def _background_connection_commit(_connection: Any) -> None:
            # Session.before_commit precedes ORM autoflush. Check again after
            # all statements finish and immediately before the DB commit.
            check_background_write()

        self.lock = threading.RLock()
        self._status_refresh_lock = ProcessFileRLock(path.with_name(path.name + ".status-refresh.lock"))

    def initialize(self) -> None:
        Base.metadata.create_all(self.engine)
        self._apply_additive_schema_migrations()
        install_catalog_revision(self.engine)
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)
        self.set_meta("schema_version", "2")

    def _apply_additive_schema_migrations(self) -> None:
        """Keep upgrades from early preview databases non-destructive."""
        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        if "media_items" in tables:
            columns = {str(row["name"]) for row in inspector.get_columns("media_items")}
        else:
            columns = set()
        if "media_items" in tables and "last_scraped_at" not in columns:
            with self.engine.begin() as connection:
                connection.execute(text("ALTER TABLE media_items ADD COLUMN last_scraped_at FLOAT"))
        if "agent_messages" in tables:
            message_columns = {str(row["name"]) for row in inspector.get_columns("agent_messages")}
            if "payload_json" not in message_columns:
                with self.engine.begin() as connection:
                    connection.execute(
                        text("ALTER TABLE agent_messages ADD COLUMN payload_json TEXT NOT NULL DEFAULT '{}'")
                    )
        if "invite_codes" in tables:
            invite_columns = {str(row["name"]) for row in inspector.get_columns("invite_codes")}
            if "name" not in invite_columns:
                with self.engine.begin() as connection:
                    connection.execute(text("ALTER TABLE invite_codes ADD COLUMN name VARCHAR(40) NOT NULL DEFAULT ''"))
        if "users" in tables:
            user_columns = {str(row["name"]) for row in inspector.get_columns("users")}
            if "session_epoch" not in user_columns:
                with self.engine.begin() as connection:
                    connection.execute(text("ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0"))
            if "email" not in user_columns:
                with self.engine.begin() as connection:
                    connection.execute(text("ALTER TABLE users ADD COLUMN email VARCHAR(254) NOT NULL DEFAULT ''"))
            if "email_push_enabled" not in user_columns:
                with self.engine.begin() as connection:
                    connection.execute(text("ALTER TABLE users ADD COLUMN email_push_enabled BOOLEAN NOT NULL DEFAULT 0"))
        if "media_roots" in tables:
            root_columns = {str(row["name"]) for row in inspector.get_columns("media_roots")}
            for column, definition in {
                "mount_type": "TEXT NOT NULL DEFAULT 'local'",
                "smb_server": "TEXT NOT NULL DEFAULT ''",
                "smb_share": "TEXT NOT NULL DEFAULT ''",
                "smb_vers": "TEXT NOT NULL DEFAULT ''",
                "scrape_sidecar": "BOOLEAN NOT NULL DEFAULT 0",
                "auto_scan_on_change": "BOOLEAN NOT NULL DEFAULT 1",
                "scan_mount_key": "TEXT NOT NULL DEFAULT ''",
                "scan_submounts_json": "TEXT NOT NULL DEFAULT '{}'",
                "scan_write_token": "TEXT NOT NULL DEFAULT ''",
                "scan_listing_fingerprint": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if column not in root_columns:
                    with self.engine.begin() as connection:
                        connection.execute(text(f"ALTER TABLE media_roots ADD COLUMN {column} {definition}"))

    def session(self) -> Session:
        return self.sessions()

    def get_meta(self, key: str, default: str = "") -> str:
        with self.session() as db:
            row = db.get(MetaEntry, key)
            return row.value if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.session() as db, db.begin():
            db.execute(
                sqlite_insert(MetaEntry)
                .values(key=key, value=value)
                .on_conflict_do_update(index_elements=[MetaEntry.key], set_={"value": value})
            )

    def update_meta(self, key: str, transform: Callable[[str], str]) -> None:
        """Serialize a short read/modify/write of one meta entry across processes."""
        with self.lock, self.session() as db, db.begin():
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(MetaEntry, key)
            value = transform(row.value if row else "")
            if row is None:
                db.add(MetaEntry(key=key, value=value))
            else:
                row.value = value

    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.scalar(select(CacheEntry).where(CacheEntry.namespace == namespace, CacheEntry.cache_key == key))
            if not row:
                return None
            return {"ts": row.updated_at, "expires_at": row.expires_at, "value": _load(row.value_json, None)}

    def cache_content_revision(self, namespace: str) -> str:
        """Opaque content fingerprint; callers never own raw cache storage."""
        ordered = select(*CacheEntry.__table__.c).where(
            CacheEntry.namespace == namespace
        ).order_by(CacheEntry.cache_key).subquery()
        statement = select(func.json_group_array(func.json_array(*ordered.c))).select_from(ordered)
        with self.session() as db:
            encoded = db.scalar(statement)
            if not isinstance(encoded, str):
                raise RuntimeError("cache content query did not serialize")
            return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def cache_entries(self, namespace: str, keys: list[str]) -> dict[str, dict[str, Any]]:
        """Bulk get_cache_entry for many keys; chunked to stay under SQLite host-parameter limits."""
        entries: dict[str, dict[str, Any]] = {}
        unique_keys = list(dict.fromkeys(key for key in keys if key))
        for start in range(0, len(unique_keys), CACHE_QUERY_CHUNK):
            with self.session() as db:
                rows = db.execute(
                    select(
                        CacheEntry.cache_key,
                        CacheEntry.updated_at,
                        CacheEntry.expires_at,
                        CacheEntry.value_json,
                    ).where(
                        CacheEntry.namespace == namespace,
                        CacheEntry.cache_key.in_(unique_keys[start : start + CACHE_QUERY_CHUNK]),
                    )
                ).all()
            for key, updated_at, expires_at, value_json in rows:
                entries[key] = {"ts": updated_at, "expires_at": expires_at, "value": _load(value_json, None)}
        return entries

    def cached_keys(self, namespace: str, keys: list[str]) -> set[str]:
        """Existence-only bulk lookup that avoids decoding cached values."""
        found: set[str] = set()
        unique_keys = list(dict.fromkeys(key for key in keys if key))
        for start in range(0, len(unique_keys), CACHE_QUERY_CHUNK):
            with self.session() as db:
                rows = db.scalars(
                    select(CacheEntry.cache_key).where(
                        CacheEntry.namespace == namespace,
                        CacheEntry.cache_key.in_(unique_keys[start : start + CACHE_QUERY_CHUNK]),
                    )
                ).all()
            found.update(rows)
        return found

    def set_cache(self, namespace: str, key: str, value: Any, expires_at: float | None = None, ts: float | None = None) -> None:
        self.set_cache_entries([(namespace, key, value, expires_at)], ts=ts)

    def set_cache_entries(self, entries: list[tuple[str, str, Any, float | None]], *, ts: float | None = None) -> None:
        """Publish related cache entries together in one SQLite transaction."""
        now = float(ts or time.time())
        with self.session() as db, db.begin():
            for namespace, key, value, expires_at in entries:
                self.upsert_cache_entry(db, namespace, key, value, now=now, expires_at=expires_at)

    @staticmethod
    def delete_cache_entry_in_session(db: Session, namespace: str, key: str) -> None:
        """Delete a cache row inside the caller's transaction (same-session variant)."""
        db.execute(delete(CacheEntry).where(CacheEntry.namespace == namespace, CacheEntry.cache_key == key))

    @staticmethod
    def upsert_cache_entry(
        db: Session, namespace: str, key: str, value: Any, *, now: float, expires_at: float | None = None,
    ) -> None:
        statement = sqlite_insert(CacheEntry).values(
            namespace=namespace, cache_key=key, value_json=_dump(value),
            created_at=now, updated_at=now, expires_at=expires_at,
        )
        db.execute(statement.on_conflict_do_update(
            index_elements=[CacheEntry.namespace, CacheEntry.cache_key],
            set_={"value_json": statement.excluded.value_json, "updated_at": now, "expires_at": expires_at},
        ))

    def delete_cache_entry(self, namespace: str, key: str) -> bool:
        with self.session() as db, db.begin():
            result = db.execute(
                delete(CacheEntry).where(
                    CacheEntry.namespace == namespace,
                    CacheEntry.cache_key == key,
                )
            )
            return bool(int(getattr(result, "rowcount", 0) or 0))

    def replace_cache_if_unchanged(self, namespace: str, key: str, expected: Any, value: Any | None) -> bool:
        """Replace a matching record, or insert if the expected record is absent."""
        if expected is None:
            if value is None:
                return False
            now = time.time()
            with self.session() as db, db.begin():
                result = db.execute(sqlite_insert(CacheEntry).values(
                    namespace=namespace, cache_key=key, value_json=_dump(value),
                    created_at=now, updated_at=now,
                ).on_conflict_do_nothing(index_elements=[CacheEntry.namespace, CacheEntry.cache_key]))
                return bool(int(getattr(result, "rowcount", 0) or 0))
        conditions = (
            CacheEntry.namespace == namespace,
            CacheEntry.cache_key == key,
            CacheEntry.value_json == _dump(expected),
        )
        statement = (
            delete(CacheEntry).where(*conditions) if value is None
            else update(CacheEntry).where(*conditions).values(value_json=_dump(value), updated_at=time.time())
        )
        with self.session() as db, db.begin():
            result = db.execute(statement)
            return bool(int(getattr(result, "rowcount", 0) or 0))

    def update_cache(self, namespace: str, key: str, mutator: Callable[[Any], Any]) -> Any:
        with self.lock:
            current = self.get_cache_entry(namespace, key)
            updated = mutator(copy.deepcopy(current.get("value") if current else None))
            self.set_cache(namespace, key, updated)
            return copy.deepcopy(updated)

    def iter_cache(self, namespace: str | None = None) -> list[tuple[str, str, dict[str, Any]]]:
        statement = select(CacheEntry)
        if namespace:
            statement = statement.where(CacheEntry.namespace == namespace)
        with self.session() as db:
            rows = db.scalars(statement).all()
            return [
                (
                    row.namespace,
                    row.cache_key,
                    {"ts": row.updated_at, "expires_at": row.expires_at, "value": _load(row.value_json, None)},
                )
                for row in rows
            ]

    def delete_expired_cache(
        self, namespace: str | None = None, *, now: float | None = None, retain_keys: set[str] | None = None,
    ) -> int:
        cutoff = float(now or time.time())
        statement = delete(CacheEntry).where(CacheEntry.expires_at.is_not(None), CacheEntry.expires_at <= cutoff)
        if namespace:
            statement = statement.where(CacheEntry.namespace == namespace)
        if retain_keys:
            retained = func.json_each(_dump(sorted(retain_keys))).table_valued("value")
            statement = statement.where(~CacheEntry.cache_key.in_(select(retained.c.value)))
        with self.session() as db, db.begin():
            result = db.execute(statement)
            return int(getattr(result, "rowcount", 0) or 0)

    def load_auth(self) -> dict[str, Any] | None:
        secret = self.get_meta("session_secret")
        guest_access = self.get_meta("auth_guest_access") == "1"
        try:
            guest_epoch = int(self.get_meta("auth_guest_epoch") or 0)
        except ValueError:
            guest_epoch = 0
        with self.session() as db:
            rows = db.scalars(select(UserRecord).order_by(UserRecord.created_at, UserRecord.username)).all()
        if not secret and not rows:
            return None
        return {
            "version": 1,
            "session_secret": secret or secrets.token_hex(32),
            "guest_access": guest_access,
            "guest_epoch": guest_epoch,
            "users": [
                {
                    "id": row.id,
                    "username": row.username,
                    "role": row.role,
                    "enabled": row.enabled,
                    "permissions": _load(row.permissions_json, []),
                    "password_hash": row.password_hash,
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                    "session_epoch": int(row.session_epoch or 0),
                    "email": str(row.email or ""),
                    "email_push_enabled": bool(row.email_push_enabled),
                }
                for row in rows
            ],
        }

    def save_auth(self, value: dict[str, Any]) -> None:
        with self.session() as db, db.begin():
            db.execute(delete(UserRecord))
            for user in value.get("users") or []:
                if not isinstance(user, dict) or not user.get("id") or not user.get("username"):
                    continue
                db.add(
                    UserRecord(
                        id=str(user["id"]),
                        username=str(user["username"]),
                        role=str(user.get("role") or "user"),
                        enabled=bool(user.get("enabled", True)),
                        permissions_json=_dump(user.get("permissions") or []),
                        password_hash=str(user.get("password_hash") or ""),
                        created_at=user.get("created_at"),
                        updated_at=user.get("updated_at"),
                        session_epoch=int(user.get("session_epoch") or 0),
                        email=str(user.get("email") or "")[:254],
                        email_push_enabled=bool(user.get("email_push_enabled")),
                    )
                )
        self.set_meta("session_secret", str(value.get("session_secret") or secrets.token_hex(32)))
        self.set_meta("auth_guest_access", "1" if value.get("guest_access") else "0")
        try:
            guest_epoch = int(value.get("guest_epoch") or 0)
        except (TypeError, ValueError):
            guest_epoch = 0
        self.set_meta("auth_guest_epoch", str(guest_epoch))

    def load_settings(self) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.get(AppSettingsRecord, 1)
            return _load(row.value_json, None) if row else None

    def save_settings(self, value: dict[str, Any]) -> None:
        now = time.time()
        statement = sqlite_insert(AppSettingsRecord).values(id=1, value_json=_dump(value), updated_at=now)
        statement = statement.on_conflict_do_update(
            index_elements=[AppSettingsRecord.id], set_={"value_json": _dump(value), "updated_at": now}
        )
        with self.session() as db, db.begin():
            db.execute(statement)

    def media_revision(self) -> tuple[int, int, int]:
        """Cheap monotone fingerprint of the media scan tables.

        富化快照缓存的失效键: 行数/最大 id 变化捕捉增删, 最大 mtime 变化
        捕捉就地更新。查询是全表聚合, 媒体库规模下毫秒级。
        """
        with self.session() as db:
            row = db.execute(
                select(
                    func.count(MediaFile.id),
                    func.coalesce(func.max(MediaFile.id), 0),
                    func.coalesce(func.max(MediaFile.mtime_ns), 0),
                )
            ).one()
        return (int(row[0]), int(row[1]), int(row[2]))

    def load_status(self) -> tuple[dict[str, Any] | None, float]:
        with self.session() as db:
            row = db.get(StatusSnapshot, 1)
            return (_load(row.value_json, None), row.generated_at) if row else (None, 0.0)

    def save_status(self, value: dict[str, Any], generated_at: float) -> None:
        statement = sqlite_insert(StatusSnapshot).values(id=1, value_json=_dump(value), generated_at=generated_at)
        statement = statement.on_conflict_do_update(
            index_elements=[StatusSnapshot.id], set_={"value_json": _dump(value), "generated_at": generated_at}
        )
        with self.session() as db, db.begin():
            db.execute(statement)

    def list_invites(self) -> list[dict[str, Any]]:
        import time as _time
        with self.session() as db:
            rows = db.scalars(select(InviteCode).order_by(InviteCode.id.desc())).all()
            out = []
            for row in rows:
                out.append({
                    "id": row.id, "code": row.code, "name": row.name, "created_by": row.created_by,
                    "permissions": _load(row.permissions_json, []),
                    "daily_traffic_limit_gb": float(row.daily_traffic_limit_gb),
                    "max_uses": int(row.max_uses), "used_count": int(row.used_count),
                    "expires_at": float(row.expires_at) if row.expires_at else None,
                    "expired": bool(row.expires_at and row.expires_at < _time.time()),
                    "disabled": bool(row.disabled), "created_at": float(row.created_at),
                })
            return out

    def invite_code_exists(self, code: str) -> bool:
        # 与 consume_invite 同语义: 号码大小写不敏感。
        with self.session() as db:
            row = db.execute(
                select(InviteCode.id).where(func.upper(InviteCode.code) == str(code).upper())
            ).first()
            return row is not None

    def create_invite(self, values: dict[str, Any]) -> dict[str, Any]:
        import time as _time
        now = _time.time()
        with self.session() as db, db.begin():
            row = InviteCode(
                code=str(values["code"]),
                name=str(values.get("name") or ""),
                created_by=str(values.get("created_by") or ""),
                permissions_json=_dump(values.get("permissions") or []),
                daily_traffic_limit_gb=float(values.get("daily_traffic_limit_gb") or 0),
                max_uses=int(values.get("max_uses") or 1),
                used_count=0,
                expires_at=values.get("expires_at"),
                disabled=False,
                created_at=now,
            )
            db.add(row)
            db.flush()
            return {"id": row.id, "code": row.code}

    def delete_invite(self, invite_id: int) -> bool:
        with self.session() as db, db.begin():
            row = db.get(InviteCode, invite_id)
            if not row:
                return False
            db.delete(row)
            return True

    def probe_invite(self, code: str) -> dict[str, Any] | None:
        """只读校验邀请码可用性(发码阶段), 不消耗次数。"""
        import time as _time
        now = _time.time()
        with self.session() as db:
            row = db.scalar(select(InviteCode).where(InviteCode.code == str(code).strip().upper()))
            if not row or row.disabled:
                return None
            if row.expires_at and float(row.expires_at) < now:
                return None
            if int(row.max_uses) > 0 and int(row.used_count) >= int(row.max_uses):
                return None
            return {"code": row.code}

    def consume_invite(self, code: str) -> dict[str, Any] | None:
        """校验并消耗一次使用次数; 无效/停用/过期/用尽返回 None。"""
        import time as _time
        now = _time.time()
        # BEGIN IMMEDIATE serializes the read/validate/increment across
        # processes: a deferred transaction let two concurrent registrations
        # read the same used_count and both commit +1, exceeding max_uses
        # (same race class watch_progress already fixed; audit 2026-10-11).
        with self.lock, self.session() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.scalar(select(InviteCode).where(InviteCode.code == str(code).strip().upper()))
            if not row or row.disabled:
                return None
            if row.expires_at and float(row.expires_at) < now:
                return None
            if int(row.max_uses) > 0 and int(row.used_count) >= int(row.max_uses):
                return None
            consumed = {
                "id": row.id, "code": row.code,
                "permissions": _load(row.permissions_json, []),
                "daily_traffic_limit_gb": float(row.daily_traffic_limit_gb),
            }
            row.used_count = int(row.used_count) + 1
            db.commit()
            return consumed

    def release_invite(self, code: str) -> None:
        """归还一次使用次数; 仅用于消费成功但注册流程随后失败的补偿。"""
        with self.lock, self.session() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.scalar(select(InviteCode).where(InviteCode.code == str(code).strip().upper()))
            if row is not None and int(row.used_count) > 0:
                row.used_count = int(row.used_count) - 1
            db.commit()

    def get_danmu_token(self, user_id: str) -> str | None:
        with self.session() as db:
            return db.scalar(select(DanmuCredential.token).where(DanmuCredential.user_id == user_id))

    def set_danmu_token(self, user_id: str, token: str) -> bool:
        active_user = select(UserRecord.id, literal(token)).where(UserRecord.id == user_id, UserRecord.enabled)
        statement = sqlite_insert(DanmuCredential).from_select(["user_id", "token"], active_user)
        statement = statement.on_conflict_do_update(
            index_elements=[DanmuCredential.user_id], set_={"token": statement.excluded.token},
        )
        with self.session() as db, db.begin():
            result = db.execute(statement)
            return bool(getattr(result, "rowcount", 0))

    def clear_danmu_token(self, user_id: str, expected: str | None = None) -> None:
        statement = delete(DanmuCredential).where(DanmuCredential.user_id == user_id)
        if expected is not None:
            statement = statement.where(DanmuCredential.token == expected)
        with self.session() as db, db.begin():
            db.execute(statement)

    def get_preferences(self, user_id: str) -> dict[str, Any]:
        with self.session() as db:
            row = db.get(UserPreference, user_id)
            return _load(row.value_json, {}) if row else {}

    def _write_preferences(self, user_id: str, value: dict[str, Any]) -> None:
        now = time.time()
        statement = sqlite_insert(UserPreference).values(user_id=user_id, value_json=_dump(value), updated_at=now)
        statement = statement.on_conflict_do_update(
            index_elements=[UserPreference.user_id], set_={"value_json": _dump(value), "updated_at": now}
        )
        with self.session() as db, db.begin():
            db.execute(statement)

    def patch_preferences(self, user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self.conditional_patch_preferences(user_id, patch)[1]

    def conditional_patch_preferences(
        self,
        user_id: str,
        patch: dict[str, Any],
        *,
        matches: Callable[[dict[str, Any]], bool] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Return the accepted write or the newer state under one SQLite writer lock."""
        # SQLite serializes the read/modify/write across repository instances
        # and processes, not merely threads using this Python object.
        with self.lock, self.session() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(UserPreference, user_id)
            value = _load(row.value_json, {}) if row else {}
            if matches is not None and not matches(value):
                return False, value
            value.update({key: val for key, val in patch.items() if val is not None})
            if row is None:
                row = UserPreference(user_id=user_id)
                db.add(row)
            row.value_json = _dump(value)
            row.updated_at = time.time()
            db.commit()
            return True, value

    def update_watch_progress(
        self,
        user_id: str,
        key: str,
        item: dict[str, Any],
        revision_ms: float | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Atomically merge an event revision, including across worker processes.

        Missing revision preserves legacy overwrite behavior. Event revisions
        are persisted separately from receipt time; seeking backwards is valid.
        """
        with self.lock, self.session() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(UserPreference, user_id)
            preferences = _load(row.value_json, {}) if row else {}
            raw_items = preferences.get("watch_progress")
            items: dict[str, Any] = raw_items if isinstance(raw_items, dict) else {}
            existing = items.get(key)
            if revision_ms is not None and isinstance(existing, dict):
                try:
                    stored_revision = existing.get("revision")
                    saved_revision = float(stored_revision) if stored_revision is not None else float(existing.get("updated_at") or 0) * 1000
                except (ValueError, TypeError):
                    saved_revision = 0.0
                if saved_revision > 0 and revision_ms <= saved_revision:
                    db.rollback()
                    return dict(existing), True
            saved = dict(item)
            saved["revision"] = revision_ms if revision_ms is not None else float(item.get("updated_at") or 0) * 1000
            items[key] = saved
            if len(items) > 500:
                def received_at(pair: tuple[str, Any]) -> float:
                    try:
                        return float(pair[1].get("updated_at") or 0) if isinstance(pair[1], dict) else 0.0
                    except (TypeError, ValueError):
                        return 0.0
                items = dict(sorted(items.items(), key=received_at, reverse=True)[:500])
            preferences["watch_progress"] = items
            if row is None:
                row = UserPreference(user_id=user_id)
                db.add(row)
            row.value_json = _dump(preferences)
            row.updated_at = time.time()
            db.commit()
            return saved, False

    @staticmethod
    def _agent_thread_payload(row: AgentThread) -> dict[str, Any]:
        return {
            "id": row.id,
            "owner_id": row.owner_id,
            "title": row.title,
            "state": row.state,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @staticmethod
    def _agent_message_payload(row: AgentMessage) -> dict[str, Any]:
        return {
            "id": row.id,
            "thread_id": row.thread_id,
            "role": row.role,
            "content": row.content,
            "citations": _load(row.citations_json, []),
            "payload": _load(row.payload_json, {}),
            "created_at": row.created_at,
        }

    @staticmethod
    def _agent_run_payload(row: AgentRun) -> dict[str, Any]:
        return {
            "id": row.id,
            "thread_id": row.thread_id,
            "owner_id": row.owner_id,
            "action_key": row.action_key,
            "job_id": row.job_id,
            "status": row.status,
            "mode": row.mode,
            "query": row.query,
            "intent": _load(row.intent_json, {}),
            "result": _load(row.result_json, {}),
            "error": row.error,
            "created_at": row.created_at,
            "started_at": row.started_at,
            "completed_at": row.completed_at,
            "updated_at": row.updated_at,
        }

    def create_agent_thread(self, owner_id: str, title: str, *, state: str = "active") -> dict[str, Any]:
        now = time.time()
        row = AgentThread(
            id=secrets.token_urlsafe(18),
            owner_id=owner_id,
            title=(title.strip() or "新的找番对话")[:160],
            state=str(state or "active")[:24],
            created_at=now,
            updated_at=now,
        )
        with self.session() as db, db.begin():
            db.add(row)
        return self._agent_thread_payload(row)

    def get_agent_thread(self, thread_id: str, owner_id: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.scalar(
                select(AgentThread).where(
                    AgentThread.id == thread_id,
                    AgentThread.owner_id == owner_id,
                )
            )
            return self._agent_thread_payload(row) if row else None

    # 旧版自动补全以小寻聊天 run 下发, 标题固定带「自动补全」加书名号前缀;
    # 这些历史会话不再展示在聊天列表(数据保留, 只从用户可见列表中隐藏)。
    LEGACY_BACKFILL_TITLE_PREFIX = "自动补全：《"
    # 旧版刮削确认调度同样写进了用户聊天; 新任务已改 hidden 系统会话,
    # 这里把存量会话从列表/配额/活跃判定中隐藏, 数据仍可按 id 读取。
    LEGACY_SCRAPE_REVIEW_TITLE_PREFIX = "媒体库扫描产生了"

    def list_agent_threads(self, owner_id: str, limit: int = 30) -> list[dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with self.session() as db:
            count_rows = db.execute(
                select(AgentMessage.thread_id, func.count(AgentMessage.id)).where(
                    AgentMessage.owner_id == owner_id
                ).group_by(AgentMessage.thread_id)
            ).all()
            counts: dict[str, int] = {str(thread_id): int(count) for thread_id, count in count_rows}
            rows = db.scalars(
                select(AgentThread)
                .where(
                    AgentThread.owner_id == owner_id,
                    AgentThread.state == "active",
                    ~AgentThread.title.like(f"{self.LEGACY_BACKFILL_TITLE_PREFIX}%"),
                    ~AgentThread.title.like(f"{self.LEGACY_SCRAPE_REVIEW_TITLE_PREFIX}%"),
                )
                .order_by(AgentThread.updated_at.desc())
                .limit(safe_limit)
            ).all()
            results: list[dict[str, Any]] = []
            for row in rows:
                payload = self._agent_thread_payload(row)
                message_count = int(counts.get(row.id, 0))
                payload["message_count"] = message_count
                latest = db.scalar(
                    select(AgentMessage.content)
                    .where(AgentMessage.thread_id == row.id, AgentMessage.owner_id == owner_id)
                    .order_by(AgentMessage.created_at.desc(), AgentMessage.id.desc())
                    .limit(1)
                )
                payload["last_message"] = re.sub(r"\s+", " ", str(latest or "")).strip()[:80]
                results.append(payload)
            return results

    def append_agent_message(
        self,
        thread_id: str,
        owner_id: str,
        role: str,
        content: str,
        citations: list[dict[str, Any]] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.lock, self.session() as db, db.begin():
            db.execute(text("BEGIN IMMEDIATE"))
            steering_id = (payload or {}).get("interject_run_id")
            if steering_id:
                active = db.scalar(select(AgentRun).where(
                    AgentRun.id == steering_id, AgentRun.owner_id == owner_id,
                    AgentRun.thread_id == thread_id,
                    AgentRun.status.in_(("queued", "planning", "researching", "composing")),
                ))
                if not active or db.scalar(select(AgentMessage.id).where(
                    AgentMessage.thread_id == thread_id, AgentMessage.role == "assistant",
                    func.json_extract(AgentMessage.payload_json, "$.run_id") == steering_id,
                )):
                    raise ValueError("当前任务已结束，请直接发送新消息")
            thread = db.scalar(
                select(AgentThread).where(
                    AgentThread.id == thread_id,
                    AgentThread.owner_id == owner_id,
                )
            )
            if not thread:
                raise ValueError("Agent 对话不存在")
            latest = float(
                db.scalar(
                    select(func.max(AgentMessage.created_at)).where(
                        AgentMessage.thread_id == thread_id,
                        AgentMessage.owner_id == owner_id,
                    )
                )
                or 0
            )
            now = max(time.time(), latest + 0.000001)
            row = AgentMessage(
                id=secrets.token_urlsafe(18),
                thread_id=thread_id,
                owner_id=owner_id,
                role=role[:24],
                content=content[:20_000],
                citations_json=_dump(citations or []),
                payload_json=_dump(payload or {}),
                created_at=now,
            )
            db.add(row)
            thread.updated_at = now
        return self._agent_message_payload(row)

    def list_agent_messages(self, thread_id: str, owner_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if not self.get_agent_thread(thread_id, owner_id):
            return []
        safe_limit = max(1, min(256, int(limit)))
        with self.session() as db:
            rows = db.scalars(
                select(AgentMessage)
                .where(AgentMessage.thread_id == thread_id, AgentMessage.owner_id == owner_id)
                .order_by(AgentMessage.created_at.desc(), AgentMessage.id.desc())
                .limit(safe_limit)
            ).all()
            return [self._agent_message_payload(row) for row in reversed(rows)]

    def latest_agent_run(self, thread_id: str, owner_id: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.scalar(
                select(AgentRun)
                .where(AgentRun.thread_id == thread_id, AgentRun.owner_id == owner_id)
                .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
                .limit(1)
            )
            return self._agent_run_payload(row) if row else None

    def latest_completed_agent_run(
        self,
        thread_id: str,
        owner_id: str,
        *,
        exclude_run_id: str = "",
    ) -> dict[str, Any] | None:
        statement = (
            select(AgentRun)
            .where(
                AgentRun.thread_id == thread_id,
                AgentRun.owner_id == owner_id,
                AgentRun.status == "completed",
            )
            .order_by(AgentRun.completed_at.desc(), AgentRun.created_at.desc())
            .limit(1)
        )
        if exclude_run_id:
            statement = statement.where(AgentRun.id != exclude_run_id)
        with self.session() as db:
            row = db.scalar(statement)
            return self._agent_run_payload(row) if row else None

    def create_agent_run(
        self,
        thread_id: str,
        owner_id: str,
        query: str,
        action_key: str,
        *, enforce_idle: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        now = time.time()
        try:
            with self.lock:
                with self.session() as db, db.begin():
                    db.execute(text("BEGIN IMMEDIATE"))
                    thread = db.scalar(
                        select(AgentThread).where(
                            AgentThread.id == thread_id,
                            AgentThread.owner_id == owner_id,
                        )
                    )
                    if not thread:
                        raise ValueError("Agent 对话不存在")
                    existing = db.scalar(
                        select(AgentRun).where(
                            AgentRun.owner_id == owner_id,
                            AgentRun.action_key == action_key,
                        )
                    )
                    if existing:
                        return self._agent_run_payload(existing), False
                    if enforce_idle:
                        busy = select(AgentRun.id).join(AgentThread, AgentThread.id == AgentRun.thread_id).where(
                            AgentRun.owner_id == owner_id,
                            AgentRun.status.in_(("queued", "planning", "researching", "composing")),
                            AgentThread.state == "system" if thread.state == "system" else AgentRun.thread_id == thread_id,
                        )
                        if db.scalar(busy):
                            raise ValueError("当前对话仍有 AI 任务正在执行，请稍后重试")
                    row = AgentRun(
                        id=secrets.token_urlsafe(18),
                        thread_id=thread_id,
                        owner_id=owner_id,
                        action_key=action_key,
                        query=query[:4_000],
                        status="queued",
                        mode="retrieval_only",
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(row)
                    thread.updated_at = now
                return self._agent_run_payload(row), True
        except IntegrityError:
            # The unique constraint is the cross-process idempotency boundary.
            existing_payload = self.get_agent_run_by_action(owner_id, action_key)
            if existing_payload:
                return existing_payload, False
            raise

    def get_agent_run(self, run_id: str, owner_id: str | None = None) -> dict[str, Any] | None:
        statement = select(AgentRun).where(AgentRun.id == run_id)
        if owner_id is not None:
            statement = statement.where(AgentRun.owner_id == owner_id)
        with self.session() as db:
            row = db.scalar(statement)
            return self._agent_run_payload(row) if row else None

    def get_agent_run_by_action(self, owner_id: str, action_key: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.scalar(
                select(AgentRun).where(
                    AgentRun.owner_id == owner_id,
                    AgentRun.action_key == action_key,
                )
            )
            return self._agent_run_payload(row) if row else None

    def active_agent_run(self, owner_id: str, *, hidden: bool = False, thread_id: str = "") -> dict[str, Any] | None:
        # 自动补全等系统 run 使用 state=system 的隐藏会话: 不阻塞用户当面
        # 找番, 也不出现在「小寻」的会话/运行列表里; hidden=True 时反向
        # 只查隐藏会话, 用于串行化后台自动检索。
        with self.session() as db:
            statement = (
                select(AgentRun)
                .join(AgentThread, AgentThread.id == AgentRun.thread_id)
                .where(
                    AgentRun.owner_id == owner_id,
                    AgentRun.status.in_(("queued", "planning", "researching", "composing")),
                )
            )
            if thread_id:
                statement = statement.where(AgentRun.thread_id == thread_id)
            if hidden:
                statement = statement.where(AgentThread.state == "system")
            else:
                statement = statement.where(
                    AgentThread.state == "active",
                    ~AgentThread.title.like(f"{self.LEGACY_BACKFILL_TITLE_PREFIX}%"),
                    ~AgentThread.title.like(f"{self.LEGACY_SCRAPE_REVIEW_TITLE_PREFIX}%"),
                )
            row = db.scalar(statement.order_by(AgentRun.created_at.asc()).limit(1))
            return self._agent_run_payload(row) if row else None

    def list_agent_runs(self, owner_id: str, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit)))
        with self.session() as db:
            rows = db.scalars(
                select(AgentRun)
                .join(AgentThread, AgentThread.id == AgentRun.thread_id)
                .where(
                    AgentRun.owner_id == owner_id,
                    AgentThread.state == "active",
                    ~AgentThread.title.like(f"{self.LEGACY_BACKFILL_TITLE_PREFIX}%"),
                    ~AgentThread.title.like(f"{self.LEGACY_SCRAPE_REVIEW_TITLE_PREFIX}%"),
                )
                .order_by(AgentRun.created_at.desc())
                .limit(safe_limit)
            ).all()
            return [self._agent_run_payload(row) for row in rows]

    def agent_run_count_since(self, owner_id: str, since: float) -> int:
        with self.session() as db:
            return int(
                db.scalar(
                    select(func.count())
                    .select_from(AgentRun)
                    .join(AgentThread, AgentThread.id == AgentRun.thread_id)
                    .where(
                        AgentRun.owner_id == owner_id,
                        AgentThread.state == "active",
                        ~AgentThread.title.like(f"{self.LEGACY_BACKFILL_TITLE_PREFIX}%"),
                        ~AgentThread.title.like(f"{self.LEGACY_SCRAPE_REVIEW_TITLE_PREFIX}%"),
                        AgentRun.created_at >= since,
                    )
                )
                or 0
            )

    def update_agent_run(self, run_id: str, **values: Any) -> dict[str, Any] | None:
        allowed = {"job_id", "status", "mode", "intent", "result", "error", "started_at", "completed_at"}
        with self.session() as db, db.begin():
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(AgentRun, run_id)
            if not row:
                return None
            # Late streams, cancellation and action progress must not replace a published answer.
            if row.status == "completed":
                values = {key: value for key, value in values.items() if key == "job_id" and not row.job_id}
                if not values:
                    return self._agent_run_payload(row)
            for key, value in values.items():
                if key not in allowed:
                    continue
                if key == "intent":
                    row.intent_json = _dump(value or {})
                elif key == "result":
                    row.result_json = _dump(value or {})
                else:
                    setattr(row, key, value)
            row.updated_at = time.time()
        return self._agent_run_payload(row)

    @staticmethod
    def _agent_external_follow_payload(row: AgentExternalFollow) -> dict[str, Any]:
        return {
            "id": row.id,
            "owner_id": row.owner_id,
            "proposal_id": row.proposal_id,
            "title": row.title,
            "original_title": row.original_title,
            "bangumi_subject_id": row.bangumi_subject_id,
            "status": row.status,
            "submitted_sources": _load(row.submitted_sources_json, []),
            "last_checked_at": row.last_checked_at,
            "next_check_at": row.next_check_at,
            "error": row.error,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def ensure_agent_external_follow(
        self,
        owner_id: str,
        proposal_id: str,
        title: str,
        original_title: str = "",
        bangumi_subject_id: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = time.time()
        with self.lock, self.session() as db, db.begin():
            row = db.scalar(
                select(AgentExternalFollow).where(
                    AgentExternalFollow.owner_id == owner_id,
                    AgentExternalFollow.proposal_id == proposal_id,
                )
            )
            if row:
                return self._agent_external_follow_payload(row), False
            # A proposal id belongs to one Agent answer and therefore changes
            # when the user repeats the same request.  The durable follow is a
            # work-level concept: reuse the active row for the same Bangumi
            # subject so repeated conversations cannot create parallel polling
            # loops and duplicate task history.
            if bangumi_subject_id:
                row = db.scalar(
                    select(AgentExternalFollow)
                    .where(
                        AgentExternalFollow.owner_id == owner_id,
                        AgentExternalFollow.bangumi_subject_id == bangumi_subject_id,
                        AgentExternalFollow.status == "active",
                    )
                    .order_by(AgentExternalFollow.created_at.asc())
                )
                if row:
                    return self._agent_external_follow_payload(row), False
            elif title:
                rows = db.scalars(
                    select(AgentExternalFollow).where(
                        AgentExternalFollow.owner_id == owner_id,
                        AgentExternalFollow.status == "active",
                    )
                ).all()
                normalized_title = title.strip().casefold()
                row = next(
                    (
                        candidate
                        for candidate in rows
                        if candidate.title.strip().casefold() == normalized_title
                        or (
                            original_title
                            and candidate.original_title.strip().casefold()
                            == original_title.strip().casefold()
                        )
                    ),
                    None,
                )
                if row:
                    return self._agent_external_follow_payload(row), False
            row = AgentExternalFollow(
                id=secrets.token_urlsafe(18),
                owner_id=owner_id,
                proposal_id=proposal_id,
                title=title[:512],
                original_title=original_title[:512],
                bangumi_subject_id=bangumi_subject_id,
                status="active",
                submitted_sources_json="[]",
                next_check_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
        return self._agent_external_follow_payload(row), True

    def get_agent_external_follow(self, follow_id: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.get(AgentExternalFollow, follow_id)
            return self._agent_external_follow_payload(row) if row else None

    def due_agent_external_follows(self, now: float | None = None, limit: int = 2) -> list[dict[str, Any]]:
        current = time.time() if now is None else float(now)
        safe_limit = max(1, min(20, int(limit)))
        with self.session() as db:
            rows = db.scalars(
                select(AgentExternalFollow)
                .where(
                    AgentExternalFollow.status == "active",
                    AgentExternalFollow.next_check_at <= current,
                )
                .order_by(AgentExternalFollow.next_check_at.asc())
                .limit(safe_limit)
            ).all()
            return [self._agent_external_follow_payload(row) for row in rows]

    def update_agent_external_follow(self, follow_id: str, **values: Any) -> dict[str, Any] | None:
        allowed = {
            "status",
            "submitted_sources",
            "last_checked_at",
            "next_check_at",
            "error",
        }
        with self.session() as db, db.begin():
            row = db.get(AgentExternalFollow, follow_id)
            if not row:
                return None
            for key, value in values.items():
                if key not in allowed:
                    continue
                if key == "submitted_sources":
                    row.submitted_sources_json = _dump(list(value or []))
                else:
                    setattr(row, key, value)
            row.updated_at = time.time()
        return self._agent_external_follow_payload(row)

    def delete_user_personal_state(self, user_id: str) -> None:
        """Remove mutable personal state while retaining audit and task history."""
        with self.session() as db, db.begin():
            db.execute(delete(UserPreference).where(UserPreference.user_id == user_id))
            db.execute(delete(DanmuCredential).where(DanmuCredential.user_id == user_id))
            db.execute(delete(AgentThread).where(AgentThread.owner_id == user_id))
            db.execute(delete(AgentExternalFollow).where(AgentExternalFollow.owner_id == user_id))
            db.execute(
                update(QrLoginTicket)
                .where(
                    QrLoginTicket.approved_user_id == user_id,
                    QrLoginTicket.state.in_(("pending", "approved")),
                )
                .values(state="canceled")
            )

    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool:
        return self._acquire_lease(key, owner, seconds, wait=True)

    def try_acquire_lease(self, key: str, owner: str, seconds: float) -> bool:
        """Defer when the refresh publisher or a SQLite writer is active."""
        try:
            return self._acquire_lease(key, owner, seconds, wait=False)
        except LockBusy:
            return False
        except OperationalError as exc:
            # SQLite extended result codes keep the primary code in the low byte.
            code = getattr(exc.orig, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return False
            raise

    def _acquire_lease(self, key: str, owner: str, seconds: float, *, wait: bool) -> bool:
        guard: contextlib.AbstractContextManager[Any] = contextlib.nullcontext()
        if key == "status-refresh":
            guard = self._status_refresh_lock if wait else self._status_refresh_lock.nonblocking()
        with guard, self.session() as db, db.begin():
            # SQLite can wait longer than the entire lease. Take writer admission
            # before reading the clock, including on the first INSERT.
            if wait:
                db.execute(text("BEGIN IMMEDIATE"))
            else:
                previous = int(db.execute(text("PRAGMA busy_timeout")).scalar_one())
                try:
                    db.execute(text("PRAGMA busy_timeout=0"))
                    db.execute(text("BEGIN IMMEDIATE"))
                finally:
                    # The setting belongs to the pooled connection, not the transaction.
                    db.execute(text(f"PRAGMA busy_timeout={previous}"))
            now = time.time()
            claim = sqlite_insert(WorkerLease).values(key=key, owner=owner, expires_at=now + seconds)
            result = db.execute(claim.on_conflict_do_update(
                index_elements=[WorkerLease.key],
                set_={"owner": owner, "expires_at": claim.excluded.expires_at},
                where=or_(WorkerLease.expires_at <= now, WorkerLease.owner == owner),
            ))
            return int(getattr(result, "rowcount", 0) or 0) == 1

    def lease_active(self, key: str) -> bool:
        """Read-only liveness check used to avoid recovering a live executor."""
        with self.session() as db:
            row = db.get(WorkerLease, key)
            return bool(row is not None and row.expires_at > time.time())

    def lease_owned(self, key: str, owner: str) -> bool:
        """Read-only checkpoint; an expired owner cannot resurrect its round."""
        with self.session() as db:
            row = db.get(WorkerLease, key)
            return bool(row is not None and row.owner == owner and row.expires_at > time.time())

    def renew_lease(self, key: str, owner: str, seconds: float) -> bool:
        """Atomically extend an unexpired owner; never claim or resurrect loss."""
        with self.session() as db, db.begin():
            # Acquire SQLite writer admission first: busy_timeout can wait 30s.
            # Sampling before that wait would resurrect a meanwhile-expired owner.
            db.execute(text("BEGIN IMMEDIATE"))
            now = time.time()
            result = db.execute(update(WorkerLease).where(
                WorkerLease.key == key, WorkerLease.owner == owner, WorkerLease.expires_at > now,
            ).values(expires_at=now + seconds))
            return int(getattr(result, "rowcount", 0) or 0) == 1

    def release_lease(self, key: str, owner: str) -> None:
        guard = self._status_refresh_lock if key == "status-refresh" else contextlib.nullcontext()
        # Ownership-qualified release is lifecycle cleanup, allowed after the
        # owning execution has stopped; it cannot delete another owner's lease.
        with background_write_control(None), guard, self.session() as db, db.begin():
            db.execute(delete(WorkerLease).where(WorkerLease.key == key, WorkerLease.owner == owner))

    def status_refresh_owned(self, owner: str) -> bool:
        with self.session() as db:
            row = db.get(WorkerLease, "status-refresh")
            return bool(row is not None and row.owner == owner and row.expires_at > time.time())

    def commit_status_refresh(self, owner: str, callback: Callable[[], None]) -> bool:
        """Fence publication against cross-process lease expiry and takeover.

        Close the read session before the callback, which may open its own write
        transaction. All status-refresh acquire/release operations share this lock.
        Other worker leases retain their existing independent SQL arbitration.
        """
        with self._status_refresh_lock:
            with self.session() as db:
                row = db.get(WorkerLease, "status-refresh")
                valid = row is not None and row.owner == owner and row.expires_at > time.time()
            if not valid:
                return False
            callback()
            return True

    def create_upload(self, owner_id: str, filename: str, total_size: int, upload_dir: Path, metadata: dict[str, Any]) -> dict[str, Any]:
        upload_id = secrets.token_urlsafe(18)
        chunk_size = 8 * 1024 * 1024
        temp_path = upload_dir / f"{upload_id}.part"
        with os.fdopen(os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            observed = os.fstat(handle.fileno())
            identity = observed.st_dev, observed.st_ino
            now = time.time()
            try:
                with self.session() as db, db.begin():
                    db.add(
                        ResumableUpload(
                            id=upload_id,
                            owner_id=owner_id,
                            filename=filename,
                            total_size=total_size,
                            received_size=0,
                            chunk_size=chunk_size,
                            state="uploading",
                            temp_path=str(temp_path),
                            metadata_json=_dump({**metadata, PART_IDENTITY: list(identity)}),
                            created_at=now,
                            updated_at=now,
                        )
                    )
            except Exception:
                with contextlib.suppress(OSError):
                    UploadSessionPart(temp_path, identity).discard()
                raise
        return self.get_upload(upload_id, owner_id) or {}

    def get_upload(self, upload_id: str, owner_id: str) -> dict[str, Any] | None:
        with self.session() as db:
            row = db.get(ResumableUpload, upload_id)
            if not row or row.owner_id != owner_id:
                return None
            return {
                "id": row.id,
                "filename": row.filename,
                "total_size": row.total_size,
                "received_size": row.received_size,
                "chunk_size": row.chunk_size,
                "state": row.state,
                "temp_path": row.temp_path,
                "metadata": _load(row.metadata_json, {}),
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }

    def update_upload_progress(
        self,
        upload_id: str,
        owner_id: str,
        received_size: int,
        state: str = "uploading",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.session() as db, db.begin():
            row = db.get(ResumableUpload, upload_id)
            if not row or row.owner_id != owner_id:
                raise ValueError("upload not found")
            row.received_size = received_size
            row.state = state
            if metadata:
                current = _load(row.metadata_json, {})
                if not isinstance(current, dict):
                    current = {}
                current.update({key: value for key, value in metadata.items() if key != PART_IDENTITY})
                row.metadata_json = _dump(current)
            row.updated_at = time.time()
        return self.get_upload(upload_id, owner_id) or {}

    def complete_upload_if_unchanged(
        self, upload_id: str, owner_id: str, previous_metadata: dict[str, Any], metadata: dict[str, Any],
    ) -> bool:
        with self.session() as db, db.begin():
            result = db.execute(update(ResumableUpload).where(
                ResumableUpload.id == upload_id,
                ResumableUpload.owner_id == owner_id,
                ResumableUpload.received_size == ResumableUpload.total_size,
                ResumableUpload.state.in_(("uploading", "uploaded", "installed", "expired")),
                ResumableUpload.metadata_json == _dump(previous_metadata),
            ).values(state="completed", metadata_json=_dump(metadata), updated_at=time.time()))
            return getattr(result, "rowcount", 0) == 1

    def find_resumable_upload(
        self, owner_id: str, filename: str, total_size: int, cutoff: float, resume_key: str
    ) -> dict[str, Any] | None:
        """Find a live session for the same owner, file sample and destination."""
        with self.session() as db:
            row = db.scalars(
                select(ResumableUpload)
                .where(
                    ResumableUpload.owner_id == owner_id,
                    ResumableUpload.filename == filename,
                    ResumableUpload.total_size == total_size,
                    ResumableUpload.state.in_(("uploading", "installed")),
                    ResumableUpload.updated_at >= cutoff,
                    func.json_extract(ResumableUpload.metadata_json, "$.resume_key") == resume_key,
                )
                .order_by(ResumableUpload.updated_at.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        return self.get_upload(str(row.id), owner_id)

    def active_upload_stats(self, owner_id: str) -> tuple[int, int]:
        """(count, declared_bytes) of the user's staged uploads that have not been installed."""
        with self.session() as db:
            rows = db.execute(
                select(ResumableUpload.state, ResumableUpload.total_size).where(
                    ResumableUpload.owner_id == owner_id,
                    ResumableUpload.state.in_(("uploading", "uploaded")),
                )
            ).all()
        return len(rows), sum(int(size or 0) for _state, size in rows)

    def stale_uploading_uploads(self, cutoff: float) -> list[dict[str, Any]]:
        """Staged uploads with no activity since cutoff."""
        with self.session() as db:
            rows = db.scalars(
                select(ResumableUpload).where(
                    ResumableUpload.state.in_(("uploading", "uploaded")),
                    ResumableUpload.updated_at < cutoff,
                )
            ).all()
        return [
            {"id": row.id, "owner_id": row.owner_id, "temp_path": row.temp_path}
            for row in rows
        ]

    def expire_upload(self, upload_id: str, *, before: float | None = None) -> bool:
        """Expire only a staged row that meets the caller's stale cutoff."""
        statement = update(ResumableUpload).where(
            ResumableUpload.id == upload_id, ResumableUpload.state.in_(("uploading", "uploaded"))
        )
        if before is not None:
            statement = statement.where(ResumableUpload.updated_at < before)
        with self.session() as db, db.begin():
            result = db.execute(statement.values(state="expired", updated_at=time.time()))
            return getattr(result, "rowcount", 0) == 1

    def record_audit(
        self,
        request_id: str,
        actor_id: str | None,
        action: str,
        resource: str,
        details: dict[str, Any],
    ) -> None:
        resource, details = audit_payload(action, resource, details)
        with self.session() as db, db.begin():
            row = AuditEvent(
                request_id=request_id[:64],
                actor_id=(actor_id or None),
                action=action[:120],
                resource=resource[:255],
                details_json=_dump(details),
                created_at=time.time(),
            )
            db.add(row)
            trim_events(db, row)

    def create_qr_login_ticket(
        self,
        ticket_id: str,
        secret_hash: str,
        requester_device: str,
        expires_at: float,
    ) -> dict[str, Any]:
        now = time.time()
        with self.session() as db, db.begin():
            db.execute(delete(QrLoginTicket).where(QrLoginTicket.expires_at < now - 24 * 60 * 60))
            db.add(
                QrLoginTicket(
                    id=ticket_id,
                    secret_hash=secret_hash,
                    state="pending",
                    requester_device=requester_device[:120],
                    created_at=now,
                    expires_at=expires_at,
                )
            )
        return {
            "id": ticket_id,
            "state": "pending",
            "requester_device": requester_device[:120],
            "created_at": now,
            "expires_at": expires_at,
        }

    @staticmethod
    def _qr_ticket_payload(row: QrLoginTicket) -> dict[str, Any]:
        return {
            "id": row.id,
            "secret_hash": row.secret_hash,
            "state": row.state,
            "approved_user_id": row.approved_user_id,
            "requester_device": row.requester_device,
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "approved_at": row.approved_at,
            "consumed_at": row.consumed_at,
        }

    def inspect_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None:
        now = time.time()
        with self.session() as db, db.begin():
            row = db.get(QrLoginTicket, ticket_id)
            if not row or not hmac.compare_digest(row.secret_hash, secret_hash):
                return None
            if row.expires_at <= now and row.state in {"pending", "approved"}:
                row.state = "expired"
            return self._qr_ticket_payload(row)

    def approve_qr_login_ticket(
        self,
        ticket_id: str,
        secret_hash: str,
        user_id: str,
    ) -> dict[str, Any] | None:
        now = time.time()
        with self.session() as db, db.begin():
            changed = db.execute(
                update(QrLoginTicket)
                .where(
                    QrLoginTicket.id == ticket_id,
                    QrLoginTicket.secret_hash == secret_hash,
                    QrLoginTicket.state == "pending",
                    QrLoginTicket.expires_at > now,
                )
                .values(
                    state="approved",
                    approved_user_id=user_id,
                    approved_at=now,
                )
            )
            row = db.get(QrLoginTicket, ticket_id)
            if not row or not hmac.compare_digest(row.secret_hash, secret_hash):
                return None
            if row.expires_at <= now and row.state in {"pending", "approved"}:
                row.state = "expired"
            payload = self._qr_ticket_payload(row)
            payload["approved_now"] = int(getattr(changed, "rowcount", 0) or 0) == 1
            return payload

    def consume_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None:
        now = time.time()
        with self.session() as db, db.begin():
            changed = db.execute(
                update(QrLoginTicket)
                .where(
                    QrLoginTicket.id == ticket_id,
                    QrLoginTicket.secret_hash == secret_hash,
                    QrLoginTicket.state == "approved",
                    QrLoginTicket.expires_at > now,
                )
                .values(state="consumed", consumed_at=now)
            )
            row = db.get(QrLoginTicket, ticket_id)
            if not row or not hmac.compare_digest(row.secret_hash, secret_hash):
                return None
            if row.expires_at <= now and row.state in {"pending", "approved"}:
                row.state = "expired"
            payload = self._qr_ticket_payload(row)
            payload["consumed_now"] = int(getattr(changed, "rowcount", 0) or 0) == 1
            return payload

    def cancel_qr_login_ticket(self, ticket_id: str, secret_hash: str) -> dict[str, Any] | None:
        with self.session() as db, db.begin():
            row = db.get(QrLoginTicket, ticket_id)
            if not row or not hmac.compare_digest(row.secret_hash, secret_hash):
                return None
            if row.state == "pending":
                row.state = "canceled"
            return self._qr_ticket_payload(row)

    def audit_events(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        with self.session() as db:
            rows = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(safe_limit)).all()
            events = []
            for row in rows:
                resource, details = audit_payload(row.action, row.resource, _load(row.details_json, {}))
                events.append({
                    "id": row.id,
                    "request_id": row.request_id,
                    "actor_id": row.actor_id,
                    "action": row.action,
                    "resource": resource,
                    "details": details,
                    "created_at": row.created_at,
                })
            return events
