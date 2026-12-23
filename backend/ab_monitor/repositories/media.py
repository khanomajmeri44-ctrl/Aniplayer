from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import time
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, cast

from sqlalchemy import Table, case, delete, func, select, text, update
from sqlalchemy.orm import Session

from ..catalog.scan_layout import AUTO_LAYOUT_RESELECT
from ..catalog.scan_queue import (
    MISSING_CONFIRMATION_DELAY_SECONDS,
    MISSING_CONFIRMATION_PREFIX,
    ROOT_ACTIVATION_PREFIX,
    SCAN_INTENTS,
)
from ..rules.media_catalog import SCAN_PROVIDER_HINTS, normalize_title
from ..rules.review_titles import scrape_review_display_title, scrape_review_media_path
from ..rules.smb_locations import SmbLocation, SmbShareConflict
from .catalog_revision import read_catalog_revision, read_root_visibility_revision
from .models import MediaFile, MediaItem, MediaRoot, ScrapeCandidate
from .state import StateRepository


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _preserve_scan_hints(current: object, incoming: dict[str, Any]) -> None:
    # Only a scan may advance this snapshot. Scrape and editor payloads can
    # have been prepared against an older view of the item.
    for key in (SCAN_PROVIDER_HINTS, "scan_movie_title"):
        incoming.pop(key, None)
        if isinstance(current, dict) and key in current:
            incoming[key] = current[key]


def _merge_user_metadata(current_json: str | None, incoming: Any) -> dict[str, Any]:
    """Keep explicit user overrides when a provider replaces scrape metadata."""
    merged = dict(incoming) if isinstance(incoming, dict) else {}
    current = _load(current_json, {})
    _preserve_scan_hints(current, merged)
    if isinstance(current, dict):
        for key in ("manual", "provider_hints", "binding_confirmed", "scan_episode_count", "scan_file_count"):
            if key in current and key not in merged:
                merged[key] = current[key]
    return merged


def _apply_user_field_overrides(row: MediaItem, metadata: dict[str, Any]) -> None:
    """Replay manual title/year and the user's Bangumi pin after a rescrape."""
    raw_manual = metadata.get("manual")
    manual: dict[str, Any] = raw_manual if isinstance(raw_manual, dict) else {}
    if manual.get("title"):
        row.title = str(manual["title"])
        row.normalized_title = normalize_title(row.title)
    if manual.get("original_title"):
        row.original_title = str(manual["original_title"])
    if manual.get("year"):
        with contextlib.suppress(TypeError, ValueError):
            row.year = int(manual["year"])
    raw_hints = metadata.get("provider_hints")
    hints: dict[str, Any] = raw_hints if isinstance(raw_hints, dict) else {}
    try:
        pinned_subject = int(hints.get("bangumi_subject_id") or 0)
    except (TypeError, ValueError):
        pinned_subject = 0
    if pinned_subject > 0:
        row.bangumi_subject_id = pinned_subject


class MediaScanScopeChanged(OSError):
    """The root configuration no longer matches the running scan."""


_SCAN_STORAGE_FIELDS = ("host_path", "mount_type", "smb_server", "smb_share", "smb_vers")
_SCAN_SCOPE_FIELDS = (*_SCAN_STORAGE_FIELDS, "enabled", "layout_mode", "recursive_depth", "ignore_patterns")


@dataclass(frozen=True, slots=True)
class MediaScanWriter:
    root_id: int
    token: str
    verify_storage: Callable[[], None]


SCAN_WRITER: ContextVar[MediaScanWriter | None] = ContextVar("media_scan_writer", default=None)


RESCRAPE_SCOPE: ContextVar[tuple[int, float, int, float] | None] = ContextVar("rescrape_scope", default=None)


