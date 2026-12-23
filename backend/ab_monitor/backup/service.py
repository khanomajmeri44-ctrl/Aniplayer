"""Collect, inspect and restore the complete AniPlayer state.

An export bundles:
- the whole SQLite state (accounts with password hashes, session secret, all
  application settings including credential keys, media library, scrape
  records, subscriptions, watch progress, invite codes, agent history,
  caches) taken as a consistent ``sqlite3`` backup-API snapshot, and
- every regular file under the secrets sidecar directory (OpenList admin
  password today), restored with 0600 permissions.

Import validates the decrypted snapshot (SQLite ``quick_check`` plus the
presence of the core tables) before anything is touched, backs the current
state up under ``backups/import-<stamp>/`` and restores through SQLite's own writer transaction.
Restart reloads process-local settings. The live inode and WAL remain owned by SQLite.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets as _secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .. import __version__
from .vault import encrypt_bundle, open_bundle, payload_chunks

_IMPORT_LOCKS_GUARD = threading.Lock()
_IMPORT_THREAD_LOCKS: dict[str, threading.Lock] = {}


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _IMPORT_LOCKS_GUARD:
        lock = _IMPORT_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _IMPORT_THREAD_LOCKS[key] = lock
        return lock

INNER_FORMAT = "aniplayer-backup-inner"
INNER_VERSION = 1
BUNDLE_EXTENSION = ".anipbk"
_MAX_MANIFEST_BYTES = 16 * 1024**2
_REQUIRED_TABLES = ("users", "app_settings", "meta_entries")
_SUMMARY_TABLES = (
    "users",
    "media_roots",
    "media_items",
    "media_files",
    "subscription_bangumi",
    "subscription_rss",
    "subscription_torrent",
    "user_preferences",
    "invite_codes",
    "scrape_candidates",
    "agent_threads",
    "agent_messages",
    "agent_runs",
    "cache_entries",
    "audit_events",
)


class BackupServiceError(ValueError):
    """Validation failures that must not touch the current state."""


def _now_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime())


class BackupService:
    def __init__(self, state_db: Path, secrets_dir: Path, backups_dir: Path) -> None:
        self.state_db = state_db
        self.secrets_dir = secrets_dir
        self.backups_dir = backups_dir

    # ------------------------------------------------------------------ export
    def export_bundle(self, password: str) -> tuple[str, bytes]:
        with self._state_lock():
            if not self.state_db.exists():
                raise BackupServiceError("尚未找到状态数据库，无法导出")
            state_bytes = self._snapshot_state()
            secret_files = self._read_secret_files()
        inner = {
            "format": INNER_FORMAT,
            "inner_version": INNER_VERSION,
            "secrets": {
                name: base64.b64encode(payload).decode("ascii")
                for name, payload in secret_files.items()
            },
        }
        inner_bytes = json.dumps(inner, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(inner_bytes) > _MAX_MANIFEST_BYTES:
            raise BackupServiceError("备份配套文件过大")
        header = {
            "format": "aniplayer-backup",
            "version": 1,
            "app_version": __version__,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "state_bytes": len(state_bytes),
            "secret_files": sorted(secret_files),
        }
        filename = f"aniplayer-backup-{_now_stamp()}{BUNDLE_EXTENSION}"
        blob = encrypt_bundle(inner_bytes + b"\n" + state_bytes, password, header=header)
        return filename, blob

    def _snapshot_state(self) -> bytes:
        source = sqlite3.connect(f"file:{self.state_db}?mode=ro", uri=True)
        try:
            with contextlib.closing(sqlite3.connect(":memory:")) as target:
                source.backup(target)
                payload = target.serialize()
            if not isinstance(payload, (bytes, bytearray)) or not payload:
                raise BackupServiceError("状态快照为空，无法导出")
            return bytes(payload)
        finally:
            source.close()

    def _read_secret_files(self) -> dict[str, bytes]:
        if not self.secrets_dir.is_dir():
            return {}
        out: dict[str, bytes] = {}
        for entry in sorted(self.secrets_dir.iterdir()):
            if entry.is_file() and not entry.is_symlink() and not entry.name.startswith("."):
                self._validate_secret_name(entry.name)
                out[entry.name] = entry.read_bytes()
        return out

    # ----------------------------------------------------------------- inspect
    def inspect_bundle(self, blob: bytes, password: str) -> dict[str, Any]:
        header, _secrets_map, state_path = self._open_bundle(blob, password)
        try:
            return {
                "ok": True,
                "format": header.get("format"),
                "backup_version": header.get("version"),
                "app_version": header.get("app_version"),
                "created_at": header.get("created_at"),
                "secret_files": header.get("secret_files") or [],
                "tables": header.get("table_counts") or {},
            }
        finally:
            shutil.rmtree(state_path.parent)

    # ------------------------------------------------------------------ import
    @contextlib.contextmanager
    def _state_lock(self) -> Iterator[None]:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        thread_lock = _thread_lock_for(self.state_db)
        lock_file = self.backups_dir / ".state.lock"
        with thread_lock:
            fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                if os.name == "posix":
                    fcntl: Any = __import__("fcntl")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    self._recover_locked()
                    yield
                finally:
                    if os.name == "posix":
                        fcntl = __import__("fcntl")
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def import_bundle(self, blob: bytes, password: str) -> dict[str, Any]:
        with self._state_lock():
            header, secret_payloads, state_path = self._open_bundle(blob, password)
            staged_secrets: list[tuple[Path, Path]] = []
            try:
                prior = self._read_secret_files()
                staged_secrets = self._stage_secret_files(secret_payloads)
                token = _secrets.token_hex(16)
                backup_path: Path | None = None
                published = False

                def progress(status: int, remaining: int, total: int) -> None:
                    nonlocal backup_path, published
                    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise BackupServiceError("数据库正在写入，请稍后重试")
                    # SQLITE_OK between steps holds the destination writer lock.
                    # Other processes cannot commit between safety snapshot and restore.
                    if status != sqlite3.SQLITE_OK:
                        return
                    if backup_path is None:
                        backup_path = self._backup_current_state(prior)
                        if backup_path is None:
                            raise BackupServiceError("无法创建安全副本")
                    if remaining == 1 and not published:
                        self._finalize_state_swap()
                        self._record_restore(token, backup_path.parent, staged_secrets, state_path.parent, prior)
                        self._commit_secret_files(staged_secrets)
                        if staged_secrets:
                            self._sync_dir(self.secrets_dir)
                        published = True

                self.state_db.parent.mkdir(parents=True, exist_ok=True)
                with contextlib.closing(sqlite3.connect(state_path)) as source:
                    source.execute("INSERT INTO meta_entries(key,value) VALUES (?,?)", (self._key(token), token))
                    source.commit()
                    if source.execute("PRAGMA page_count").fetchone()[0] < 2:
                        raise BackupServiceError("无法分阶段恢复此备份")
                    with contextlib.closing(sqlite3.connect(self.state_db)) as live:
                        source.backup(live, pages=1, progress=progress)
                if not published or not self._recover_locked():
                    raise BackupServiceError("无法确认数据库恢复，请检查安全副本")
                return {
                    "ok": True,
                    "created_at": header.get("created_at"),
                    "app_version": header.get("app_version"),
                    "secret_files": sorted(secret_payloads),
                    "table_counts": header.get("table_counts") or {},
                    "safety_backup": str(backup_path) if backup_path else None,
                    "restart_required": True,
                }
            except BaseException:
                self._recover_locked()
                raise
            finally:
                with contextlib.ExitStack() as cleanup:
                    if state_path.parent.exists():
                        cleanup.callback(shutil.rmtree, state_path.parent)
                    for tmp, _ in staged_secrets:
                        cleanup.callback(tmp.unlink, missing_ok=True)

    def _open_bundle(self, blob: bytes, password: str) -> tuple[dict[str, Any], dict[str, bytes], Path]:
        with open_bundle(blob, password) as (header, stream):
            if header.get("format") != "aniplayer-backup":
                raise BackupServiceError("该文件不是 AniPlayer 全量备份")
            if type(header.get("version")) is not int or header["version"] != 1:
                raise BackupServiceError("备份版本不受支持")
            size = header.get("state_bytes")
            if "state_bytes" in header and (type(size) is not int or size <= 0):
                raise BackupServiceError("备份数据库长度无效")
            line = stream.readline(_MAX_MANIFEST_BYTES + 1)
            if not line.endswith(b"\n"):
                raise BackupServiceError("备份配套文件清单过大或已损坏")
            try:
                inner = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError) as exc:
                raise BackupServiceError("备份内容已损坏") from exc
            if not isinstance(inner, dict) or inner.get("format") != INNER_FORMAT:
                raise BackupServiceError("备份内容格式不受支持")
            if type(inner.get("inner_version")) is not int or inner["inner_version"] != INNER_VERSION:
                raise BackupServiceError("备份内容版本不受支持")
            files = self._decode_secret_files(inner)
            names = header.get("secret_files", sorted(files))
            if (not isinstance(names, list) or not all(isinstance(name, str) for name in names)
                    or sorted(names) != sorted(files)):
                raise BackupServiceError("备份配套文件清单与内容不一致")
            header["secret_files"] = sorted(files)
            state_path = self._stage_state(payload_chunks(stream, len(line)), size)
        try:
            header["table_counts"] = self._validate_staged_state(state_path)
        except BaseException as exc:
            shutil.rmtree(state_path.parent)
            if isinstance(exc, sqlite3.DatabaseError):
                raise BackupServiceError("备份内的数据库未通过完整性校验") from exc
            raise
        return header, files, state_path

    def _stage_state(self, chunks: Iterator[bytes], expected: int | None) -> Path:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".import-staging-{os.getpid()}-{_now_stamp()}-", dir=self.backups_dir))
        try:
            os.chmod(staging, 0o700)
            state_path = staging / "state.db"
            fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                written = 0
                for chunk in chunks:
                    written += len(chunk)
                    if expected is not None and written > expected:
                        raise BackupServiceError("备份数据库长度不一致")
                    handle.write(chunk)
                if not written or (expected is not None and written != expected):
                    raise BackupServiceError("备份数据库长度不一致")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(state_path, 0o600)
        except BaseException:
            shutil.rmtree(staging)
            raise
        return state_path

    def _validate_staged_state(self, state_path: Path) -> dict[str, int]:
        db = sqlite3.connect(f"file:{state_path}?mode=ro", uri=True)
        try:
            check = db.execute("PRAGMA quick_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise BackupServiceError("备份内的数据库未通过完整性校验")
            tables = {
                str(row[0])
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            missing = [name for name in _REQUIRED_TABLES if name not in tables]
            if missing:
                raise BackupServiceError("备份内缺少核心数据表: " + ", ".join(missing))
            counts: dict[str, int] = {}
            for table in _SUMMARY_TABLES:
                if table in tables:
                    counts[table] = int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            return counts
        finally:
            db.close()

    def _backup_current_state(self, prior_secrets: dict[str, bytes] | None = None) -> Path | None:
        if not self.state_db.exists():
            return None
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        backup_dir = Path(tempfile.mkdtemp(prefix=f"import-{_now_stamp()}-", dir=self.backups_dir))
        os.chmod(backup_dir, 0o700)
        target_path = backup_dir / "state.db"
        source = sqlite3.connect(f"file:{self.state_db}?mode=ro", uri=True)
        target = sqlite3.connect(target_path)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        os.chmod(target_path, 0o600)
        if prior_secrets:
            secrets_backup = backup_dir / "secrets"
            secrets_backup.mkdir(mode=0o700, exist_ok=True)
            for name, payload in prior_secrets.items():
                dest = secrets_backup / name
                fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(dest, 0o600)
        return target_path

    def _finalize_state_swap(self) -> None:
        os.chmod(self.state_db, 0o600)

    @property
    def _journal(self) -> Path:
        return self.backups_dir / ".restore-pending"

    @staticmethod
    def _key(token: str) -> str:
        return "_restore_" + token

    @staticmethod
    def _sync_dir(directory: Path) -> None:
        if os.name == "posix":
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _record_restore(
        self, token: str, backup: Path, staged: list[tuple[Path, Path]], staging: Path, prior: dict[str, bytes],
    ) -> None:
        if prior:
            self._sync_dir(backup / "secrets")
        self._sync_dir(backup)
        entries = [(a.name, b.name, b.name in prior, hashlib.sha256(a.read_bytes()).hexdigest()) for a, b in staged]
        with tempfile.NamedTemporaryFile(dir=self.backups_dir, delete=False) as f:
            f.write(json.dumps([token, backup.name, entries, staging.name]).encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self._journal)
        self._sync_dir(self.backups_dir)

    def recover_pending(self) -> None:
        if self._journal.exists():
            with self._state_lock():
                pass

    def _recover_locked(self) -> bool:
        """The marker commits in the same transaction as all restored pages."""
        if not self._journal.exists():
            return False
        token, directory, pairs, staging = json.loads(self._journal.read_bytes())
        if not directory.startswith("import-") or Path(directory).name != directory:
            raise BackupServiceError("无效的恢复日志")
        backup = self.backups_dir / directory
        if not (backup / "state.db").is_file():
            raise BackupServiceError("找不到恢复安全副本")
        with contextlib.closing(sqlite3.connect(self.state_db.absolute().as_uri() + "?mode=rw", uri=True)) as db:
            has_meta = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_entries'").fetchone()
            committed = bool(has_meta) and db.execute("SELECT value FROM meta_entries WHERE key=?", (self._key(token),)).fetchone() == (token,)
            if committed and db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise BackupServiceError("恢复后完整性校验失败")
            for tmp, name, existed, digest in pairs:
                if Path(name).name != name or name.startswith(".") or Path(tmp).name != tmp or not tmp.startswith(f".{name}.tmp-"):
                    raise BackupServiceError("无效的恢复文件名")
                target = self.secrets_dir / name
                if committed:
                    if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                        raise BackupServiceError("恢复后配套文件校验失败")
                elif existed:
                    payload = (backup / "secrets" / name).read_bytes()
                    if not target.exists() or target.read_bytes() != payload:
                        self._write_secret_files({"secrets": {name: base64.b64encode(payload).decode()}})
                elif target.exists():
                    if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                        raise BackupServiceError("配套文件已更改，停止回滚")
                    target.unlink()
                (self.secrets_dir / tmp).unlink(missing_ok=True)
            if pairs:
                self._sync_dir(self.secrets_dir)
            if not staging.startswith(".import-staging-") or Path(staging).name != staging:
                raise BackupServiceError("无效的恢复暂存目录")
            stage = self.backups_dir / staging
            if stage.exists():
                shutil.rmtree(stage)
            self._journal.unlink()
            self._sync_dir(self.backups_dir)
            if committed:
                db.execute("DELETE FROM meta_entries WHERE key=?", (self._key(token),))
                db.commit()
            return committed

    @staticmethod
    def _validate_secret_name(name: str) -> None:
        if (not isinstance(name, str) or not name or name.startswith(".")
                or any(char in name for char in ("/", "\\", "\x00"))):
            raise BackupServiceError("备份配套文件名无效")

    @classmethod
    def _decode_secret_files(cls, inner: dict[str, Any]) -> dict[str, bytes]:
        secrets_map = inner.get("secrets")
        if not isinstance(secrets_map, dict):
            raise BackupServiceError("备份配套文件清单无效")
        decoded: dict[str, bytes] = {}
        for name, encoded in secrets_map.items():
            cls._validate_secret_name(name)
            if not isinstance(encoded, str):
                raise BackupServiceError("备份配套文件已损坏")
            try:
                decoded[name] = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise BackupServiceError("备份配套文件已损坏") from exc
        return decoded

    def _stage_secret_files(self, payloads: dict[str, bytes]) -> list[tuple[Path, Path]]:
        if not payloads:
            return []
        self.secrets_dir.mkdir(parents=True, exist_ok=True)
        staged: list[tuple[Path, Path]] = []
        try:
            for name, payload in payloads.items():
                target = self.secrets_dir / name
                if target.is_symlink() or (target.exists() and not target.is_file()):
                    raise BackupServiceError("恢复目标不是普通文件")
                tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}-{_secrets.token_hex(8)}")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                staged.append((tmp, target))
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(tmp, 0o600)
        except BaseException:
            with contextlib.ExitStack() as cleanup:
                for tmp_path, _target in staged:
                    cleanup.callback(tmp_path.unlink, missing_ok=True)
            raise
        return staged

    def _commit_secret_files(self, staged: list[tuple[Path, Path]]) -> None:
        for tmp_path, target in staged:
            os.replace(tmp_path, target)

    def _write_secret_files(self, inner: dict[str, Any]) -> None:
        staged = self._stage_secret_files(self._decode_secret_files(inner))
        try:
            self._commit_secret_files(staged)
        except BaseException:
            with contextlib.ExitStack() as cleanup:
                for tmp_path, _target in staged:
                    cleanup.callback(tmp_path.unlink, missing_ok=True)
            raise
