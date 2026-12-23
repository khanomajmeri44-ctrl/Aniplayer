"""Manual metadata overrides, custom cover storage, sidecar sync and review resolution.

Extracted from ``services/media_library.py`` so manual metadata mutations and
review resolution live in a focused module under the 2500-line file budget,
while ``MediaLibraryService`` keeps thin delegating facades.
"""
from __future__ import annotations

import copy
import hashlib
import logging
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..persistence.files import atomic_write_bytes
from ..repositories.media import MediaRepository
from ..rules.folder_identity import parse_folder_identity
from ..rules.media_catalog import normalize_title
from .scrape_sidecar import sidecar_enabled, write_sidecar

LOG = logging.getLogger("ab_monitor.media")


def apply_manual_overrides(metadata: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """Keep user-edited title/year/cover and provider hints across rescrapes."""
    existing_raw = item.get("metadata")
    existing: dict[str, Any] = existing_raw if isinstance(existing_raw, dict) else {}
    manual_raw = existing.get("manual")
    manual = manual_raw if isinstance(manual_raw, dict) else {}
    hints_raw = existing.get("provider_hints")
    hints = hints_raw if isinstance(hints_raw, dict) else {}
    payload = metadata.setdefault("metadata", {})
    if manual:
        payload["manual"] = dict(manual)
        if manual.get("title"):
            metadata["title"] = str(manual["title"])
            metadata["normalized_title"] = normalize_title(str(manual["title"]))
        if manual.get("original_title"):
            metadata["original_title"] = str(manual["original_title"])
        if manual.get("year"):
            with suppress(TypeError, ValueError):
                metadata["year"] = int(manual["year"])
    if hints:
        payload["provider_hints"] = dict(hints)
    return metadata


def save_manual_cover(static_dir: Path, library_key: str, filename: str, content: bytes) -> str:
    """Validate and save a custom cover image under static/media-covers."""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValueError("封面仅支持 JPG/PNG/WebP")
    if len(content) > 8 * 1024 * 1024:
        raise ValueError("封面需在 8MB 以内")
    if suffix in {".jpg", ".jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        raise ValueError("文件不是有效的 JPG 图片")
    if suffix == ".png" and not content.startswith(b"\x89PNG"):
        raise ValueError("文件不是有效的 PNG 图片")
    if suffix == ".webp" and (content[0:4] != b"RIFF" or content[8:12] != b"WEBP"):
        raise ValueError("文件不是有效的 WebP 图片")
    directory = static_dir / "media-covers"
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("封面目录是符号链接")
    stem = hashlib.sha1(library_key.encode(), usedforsecurity=False).hexdigest()[:16]
    version = hashlib.sha256(content).hexdigest()
    target = directory / f"{stem}-{version}{suffix}"
    # The database may still reference the previous upload until its update commits.
    atomic_write_bytes(target, content)
    return f"/static/media-covers/{target.name}"


def sync_scrape_sidecar(
    item_id: int,
    *,
    repository: MediaRepository,
    static_dir: Path,
    images_provider: Any,
) -> None:
    """Write tvshow.nfo and poster sidecar when enabled on the item's root."""
    try:
        item = repository.get_item(item_id)
        if not item or not item.get("available") or item.get("scrape_state") != "matched":
            return
        root_id = int(item.get("root_id") or 0)
        root = repository.get_root(root_id) or {}
        if not sidecar_enabled(root):
            return
        metadata = copy.deepcopy(item.get("metadata") or {})

        def check_scope() -> None:
            repository.require_scan_writer(item_id)
            current_root = repository.get_root(root_id) or {}
            if any(current_root.get(field) != root.get(field) for field in (
                "host_path", "mount_type", "smb_server", "smb_share", "enabled", "scrape_sidecar",
            )):
                raise ValueError("刮削产物的媒体目录设置已变更")
            current_item = repository.get_item(item_id) or {}
            if any(current_item.get(field) != item.get(field) for field in (
                "root_id", "relative_path", "scrape_state", "available", "updated_at",
            )):
                raise ValueError("刮削产物的媒体条目已变更")

        def fetch_poster(url: str) -> tuple[bytes, str] | None:
            if images_provider is None:
                return None
            purpose = "tmdb" if "image.tmdb.org" in url else "bangumi"
            image = images_provider.feature_image(url, purpose)
            return image.content, image.content_type

        write_sidecar(
            item,
            root,
            metadata,
            static_dir=static_dir,
            fetch_poster=fetch_poster,
            check_scope=check_scope,
            create_directory=False,
        )
    except Exception:
        LOG.warning("scrape sidecar sync failed item=%s", item_id, exc_info=True)


def reconcile_explicit_binding_hints(metadata: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """Align provider_hints with an explicit user/review binding choice.

    When an admin accepts a review candidate or binds a provider ID directly,
    a stale ``provider_hints.bangumi_subject_id`` from an earlier pin must not
    silently overwrite the newly chosen ``bangumi_subject_id`` during DB commit.
    """
    existing_raw = item.get("metadata")
    existing: dict[str, Any] = existing_raw if isinstance(existing_raw, dict) else {}
    hints_raw = existing.get("provider_hints")
    hints: dict[str, Any] = dict(hints_raw) if isinstance(hints_raw, dict) else {}
    chosen_subject = metadata.get("bangumi_subject_id")
    if "bangumi_subject_id" in hints:
        try:
            pinned = int(hints.get("bangumi_subject_id") or 0)
        except (TypeError, ValueError):
            pinned = 0
        if not chosen_subject or pinned != int(chosen_subject):
            hints.pop("bangumi_subject_id", None)
    payload = metadata.setdefault("metadata", {})
    payload["provider_hints"] = hints
    payload["binding_confirmed"] = chosen_subject
    return metadata


def resolve_review_candidate(
    candidate_id: int,
    *,
    repository: MediaRepository,
    metadata_from_candidate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    supplement_metadata: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]],
    sync_sidecar: Callable[[int], None],
    expected_item_id: int | None = None,
) -> dict[str, Any]:
    """Apply a confirmed review candidate while preserving manual overrides."""
    candidate, item = repository.review_candidate(candidate_id, expected_item_id=expected_item_id)
    metadata = metadata_from_candidate(candidate, item)
    metadata = supplement_metadata(candidate, item, metadata)
    metadata = apply_manual_overrides(metadata, item)
    metadata = reconcile_explicit_binding_hints(metadata, item)
    result = repository.apply_review_metadata(
        candidate_id,
        metadata,
        expected_item_id=expected_item_id,
        confidence=float(candidate["score"]),
    )
    sync_sidecar(int((item or {}).get("id") or expected_item_id or 0))
    return result


def apply_manual_metadata(
    library_key: str,
    patch: dict[str, Any],
    *,
    repository: MediaRepository,
    save_cover: Callable[[str, str, bytes], str],
    scrape_item: Callable[[int], Any],
    sync_review_jobs: Callable[[], None],
    sync_sidecar: Callable[[int], None],
    cover: tuple[str, bytes] | None = None,
) -> dict[str, Any]:
    """Apply manual metadata overrides from the web editor.

    - bangumi_subject_id>0 writes provider_hints and forces rescrape;
      =0 clears binding and forces automatic rescrape.
    - title/original_title/year write metadata.manual and row columns; empty/0
      clears the manual override and restores provider or folder values.
    - cover=(filename, bytes) stores under static/media-covers and updates manual.cover.
    """
    item = repository.get_item_by_library_key(library_key)
    if not item:
        raise KeyError(library_key)
    item_id = int(item["id"])
    metadata = copy.deepcopy(item.get("metadata") or {})
    manual = dict(metadata.get("manual") or {})
    hints = dict(metadata.get("provider_hints") or {})
    subject_changed = "bangumi_subject_id" in patch
    subject_hint: int | None = None
    if subject_changed:
        metadata.pop("binding_confirmed", None)
        value = int(patch.get("bangumi_subject_id") or 0)
        if value > 0:
            hints["bangumi_subject_id"] = value
            subject_hint = value
        else:
            hints.pop("bangumi_subject_id", None)

    cleared_fields: set[str] = set()
    for key in ("title", "original_title"):
        if key in patch:
            text_value = str(patch.get(key) or "").strip()
            if text_value:
                manual[key] = text_value[:256]
            else:
                manual.pop(key, None)
                cleared_fields.add(key)
    if "year" in patch:
        try:
            year = int(patch.get("year") or 0)
        except (TypeError, ValueError):
            year = 0
        if 1900 <= year <= 2100:
            manual["year"] = year
        else:
            manual.pop("year", None)
            cleared_fields.add("year")
    if patch.get("clear_cover"):
        manual.pop("cover", None)
    if cover is not None:
        manual["cover"] = save_cover(library_key, cover[0], cover[1])
    metadata["manual"] = manual
    metadata["provider_hints"] = hints

    def manual_fields() -> dict[str, Any]:
        fields: dict[str, Any] = {}
        if manual.get("title"):
            fields["title"] = str(manual["title"])
            fields["normalized_title"] = normalize_title(str(manual["title"]))
        if manual.get("original_title"):
            fields["original_title"] = str(manual["original_title"])
        if manual.get("year"):
            with suppress(TypeError, ValueError):
                fields["year"] = int(manual["year"])
        return fields

    def cleared_fallback_fields() -> dict[str, Any]:
        if not cleared_fields:
            return {}
        identity = parse_folder_identity(str(item.get("folder_name") or item.get("relative_path") or ""))
        fallback: dict[str, Any] = {}
        if "title" in cleared_fields:
            restored_title = str(identity.get("title") or item.get("folder_name") or item.get("title") or "")
            fallback["title"] = restored_title
            fallback["normalized_title"] = normalize_title(restored_title)
        if "original_title" in cleared_fields:
            fallback["original_title"] = ""
        if "year" in cleared_fields:
            fallback["year"] = identity.get("year")
        return fallback

    fields = manual_fields()
    has_provider_match = bool(
        item.get("bangumi_subject_id")
        or item.get("tmdb_id")
        or str(item.get("scrape_state") or "") == "matched"
    )
    should_rescrape = subject_changed or (bool(cleared_fields) and has_provider_match)
    if not should_rescrape and cleared_fields:
        fields = {**cleared_fallback_fields(), **fields}
    if subject_changed and subject_hint is None:
        fields["bangumi_subject_id"] = None
    repository.update_item_manual(item_id, metadata, fields)

    if should_rescrape:
        rescrape_ok = False
        try:
            scrape_item(item_id)
            rescrape_ok = True
        except Exception as exc:
            LOG.warning("manual rescrape failed item=%s: %s", item_id, exc)
        fresh = repository.get_item(item_id) or {}
        fresh_metadata = copy.deepcopy(fresh.get("metadata") or {})
        fresh_metadata["manual"] = manual
        fresh_metadata["provider_hints"] = hints
        replay_fields = manual_fields()
        if not rescrape_ok and cleared_fields:
            replay_fields = {**cleared_fallback_fields(), **replay_fields}
        repository.update_item_manual(item_id, fresh_metadata, replay_fields)
        with suppress(Exception):
            sync_review_jobs()

    sync_sidecar(item_id)
    return repository.get_item(item_id) or {}
