"""Binding provider metadata to a media-library item."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..capabilities.external import ContextExternalExecution
from ..capabilities.media import MediaMetadataSource
from ..integrations.tmdb import TmdbClient
from ..repositories.media import MediaRepository
from ..rules.media_catalog import effective_provider_hints
from .media_manual_metadata import apply_manual_overrides, reconcile_explicit_binding_hints


def tmdb_media_type_order(
    item: dict[str, Any] | None,
    hints: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Return preferred TMDB lookup order (movie vs tv) to avoid ID collisions.

    TMDB TV and Movie namespaces are independent (TV ID N != Movie ID N).
    Prefer ``movie`` first when NFO ``<tmdbtype>`` or folder identity marks the
    item as a movie; otherwise try ``tv`` first.
    """
    explicit = str((hints or {}).get("tmdb_media_type") or (item or {}).get("tmdb_media_type") or "").strip().lower()
    if explicit == "movie":
        return ("movie", "tv")
    if explicit == "tv":
        return ("tv", "movie")
    if str((item or {}).get("installment_kind") or "").strip().lower() == "movie":
        return ("movie", "tv")
    return ("tv", "movie")


def bind_provider_metadata(
    item_id: int,
    provider: str,
    provider_id: str,
    *,
    repository: MediaRepository,
    bangumi: MediaMetadataSource,
    tmdb: TmdbClient,
    metadata_from_candidate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    supplement_metadata: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    sync_sidecar: Callable[[int], None] | None = None,
    expected_review_revision: float | None = None,
) -> dict[str, Any]:
    item = repository.get_item(item_id)
    if not item:
        raise KeyError(item_id)
    provider = str(provider or "").strip().casefold()
    try:
        numeric_provider_id = int(str(provider_id).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("来源条目 ID 必须是正整数") from exc
    if numeric_provider_id <= 0:
        raise ValueError("来源条目 ID 必须是正整数")
    if provider == "bangumi":
        subject = bangumi.subject(numeric_provider_id, force_refresh=True)
        if not subject:
            raise ValueError("Bangumi 条目不存在")
        candidate = {
            "provider": "bangumi", "provider_id": str(subject["id"]),
            "title": subject.get("name_cn") or subject.get("name") or item["title"],
            "score": 1.0, "payload": subject,
        }
    elif provider == "tmdb":
        if not tmdb.enabled():
            raise ValueError("TMDB 尚未配置，请先在“我的 > 元数据”中启用 TMDB 并保存 Bearer Token")
        detail = None
        media_type = ""
        hints = effective_provider_hints(item.get("metadata"))
        root = repository.get_root(int(item.get("root_id") or 0)) or {}
        language = str(root.get("metadata_language") or "zh-CN")
        for kind in tmdb_media_type_order(item, hints):
            try:
                detail = tmdb.detail(kind, numeric_provider_id, language=language, force=True)
            except InterruptedError:
                raise
            except Exception:
                continue
            if detail.get("id"):
                media_type = kind
                break
        if not detail or not media_type:
            raise ValueError("TMDB 条目不存在")
        candidate = {
            "provider": "tmdb", "provider_id": str(detail["id"]),
            "title": detail.get("name") or detail.get("title") or item["title"],
            "score": 1.0, "payload": {**detail, "media_type": media_type},
        }
    else:
        raise ValueError("不支持的元数据来源")
    metadata = metadata_from_candidate(candidate, item)
    if supplement_metadata is not None:
        metadata = supplement_metadata(candidate, item, metadata)
    metadata = apply_manual_overrides(metadata, item)
    metadata = reconcile_explicit_binding_hints(metadata, item)
    if expected_review_revision is None:
        result = repository.apply_item_metadata(item_id, metadata, state="matched", confidence=1.0)
        if sync_sidecar is not None:
            sync_sidecar(item_id)
        return result

    result = {}

    def apply() -> None:
        result.update(repository.apply_item_metadata(
            item_id, metadata, state="matched", confidence=1.0,
            expected_review_revision=expected_review_revision,
        ))

    ContextExternalExecution().commit(apply)
    if sync_sidecar is not None:
        sync_sidecar(item_id)
    return result