class MediaRepository:
    """Transactional persistence for configured roots and discovered media."""

    def __init__(self, state: StateRepository):
        self.state = state

    def root_visibility_revision(self) -> str:
        with self.state.session() as db:
            revision = read_root_visibility_revision(db)
        # An older database still needs immediate checks. Its full content
        # revision includes root configuration and the associated index rows.
        return revision if revision is not None else self.projection_content_revision()

    def projection_content_revision(self) -> str:
        """Hash stored projection dependencies without decoding catalog JSON.

        Check raw content rather than maximum timestamps: replacing/deleting
        an older row or writing twice at one timestamp must invalidate too.
        Only franchise decisions affect this projection, not playback caches.
        """
        with self.state.session() as db:
            revision = read_catalog_revision(db)
        if revision is not None:
            return revision
        # Legacy/read-only snapshots without complete tracking keep the full
        # hash. Never serve stale data because a change channel is absent.
        digest = hashlib.sha256()
        with self.state.session() as db:
            for model in (MediaRoot, MediaItem, MediaFile):
                table = cast(Table, model.__table__)
                ordered = select(*table.c).order_by(*table.primary_key.columns).subquery()
                # SQLite serializes raw rows in C: no ORM objects, JSON decode
                # or thousands of Python row encoders on the foreground path.
                statement = select(func.json_group_array(func.json_array(*ordered.c))).select_from(ordered)
                digest.update(table.name.encode())
                encoded = db.scalar(statement)
                if not isinstance(encoded, str):
                    raise RuntimeError("media projection content query did not serialize")
                digest.update(encoded.encode("utf-8"))
        digest.update(self.state.cache_content_revision("series_franchise").encode())
        return digest.hexdigest()

    @staticmethod
    def root_payload(row: MediaRoot, *, include_paths: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": row.id,
            "name": row.name,
            "is_primary": row.is_primary,
            "enabled": row.enabled,
            "layout_mode": row.layout_mode,
            "scan_interval_seconds": row.scan_interval_seconds,
            "recursive_depth": row.recursive_depth,
            "source_priority": _load(row.source_priority_json, ["bangumi", "tmdb"]),
            "metadata_language": row.metadata_language,
            "ignore_patterns": _load(row.ignore_patterns_json, []),
            "llm_assist": row.llm_assist,
            "scrape_sidecar": bool(getattr(row, "scrape_sidecar", False)),
            "auto_scan_on_change": bool(getattr(row, "auto_scan_on_change", True)),
            "status": row.status,
            "last_error": row.last_error,
            "last_scan_at": row.last_scan_at,
            "next_scan_at": row.next_scan_at,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "mount_type": getattr(row, "mount_type", "local") or "local",
            "smb_server": getattr(row, "smb_server", "") or "",
            "smb_share": getattr(row, "smb_share", "") or "",
            "smb_vers": getattr(row, "smb_vers", "") or "",
        }
        if include_paths:
            value["host_path"] = row.host_path
            value["downloader_path"] = row.downloader_path
        return value

    @staticmethod
    def item_payload(row: MediaItem, *, include_path: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": row.id,
            "root_id": row.root_id,
            "library_key": row.library_key,
            "folder_name": row.folder_name,
            "scrape_state": row.scrape_state,
            "title": row.title,
            "original_title": row.original_title,
            "normalized_title": row.normalized_title,
            "year": row.year,
            "season": row.season,
            "installment_kind": row.installment_kind,
            "bangumi_subject_id": row.bangumi_subject_id,
            "tmdb_id": row.tmdb_id,
            "tmdb_media_type": row.tmdb_media_type,
            "imdb_id": row.imdb_id,
            "metadata": _load(row.metadata_json, {}),
            "match_confidence": row.match_confidence,
            "available": row.available,
            "missing_scans": row.missing_scans,
            "first_seen_at": row.first_seen_at,
            "last_seen_at": row.last_seen_at,
            "last_scraped_at": row.last_scraped_at,
            "updated_at": row.updated_at,
        }
        if include_path:
            value["relative_path"] = row.relative_path
        return value

    @staticmethod
    def file_payload(row: MediaFile, *, include_path: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "id": row.id,
            "item_id": row.item_id,
            "filename": row.filename,
            "size": row.size,
            "mtime_ns": row.mtime_ns,
            "fingerprint": row.fingerprint,
            "episode": row.episode,
            "season": row.season,
            "episode_kind": row.episode_kind,
            "media_info": _load(row.media_info_json, {}),
            "available": row.available,
            "missing_scans": row.missing_scans,
            "last_seen_at": row.last_seen_at,
        }
        if include_path:
            value["relative_path"] = row.relative_path
        return value

    def migrate_legacy_root(self, host_path: str, downloader_path: str) -> dict[str, Any]:
        now = time.time()
        with self.state.session() as db, db.begin():
            current = db.scalar(select(MediaRoot).where(MediaRoot.is_primary.is_(True)))
            if current:
                return self.root_payload(current)
            any_root = db.scalar(select(MediaRoot).order_by(MediaRoot.id).limit(1))
            if any_root:
                any_root.is_primary = True
                any_root.updated_at = now
                return self.root_payload(any_root)
            row = MediaRoot(
                name="主媒体目录",
                host_path=host_path,
                downloader_path=downloader_path,
                is_primary=True,
                enabled=True,
                layout_mode="auto",
                scan_interval_seconds=21600,
                recursive_depth=5,
                source_priority_json='["bangumi","tmdb"]',
                metadata_language="zh-CN",
                ignore_patterns_json="[]",
                llm_assist=True,
                status="pending",
                last_error="",
                next_scan_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            db.flush()
            return self.root_payload(row)

    def list_roots(
        self, *, include_paths: bool = True, enabled_only: bool = False, include_scan_baseline: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(MediaRoot)
        if enabled_only:
            statement = statement.where(MediaRoot.enabled.is_(True))
        statement = statement.order_by(MediaRoot.is_primary.desc(), MediaRoot.id)
        with self.state.session() as db:
            return [
                self.root_payload(row, include_paths=include_paths)
                | ({
                    "scan_listing_fingerprint": row.scan_listing_fingerprint,
                    "scan_submounts": _load(row.scan_submounts_json, {}).get("mounts", {}),
                } if include_scan_baseline else {})
                for row in db.scalars(statement)
            ]

    def get_root(self, root_id: int, *, include_paths: bool = True) -> dict[str, Any] | None:
        with self.state.session() as db:
            row = db.get(MediaRoot, root_id)
            return self.root_payload(row, include_paths=include_paths) if row else None

    @staticmethod
    def _require_unclaimed_smb_location(
        db: Session, location: SmbLocation | None, *, exclude_id: int | None = None,
    ) -> None:
        if location is None:
            return
        query = select(MediaRoot.id, MediaRoot.name, MediaRoot.smb_server, MediaRoot.smb_share).where(
            MediaRoot.mount_type == "smb",
        )
        for root_id, name, server, share in db.execute(query):
            if exclude_id == root_id:
                continue
            existing = SmbLocation.from_fields(server, share)
            if existing is not None and location.overlaps(existing):
                raise SmbShareConflict(f"SMB 共享与媒体目录「{name}」重叠，请在已有目录中管理。")

    def create_root(self, values: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        enabled = bool(values.get("enabled", True))
        interval = values.get("scan_interval_seconds")
        scan_interval = int(interval) if interval is not None else 21600
        with self.state.session() as db, db.begin():
            if values.get("mount_type") == "smb":
                db.execute(text("BEGIN IMMEDIATE"))
                self._require_unclaimed_smb_location(db, SmbLocation.from_fields(
                    str(values.get("smb_server") or ""), str(values.get("smb_share") or ""),
                ))
            has_primary = db.scalar(select(MediaRoot.id).where(MediaRoot.is_primary.is_(True))) is not None
            make_primary = bool(values.get("is_primary")) or not has_primary
            if make_primary:
                if not enabled:
                    raise ValueError("主目录必须启用扫描")
                db.execute(update(MediaRoot).values(is_primary=False, updated_at=now))
            row = MediaRoot(
                name=str(values["name"]),
                mount_type=str(values.get("mount_type") or "local"),
                host_path=str(values["host_path"]),
                downloader_path=str(values.get("downloader_path") or ""),
                smb_server=str(values.get("smb_server") or ""),
                smb_share=str(values.get("smb_share") or ""),
                smb_vers=str(values.get("smb_vers") or ""),
                is_primary=make_primary,
                enabled=enabled,
                layout_mode=str(values.get("layout_mode") or "auto"),
                scan_interval_seconds=scan_interval,
                recursive_depth=int(values.get("recursive_depth") or 5),
                source_priority_json=_dump(values.get("source_priority") or ["bangumi", "tmdb"]),
                metadata_language=str(values.get("metadata_language") or "zh-CN"),
                ignore_patterns_json=_dump(values.get("ignore_patterns") or []),
                llm_assist=bool(values.get("llm_assist", True)),
                scrape_sidecar=bool(values.get("scrape_sidecar", False)),
                auto_scan_on_change=bool(values.get("auto_scan_on_change", True)),
                status="pending",
                last_error="",
                next_scan_at=now if scan_interval else None,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            db.flush()
            return self.root_payload(row)

    def patch_root(self, root_id: int, values: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self.state.session() as db, db.begin():
            # A completing scan can change the baseline used to reschedule this root.
            db.execute(text("BEGIN IMMEDIATE"))
            row = db.get(MediaRoot, root_id)
            if not row:
                raise KeyError(root_id)
            before = self.root_payload(row)
            if values.get("mount_type", row.mount_type) == "smb":
                previous = SmbLocation.from_fields(row.smb_server, row.smb_share) if row.mount_type == "smb" else None
                location = SmbLocation.from_fields(
                    values.get("smb_server", row.smb_server), values.get("smb_share", row.smb_share),
                )
                if location != previous:
                    self._require_unclaimed_smb_location(db, location, exclude_id=root_id)
            if values.get("is_primary") is True and not row.is_primary:
                db.execute(update(MediaRoot).where(MediaRoot.id != root_id).values(is_primary=False, updated_at=now))
                row.is_primary = True
            for key in (
                "name", "host_path", "downloader_path", "enabled", "layout_mode",
                "scan_interval_seconds", "recursive_depth", "metadata_language", "llm_assist",
                "scrape_sidecar", "auto_scan_on_change",
                "mount_type", "smb_server", "smb_share", "smb_vers",
            ):
                if key in values:
                    setattr(row, key, values[key])
            if "source_priority" in values:
                row.source_priority_json = _dump(values["source_priority"])
            if "ignore_patterns" in values:
                row.ignore_patterns_json = _dump(values["ignore_patterns"])
            after = self.root_payload(row)
            if any(before[key] != after[key] for key in _SCAN_STORAGE_FIELDS):
                row.scan_mount_key = ""
                row.scan_submounts_json = "{}"
            elif before["layout_mode"] != after["layout_mode"]:
                history = _load(row.scan_submounts_json, {})
                row.scan_submounts_json = _dump({**history, "layout": AUTO_LAYOUT_RESELECT})
            if any(before[key] != after[key] for key in _SCAN_SCOPE_FIELDS):
                row.scan_write_token = ""
                row.scan_listing_fingerprint = ""
                row.status = "pending"
                row.last_error = ""
                row.next_scan_at = now if row.scan_interval_seconds else None
                self._record_missing_confirmation(db, root_id, now, needed=False)
            elif "scan_interval_seconds" in values:
                if not row.scan_interval_seconds:
                    row.next_scan_at = None
                elif row.status == "pending" or row.last_scan_at is None:
                    row.next_scan_at = now
                else:
                    row.next_scan_at = row.last_scan_at + row.scan_interval_seconds
            if row.is_primary and (not row.enabled or not row.downloader_path):
                raise ValueError("主目录必须启用并配置 qB 容器路径")
            if before["enabled"] != row.enabled:
                key = f"{ROOT_ACTIVATION_PREFIX}{root_id}"
                if row.enabled:
                    self.state.upsert_cache_entry(db, SCAN_INTENTS, key, {
                        "revision": secrets.token_hex(12),
                        "roots": {str(root_id): ""},
                    }, now=now)
                else:
                    self.state.delete_cache_entry_in_session(db, SCAN_INTENTS, key)
            if any(before[key] != after[key] for key in _SCAN_STORAGE_FIELDS):
                item_ids = select(MediaItem.id).where(MediaItem.root_id == root_id)
                # Relative paths and probe results belong to the old binding.
                # Keep IDs and metadata so a new scan can rediscover the rows.
                db.execute(update(MediaFile).where(MediaFile.item_id.in_(item_ids)).values(
                    available=False, media_info_json="{}", updated_at=now,
                ))
                db.execute(update(MediaItem).where(MediaItem.root_id == root_id).values(
                    available=False, updated_at=now,
                ))
            row.updated_at = now
            return self.root_payload(row)

    @staticmethod
    def _root_deletion_plan(db: Session, root_id: int, replacement_primary_id: int | None) -> tuple[MediaRoot, MediaRoot | None]:
        row = db.get(MediaRoot, root_id)
        if row is None:
            raise KeyError(root_id)
        replacement = None
        if row.is_primary:
            replacement = db.get(MediaRoot, replacement_primary_id) if replacement_primary_id else None
            if not replacement or replacement.id == row.id or not replacement.enabled or not replacement.downloader_path:
                raise ValueError("删除主目录前必须指定一个已启用且配置 qB 路径的新主目录")
        return row, replacement

    def root_for_deletion(self, root_id: int, replacement_primary_id: int | None = None) -> dict[str, Any]:
        with self.state.session() as db:
            row, _ = self._root_deletion_plan(db, root_id, replacement_primary_id)
            return self.root_payload(row)

    def delete_root(self, root_id: int, replacement_primary_id: int | None = None) -> dict[str, Any]:
        now = time.time()
        with self.state.session() as db, db.begin():
            row, replacement = self._root_deletion_plan(db, root_id, replacement_primary_id)
            payload = self.root_payload(row)
            if replacement is not None:
                # Clear the old primary before setting the replacement so the
                # partial unique index is never violated during the flush.
                row.is_primary = False
                db.flush()
                replacement.is_primary = True
                replacement.updated_at = now
            self.state.delete_cache_entry_in_session(db, SCAN_INTENTS, f"{ROOT_ACTIVATION_PREFIX}{root_id}")
            db.delete(row)
            return payload

    def root_scan_mount_key(self, root_id: int) -> str:
        with self.state.session() as db:
            return db.scalar(select(MediaRoot.scan_mount_key).where(MediaRoot.id == root_id)) or ""

    def root_scan_submounts(self, root_id: int) -> tuple[dict[str, str], str]:
        with self.state.session() as db:
            value = _load(db.scalar(select(MediaRoot.scan_submounts_json).where(MediaRoot.id == root_id)), {})
            return value.get("mounts", {}), value.get("layout", "")

    def scan_file_owners(self, root_id: int) -> dict[PurePosixPath, PurePosixPath]:
        query = (
            select(MediaItem.relative_path, MediaFile.relative_path)
            .join(MediaFile, MediaFile.item_id == MediaItem.id)
            .where(MediaItem.root_id == root_id, MediaItem.available.is_(True), MediaFile.available.is_(True))
            .order_by(MediaFile.last_seen_at.desc(), MediaFile.id.desc())
        )
        owners: dict[PurePosixPath, PurePosixPath] = {}
        with self.state.session() as db:
            for item_path, file_path in db.execute(query):
                owners.setdefault(PurePosixPath(item_path, file_path), PurePosixPath(item_path))
        return owners

    def matches_inventory(self, root_id: int, inventory: dict[str, os.stat_result]) -> bool:
        from ..catalog.root_scan import scan_file_fingerprint

        query = select(MediaItem.relative_path, MediaFile.relative_path, MediaFile.fingerprint,
                       MediaFile.missing_scans, MediaItem.available).join(
            MediaFile, MediaFile.item_id == MediaItem.id
        ).where(MediaItem.root_id == root_id, MediaFile.available.is_(True))
        remaining = dict(inventory)
        with self.state.session() as db:
            for folder, name, version, missing, available in db.execute(query):
                observed = remaining.pop(str(PurePosixPath(folder, name)), None)
                if not available or missing or observed is None or scan_file_fingerprint(name, observed) != version:
                    return False
        return not remaining

    def scan_index(self, root_id: int, dirs: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        query = select(MediaItem.relative_path, MediaFile).join(
            MediaFile, MediaFile.item_id == MediaItem.id
        ).where(MediaItem.root_id == root_id)
        if dirs:
            query = query.where(MediaItem.relative_path.in_(dirs))
        with self.state.session() as db:
            index = {(folder, row.relative_path): self.file_payload(row) for folder, row in db.execute(query)}
        missing = [row for row in index.values() if not row["media_info"]]
        retries = self.state.cache_entries("scan_probe_failure", [str(row["id"]) for row in missing])
        for row in missing:
            receipt = retries.get(str(row["id"])) or {}
            if receipt.get("value") == row["fingerprint"]:
                row["retry_at"] = float(receipt.get("expires_at") or 0)
        return index

    def begin_root_scan(self, root_id: int, scope: dict[str, Any]) -> str:
        token = secrets.token_hex(16)
        with self.state.session() as db, db.begin():
            self._scan_root_update(
                db, root_id, scope, scan_write_token=token, status="scanning", last_error="", updated_at=time.time(),
            )
        return token

    @staticmethod
    def _assert_scan_writer(
        db: Session, writer: MediaScanWriter, *, root_id: int | None = None,
        item_id: int | None = None, file_id: int | None = None,
    ) -> None:
        statement = select(MediaRoot.id).where(MediaRoot.id == writer.root_id, MediaRoot.scan_write_token == writer.token)
        if file_id is not None:
            file_root = select(MediaItem.root_id).join(MediaFile, MediaFile.item_id == MediaItem.id)
            statement = statement.where(MediaRoot.id == file_root.where(MediaFile.id == file_id).scalar_subquery())
        if item_id is not None:
            statement = statement.where(MediaRoot.id == select(MediaItem.root_id).where(MediaItem.id == item_id).scalar_subquery())
        if (root_id is not None and root_id != writer.root_id) or db.scalar(statement) is None:
            raise MediaScanScopeChanged("扫描期间媒体目录配置已变更或扫描已被替换")

    @classmethod
    def _guard_scan_write(
        cls, db: Session, *, root_id: int | None = None, item_id: int | None = None, file_id: int | None = None,
    ) -> None:
        scope = RESCRAPE_SCOPE.get()
        if scope is not None and item_id is not None:
            db.execute(text("BEGIN IMMEDIATE"))
            item, root = db.get(MediaItem, item_id), db.get(MediaRoot, scope[2])
            if (not item or not root or not root.enabled or not item.available
                    or scope != (item.id, item.updated_at, item.root_id, root.updated_at)):
                raise MediaScanScopeChanged("刮削期间目录或条目已变更")
            return
        writer = SCAN_WRITER.get()
        if writer is None:
            return
        writer.verify_storage()
        # Validate under the same SQLite writer transaction as the publication.
        db.execute(text("BEGIN IMMEDIATE"))
        cls._assert_scan_writer(db, writer, root_id=root_id, item_id=item_id, file_id=file_id)

    def require_scan_writer(self, item_id: int) -> None:
        writer = SCAN_WRITER.get()
        if writer is not None:
            writer.verify_storage()
            with self.state.session() as db:
                self._assert_scan_writer(db, writer, item_id=item_id)

    def update_root_scan_state(
        self,
        root_id: int,
        *,
        status: str,
        error: str = "",
        completed: bool = False,
        scope: dict[str, Any] | None = None,
        scan_started_at: float | None = None,
    ) -> None:
        now = time.time()
        with self.state.session() as db, db.begin():
            if scope is not None:
                self._scan_root_update(
                    db, root_id, scope, scan_started_at=scan_started_at,
                    status=status, last_error=error[:2000], updated_at=now,
                )
                return
            row = db.get(MediaRoot, root_id)
            if not row:
                return
            row.status = status
            row.last_error = error[:2000]
            row.updated_at = now
            if completed:
                row.last_scan_at = now
                row.next_scan_at = now + max(0, row.scan_interval_seconds) if row.scan_interval_seconds else None

    def due_root_ids(self, now: float | None = None) -> list[int]:
        cutoff = time.time() if now is None else now
        with self.state.session() as db:
            rows = db.scalars(
                select(MediaRoot.id).where(
                    MediaRoot.enabled.is_(True),
                    MediaRoot.scan_interval_seconds > 0,
                    (MediaRoot.next_scan_at.is_(None) | (MediaRoot.next_scan_at <= cutoff)),
                )
            ).all()
            return [int(value) for value in rows]

    def upsert_item(self, root_id: int, relative_path: str, values: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self.state.session() as db, db.begin():
            self._guard_scan_write(db, root_id=root_id)
            row = db.scalar(select(MediaItem).where(MediaItem.root_id == root_id, MediaItem.relative_path == relative_path))
            if not row:
                row = MediaItem(
                    root_id=root_id,
                    library_key="pending",
                    relative_path=relative_path,
                    folder_name=str(values.get("folder_name") or relative_path or "媒体目录"),
                    scrape_state=str(values.get("scrape_state") or "pending"),
                    title=str(values.get("title") or values.get("folder_name") or relative_path or "媒体目录"),
                    original_title=str(values.get("original_title") or ""),
                    normalized_title=str(values.get("normalized_title") or ""),
                    year=values.get("year"),
                    season=int(values.get("season") or 1),
                    installment_kind=str(values.get("installment_kind") or "tv"),
                    metadata_json=_dump(values.get("metadata") or {}),
                    match_confidence=float(values.get("match_confidence") or 0),
                    available=True,
                    missing_scans=0,
                    first_seen_at=now,
                    last_seen_at=now,
                    last_scraped_at=None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
                db.flush()
                row.library_key = f"media-{row.id}"
            else:
                identity_keys: tuple[str, ...] = ("folder_name",)
                if row.scrape_state != "matched":
                    identity_keys = (
                        "folder_name", "title", "original_title", "normalized_title",
                        "year", "season", "installment_kind",
                    )
                for key in identity_keys:
                    if key in values:
                        setattr(row, key, values[key])
                if "metadata" in values:
                    current_metadata = _load(row.metadata_json, {})
                    current_metadata.update(values.get("metadata") or {})
                    row.metadata_json = _dump(current_metadata)
                else:
                    current_metadata = _load(row.metadata_json, {})
                # Keep explicit user manual overrides when a rescan refreshes an
                # unmatched/review/ignored item's folder identity.
                if isinstance(current_metadata, dict):
                    _apply_user_field_overrides(row, current_metadata)
                row.available = True
                row.missing_scans = 0
                row.last_seen_at = now
                row.updated_at = now
            return self.item_payload(row)

    def apply_item_metadata(
        self, item_id: int, values: dict[str, Any], *, state: str, confidence: float,
        expected_review_revision: float | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self.state.session() as db, db.begin():
            self._guard_scan_write(db, item_id=item_id)
            if expected_review_revision is not None:
                pending_candidates = select(ScrapeCandidate.id).where(
                    ScrapeCandidate.item_id == item_id, ScrapeCandidate.state == "pending",
                )
                # The conditional write both checks the snapshot and reserves
                # the SQLite writer before applying any metadata or deleting candidates.
                matched = db.connection().execute(
                    update(MediaItem).where(
                        MediaItem.id == item_id,
                        MediaItem.available.is_(True),
                        MediaItem.scrape_state.in_(("unmatched", "review")),
                        MediaItem.updated_at == expected_review_revision,
                        ~pending_candidates.exists(),
                    ).values(updated_at=now)
                ).rowcount
                if matched != 1:
                    raise ValueError("待确认条目已变化，请刷新清单后重试")
            row = db.get(MediaItem, item_id)
            if not row:
                raise KeyError(item_id)
            for key in (
                "title", "original_title", "normalized_title", "year", "season", "installment_kind",
                "bangumi_subject_id", "tmdb_id", "tmdb_media_type", "imdb_id",
            ):
                if key in values:
                    setattr(row, key, values[key])
            metadata = _merge_user_metadata(row.metadata_json, values.get("metadata"))
            row.metadata_json = _dump(metadata)
            _apply_user_field_overrides(row, metadata)
            row.scrape_state = state
            row.match_confidence = confidence
            row.last_scraped_at = now
            row.updated_at = now
            if state in {"matched", "ignored"}:
                db.execute(
                    delete(ScrapeCandidate).where(
                        ScrapeCandidate.item_id == item_id,
                        ScrapeCandidate.state == "pending",
                    )
                )
            return self.item_payload(row)

    def update_item_manual(self, item_id: int, metadata: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
        """手动刮削覆盖: metadata_json 整体写回(manual/provider_hints), 行字段只覆盖给定键。"""
        now = time.time()
        with self.state.session() as db, db.begin():
            row = db.get(MediaItem, item_id)
            if not row:
                raise KeyError(item_id)
            merged = dict(metadata)
            _preserve_scan_hints(_load(row.metadata_json, {}), merged)
            row.metadata_json = _dump(merged)
            for key in ("title", "original_title", "normalized_title", "year", "bangumi_subject_id"):
                if key in fields:
                    setattr(row, key, fields[key])
            row.updated_at = now
            return self.item_payload(row)

    def list_items(self, *, available_only: bool = True, include_path: bool = True) -> list[dict[str, Any]]:
        statement = select(MediaItem)
        if available_only:
            statement = statement.where(MediaItem.available.is_(True))
        statement = statement.order_by(MediaItem.title, MediaItem.id)
        with self.state.session() as db:
            return [self.item_payload(row, include_path=include_path) for row in db.scalars(statement).all()]

    def tv_siblings(self, root_id: int, parent: str) -> list[dict[str, Any]]:
        """Look up neighboring season identities without decoding the whole library's metadata."""
        statement = select(
            MediaItem.id, MediaItem.folder_name, MediaItem.relative_path, MediaItem.season, MediaItem.bangumi_subject_id,
        ).where(
            MediaItem.available.is_(True), MediaItem.root_id == root_id, MediaItem.installment_kind == "tv",
            MediaItem.relative_path.startswith(parent + "/", autoescape=True),
        )
        with self.state.session() as db:
            return [dict(row) for row in db.execute(statement).mappings()
                    if str(PurePosixPath(row["relative_path"]).parent) == parent]

    def get_item(self, item_id: int, *, include_path: bool = True) -> dict[str, Any] | None:
        with self.state.session() as db:
            row = db.get(MediaItem, item_id)
            return self.item_payload(row, include_path=include_path) if row else None

    def get_item_by_library_key(self, library_key: str, *, include_path: bool = True) -> dict[str, Any] | None:
        with self.state.session() as db:
            row = db.scalar(select(MediaItem).where(MediaItem.library_key == library_key))
            return self.item_payload(row, include_path=include_path) if row else None

    def upsert_file(self, item_id: int, relative_path: str, values: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        now = time.time()
        with self.state.session() as db, db.begin():
            self._guard_scan_write(db, item_id=item_id)
            row = db.scalar(select(MediaFile).where(MediaFile.item_id == item_id, MediaFile.relative_path == relative_path))
            changed = not row or row.fingerprint != str(values["fingerprint"])
            if not row:
                row = MediaFile(
                    item_id=item_id,
                    relative_path=relative_path,
                    filename=str(values.get("filename") or relative_path),
                    size=int(values.get("size") or 0),
                    mtime_ns=int(values.get("mtime_ns") or 0),
                    fingerprint=str(values["fingerprint"]),
                    episode=values.get("episode"),
                    season=int(values.get("season") or 1),
                    episode_kind=str(values.get("episode_kind") or "tv"),
                    media_info_json=_dump(values.get("media_info") or {}),
                    available=True,
                    missing_scans=0,
                    first_seen_at=now,
                    last_seen_at=now,
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
            else:
                row.filename = str(values.get("filename") or row.filename)
                row.size = int(values.get("size") or 0)
                row.mtime_ns = int(values.get("mtime_ns") or 0)
                row.fingerprint = str(values["fingerprint"])
                row.episode = values.get("episode")
                row.season = int(values.get("season") or 1)
                row.episode_kind = str(values.get("episode_kind") or "tv")
                if changed or ("media_info" in values and not json.loads(row.media_info_json or "{}")):
                    row.media_info_json = _dump(values.get("media_info") or {})
                row.available = True
                row.missing_scans = 0
                row.last_seen_at = now
                row.updated_at = now
            db.flush()
            return self.file_payload(row), changed

    def save_file_probe(self, file_id: int, fingerprint: str, media_info: dict[str, Any]) -> bool:
        """Publish a probe only while the scanned file version is still current."""
        with self.state.session() as db, db.begin():
            self._guard_scan_write(db, file_id=file_id)
            result = db.execute(update(MediaFile).where(
                MediaFile.id == file_id,
                MediaFile.fingerprint == fingerprint,
                MediaFile.available.is_(True),
            ).values(media_info_json=_dump(media_info), updated_at=time.time()))
            return bool(getattr(result, "rowcount", 0))

    @staticmethod
    def _scan_root_update(
        db: Session, root_id: int, scope: dict[str, Any], *, scan_started_at: float | None = None, **values: Any,
    ) -> None:
        # The guarded write serializes with edits to the root. Comparing the
        # decoded ignore patterns under the same lock supports legacy JSON.
        statement = update(MediaRoot).where(
            MediaRoot.id == root_id,
            *(getattr(MediaRoot, key) == scope[key] for key in _SCAN_SCOPE_FIELDS if key != "ignore_patterns"),
        )
        if scan_started_at is not None:
            statement = statement.where(
                MediaRoot.last_scan_at.is_(None) | (MediaRoot.last_scan_at <= scan_started_at),
            )
        writer = SCAN_WRITER.get()
        if writer is not None:
            statement = statement.where(MediaRoot.id == writer.root_id, MediaRoot.scan_write_token == writer.token)
        result = db.execute(statement.values(**values))
        if not getattr(result, "rowcount", 0):
            latest = db.scalar(select(MediaRoot.last_scan_at).where(MediaRoot.id == root_id))
            if latest is not None and scan_started_at is not None and latest > scan_started_at:
                raise MediaScanScopeChanged("已有新扫描完成，跳过旧扫描的状态更新")
            raise MediaScanScopeChanged("扫描期间媒体目录配置已变更")
        ignore_patterns = db.scalar(select(MediaRoot.ignore_patterns_json).where(MediaRoot.id == root_id))
        if _load(ignore_patterns, []) != scope["ignore_patterns"]:
            raise MediaScanScopeChanged("扫描期间媒体目录配置已变更")

    def mark_missing_after_scan(
        self,
        root_id: int,
        seen_item_ids: Iterable[int],
        seen_file_ids: Iterable[int],
        *,
        scope: dict[str, Any] | None = None,
        scan_started_at: float | None = None,
        mount_key: str = "",
        listing_fingerprint: str | None = None,
        submounts: dict[str, str] | None = None,
        layout: str = "",
        unavailable_mounts: frozenset[PurePosixPath] = frozenset(),
    ) -> None:
        item_ids = list(seen_item_ids)
        file_ids = list(seen_file_ids)
        now = time.time()
        with self.state.session() as db, db.begin():
            if scope is not None:
                self._scan_root_update(
                    db, root_id, scope, scan_started_at=scan_started_at, status="online",
                    **({"scan_mount_key": mount_key} if mount_key else {}),
                    **({"scan_listing_fingerprint": listing_fingerprint} if listing_fingerprint is not None else {}),
                    **({"scan_submounts_json": _dump({"mounts": submounts, "layout": layout})} if submounts is not None else {}),
                    last_error=(f"{len(unavailable_mounts)} 个媒体子挂载不可用，已保留其索引。" if unavailable_mounts else ""),
                    last_scan_at=now,
                    next_scan_at=case(
                        (MediaRoot.scan_interval_seconds > 0, now + MediaRoot.scan_interval_seconds),
                        else_=None,
                    ),
                    updated_at=now,
                )
            item_query = select(MediaItem).where(MediaItem.root_id == root_id)
            if item_ids:
                item_query = item_query.where(MediaItem.id.not_in(item_ids))
            if scan_started_at is not None:
                item_query = item_query.where(MediaItem.last_seen_at <= scan_started_at)
            needs_confirmation = False
            for item_row in db.scalars(item_query).all():
                if unavailable_mounts:
                    path = PurePosixPath(item_row.relative_path)
                    if any(path.is_relative_to(mount) or mount.is_relative_to(path) for mount in unavailable_mounts):
                        continue
                needs_confirmation = needs_confirmation or (item_row.available and item_row.missing_scans == 0)
                item_row.missing_scans += 1
                item_row.available = item_row.available and item_row.missing_scans < 2
                item_row.updated_at = now
            file_query = select(MediaFile, MediaItem.relative_path).join(MediaItem, MediaFile.item_id == MediaItem.id).where(
                MediaItem.root_id == root_id,
            )
            if file_ids:
                file_query = file_query.where(MediaFile.id.not_in(file_ids))
            if scan_started_at is not None:
                file_query = file_query.where(MediaFile.last_seen_at <= scan_started_at)
            for file_row, item_path in db.execute(file_query):
                if unavailable_mounts:
                    path = PurePosixPath(item_path, file_row.relative_path)
                    if any(path.is_relative_to(mount) for mount in unavailable_mounts):
                        continue
                needs_confirmation = needs_confirmation or (file_row.available and file_row.missing_scans == 0)
                file_row.missing_scans += 1
                file_row.available = file_row.available and file_row.missing_scans < 2
                file_row.updated_at = now
            if scope is not None:
                self._record_missing_confirmation(db, root_id, now, needed=needs_confirmation)
                # A successful full-root observation can also come from a manual or periodic job.
                if db.scalar(select(MediaRoot.last_error).where(MediaRoot.id == root_id)) == "":
                    self.state.delete_cache_entry_in_session(db, SCAN_INTENTS, f"{ROOT_ACTIVATION_PREFIX}{root_id}")

    def _record_missing_confirmation(self, db: Session, root_id: int, now: float, *, needed: bool) -> None:
        key = f"{MISSING_CONFIRMATION_PREFIX}{root_id}"
        if needed and db.scalar(select(MediaRoot.auto_scan_on_change).where(MediaRoot.id == root_id)):
            self.state.upsert_cache_entry(db, SCAN_INTENTS, key, {
                "revision": secrets.token_hex(12),
                "roots": {str(root_id): ""},
                "not_before": now + MISSING_CONFIRMATION_DELAY_SECONDS,
            }, now=now)
        else:
            self.state.delete_cache_entry_in_session(db, SCAN_INTENTS, key)

    def files_for_item(self, item_id: int, *, available_only: bool = True, include_path: bool = True) -> list[dict[str, Any]]:
        statement = select(MediaFile).where(MediaFile.item_id == item_id)
        if available_only:
            statement = statement.where(MediaFile.available.is_(True))
        statement = statement.order_by(MediaFile.episode_kind, MediaFile.episode, MediaFile.filename)
        with self.state.session() as db:
            return [self.file_payload(row, include_path=include_path) for row in db.scalars(statement).all()]

    def files_for_items(self, item_ids: Iterable[int]) -> dict[int, list[dict[str, Any]]]:
        """Available files in the same order as files_for_item, without N+1 reads."""
        identifiers = list(dict.fromkeys(int(value) for value in item_ids))
        result: dict[int, list[dict[str, Any]]] = {value: [] for value in identifiers}
        # Stay below SQLite's host-parameter limit for large catalogs.
        with self.state.session() as db:
            for start in range(0, len(identifiers), 400):
                statement = select(MediaFile).where(
                    MediaFile.item_id.in_(identifiers[start:start + 400]), MediaFile.available.is_(True),
                ).order_by(MediaFile.item_id, MediaFile.episode_kind, MediaFile.episode, MediaFile.filename)
                for row in db.scalars(statement).all():
                    result[row.item_id].append(self.file_payload(row))
        return result

    def indexed_video_versions(self) -> list[tuple[str, str, bool, str, str, str]]:
        statement = select(
            MediaRoot.host_path, MediaRoot.downloader_path, MediaRoot.is_primary,
            MediaItem.relative_path, MediaFile.relative_path, MediaFile.fingerprint,
        ).select_from(MediaFile).join(MediaItem, MediaFile.item_id == MediaItem.id).join(
            MediaRoot, MediaItem.root_id == MediaRoot.id,
        ).where(MediaRoot.enabled.is_(True), MediaItem.available.is_(True), MediaFile.available.is_(True))
        with self.state.session() as db:
            return list(db.execute(statement).tuples())

    def replace_candidates(self, item_id: int, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.time()
        with self.state.session() as db, db.begin():
            self._guard_scan_write(db, item_id=item_id)
            db.execute(delete(ScrapeCandidate).where(ScrapeCandidate.item_id == item_id, ScrapeCandidate.state == "pending"))
            # A provider hint and a provider search can yield the same subject,
            # so the batch may repeat a (provider, provider_id) key; prior
            # approved/rejected rows keep their key too. Both used to trip the
            # UNIQUE constraint and crash the whole scan job.
            reserved: set[tuple[str, str]] = {
                (provider, provider_id)
                for provider, provider_id in db.execute(
                    select(ScrapeCandidate.provider, ScrapeCandidate.provider_id).where(
                        ScrapeCandidate.item_id == item_id, ScrapeCandidate.state != "pending"
                    )
                )
            }
            rows: list[ScrapeCandidate] = []
            seen: set[tuple[str, str]] = set()
            for candidate in candidates:
                key = (str(candidate.get("provider") or ""), str(candidate.get("provider_id") or ""))
                if key in seen or key in reserved:
                    continue
                seen.add(key)
                row = ScrapeCandidate(
                    item_id=item_id,
                    provider=key[0],
                    provider_id=key[1],
                    title=str(candidate.get("title") or ""),
                    year=candidate.get("year"),
                    score=float(candidate.get("score") or 0),
                    payload_json=_dump(candidate.get("payload") or {}),
                    llm_explanation=str(candidate.get("llm_explanation") or ""),
                    state="pending",
                    created_at=now,
                    updated_at=now,
                )
                db.add(row)
                rows.append(row)
            db.flush()
            return [self.candidate_payload(row) for row in rows]

    @staticmethod
    def candidate_payload(row: ScrapeCandidate) -> dict[str, Any]:
        return {
            "id": row.id,
            "item_id": row.item_id,
            "provider": row.provider,
            "provider_id": row.provider_id,
            "title": row.title,
            "year": row.year,
            "score": row.score,
            "payload": _load(row.payload_json, {}),
            "llm_explanation": row.llm_explanation,
            "state": row.state,
            "created_at": row.created_at,
        }

    def list_reviews(self) -> list[dict[str, Any]]:
        with self.state.session() as db:
            rows = db.execute(
                select(ScrapeCandidate, MediaItem)
                .join(MediaItem, ScrapeCandidate.item_id == MediaItem.id)
                .where(
                    ScrapeCandidate.state == "pending",
                    MediaItem.available.is_(True),
                    MediaItem.scrape_state != "ignored",
                )
                .order_by(
                    MediaItem.id,
                    ScrapeCandidate.llm_explanation.desc(),
                    ScrapeCandidate.score.desc(),
                )
            ).all()
            # 0 候选的 unmatched/review 条目(生产实锤: 「剧场版」目录清洗后空词,
            # 或所有候选都在历史中已被处理)从不出现在候选连接里, 会永远躺在片库
            # 没有任何确认入口——确认卡与 AI 自动核对都覆盖不到。显式带上
            # (candidates 为空), 用户/Agent 仍可按来源 ID 绑定或重刮。
            unmatched_query = select(MediaItem).where(
                MediaItem.scrape_state.in_(("unmatched", "review")),
                MediaItem.available.is_(True),
            )
            candidate_item_ids = {item.id for _, item in rows}
            if candidate_item_ids:
                unmatched_query = unmatched_query.where(MediaItem.id.not_in(candidate_item_ids))
            unmatched_items = db.scalars(unmatched_query.order_by(MediaItem.id)).all()
            root_ids = {int(item.root_id or 0) for _, item in rows} | {int(item.root_id or 0) for item in unmatched_items}
            root_ids.discard(0)
            root_paths: dict[int, str] = {}
            if root_ids:
                for root in db.scalars(select(MediaRoot).where(MediaRoot.id.in_(root_ids))).all():
                    root_paths[int(root.id)] = str(root.host_path or "")
        grouped: dict[int, dict[str, Any]] = {}
        for candidate, item in rows:
            group = grouped.setdefault(
                item.id,
                {"item": self.item_payload(item), "candidates": []},
            )
            group["candidates"].append(self.candidate_payload(candidate))
        for item in unmatched_items:
            grouped.setdefault(
                item.id,
                {"item": self.item_payload(item), "candidates": []},
            )
        for group in grouped.values():
            payload_item = group["item"]
            # 确认面上下文: 可读标题(季号/类型词目录用系列层重建) + 完整落盘
            # 路径——「Season 1」这类确认卡没有路径就无法核对是哪部作品。
            group["display_title"] = scrape_review_display_title(payload_item)
            group["media_path"] = scrape_review_media_path(payload_item, root_paths.get(int(payload_item.get("root_id") or 0)))
        return list(grouped.values())

    def resolve_review(
        self,
        candidate_id: int,
        *,
        state: str = "accepted",
        expected_item_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        now = time.time()
        with self.state.session() as db, db.begin():
            candidate = db.get(ScrapeCandidate, candidate_id)
            if not candidate or candidate.state != "pending":
                raise KeyError(candidate_id)
            if expected_item_id is not None and candidate.item_id != expected_item_id:
                raise ValueError("候选不属于当前媒体条目")
            item = db.get(MediaItem, candidate.item_id)
            if not item:
                raise KeyError(candidate.item_id)
            candidate.state = state
            candidate.updated_at = now
            db.execute(
                update(ScrapeCandidate)
                .where(ScrapeCandidate.item_id == item.id, ScrapeCandidate.id != candidate.id, ScrapeCandidate.state == "pending")
                .values(state="rejected", updated_at=now)
            )
            return self.candidate_payload(candidate), self.item_payload(item)

    def review_candidate(
        self,
        candidate_id: int,
        *,
        expected_item_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read a pending candidate without consuming it during remote I/O."""
        with self.state.session() as db:
            candidate = db.get(ScrapeCandidate, candidate_id)
            if not candidate or candidate.state != "pending":
                raise KeyError(candidate_id)
            if expected_item_id is not None and candidate.item_id != expected_item_id:
                raise ValueError("候选不属于当前媒体条目")
            item = db.get(MediaItem, candidate.item_id)
            if not item:
                raise KeyError(candidate.item_id)
            return self.candidate_payload(candidate), self.item_payload(item)

    def apply_review_metadata(
        self,
        candidate_id: int,
        values: dict[str, Any],
        *,
        expected_item_id: int | None = None,
        confidence: float,
    ) -> dict[str, Any]:
        """Accept one still-pending candidate and update its item atomically."""
        now = time.time()
        with self.state.session() as db, db.begin():
            candidate = db.get(ScrapeCandidate, candidate_id)
            if not candidate or candidate.state != "pending":
                raise KeyError(candidate_id)
            if expected_item_id is not None and candidate.item_id != expected_item_id:
                raise ValueError("候选不属于当前媒体条目")
            item = db.get(MediaItem, candidate.item_id)
            if not item:
                raise KeyError(candidate.item_id)
            candidate.state = "accepted"
            candidate.updated_at = now
            db.execute(
                update(ScrapeCandidate)
                .where(
                    ScrapeCandidate.item_id == item.id,
                    ScrapeCandidate.id != candidate.id,
                    ScrapeCandidate.state == "pending",
                )
                .values(state="rejected", updated_at=now)
            )
            for key in (
                "title", "original_title", "normalized_title", "year", "season", "installment_kind",
                "bangumi_subject_id", "tmdb_id", "tmdb_media_type", "imdb_id",
            ):
                if key in values:
                    setattr(item, key, values[key])
            metadata = _merge_user_metadata(item.metadata_json, values.get("metadata"))
            item.metadata_json = _dump(metadata)
            _apply_user_field_overrides(item, metadata)
            item.scrape_state = "matched"
            item.match_confidence = confidence
            item.last_scraped_at = now
            item.updated_at = now
            return self.item_payload(item)
