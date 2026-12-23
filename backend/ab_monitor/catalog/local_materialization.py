"""Immutable local catalog inputs reusable across provider publications.

The projection owner publishes only after complete enrichment succeeds. Rows
are borrowed internally; merge callers own top-level rows and any mutable
status lists. Public results continue to be isolated copies.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..repositories.media import MediaRepository
from ..rules.movie_release import search_names
from .cumulative_seasons import route_cumulative_seasons
from .library_file_visibility import LibraryVideoVisibility


@dataclass(frozen=True)
class LocalMaterialization:
    revision: tuple[str, str] | None
    roots_count: int
    rows: tuple[tuple[dict[str, Any], dict[str, Any]], ...]
    video_visibility: LibraryVideoVisibility = field(default_factory=LibraryVideoVisibility)


def materialize_local_catalog(
    repository: MediaRepository,
    virtual_item: Callable[..., dict[str, Any]],
    provider_identity: Callable[[dict[str, Any]], dict[str, Any]],
    revision: tuple[str, str] | None = None,
    video_visibility: LibraryVideoVisibility = LibraryVideoVisibility(),
) -> LocalMaterialization:
    scanned_items = repository.list_items()
    roots = repository.list_roots()
    roots_by_id = {int(row['id']): row for row in roots if row['enabled']}
    scanned_items = [row for row in scanned_items if int(row['root_id']) in roots_by_id]
    files_by_item = repository.files_for_items([int(row['id']) for row in scanned_items])
    keys = [str(r["bangumi_subject_id"]) for r in scanned_items if r.get("bangumi_subject_id")
            and r.get("installment_kind") == "movie" and r.get("scrape_state") == "matched"]
    cache = getattr(getattr(repository, "state", None), "cache_entries", None)
    subjects = cache("subjects", keys) if keys and cache else {}
    rows = []
    for scanned in scanned_items:
        virtual = virtual_item(scanned, files=files_by_item.get(int(scanned['id']), []),
                               root=roots_by_id[int(scanned['root_id'])], video_visibility=video_visibility)
        sid = scanned.get("bangumi_subject_id")
        subject = (subjects.get(str(sid)) or {}).get("value")
        if (isinstance(subject, dict) and subject.get("id") == sid and scanned.get("scrape_state") == "matched"
                and scanned.get("installment_kind") == "movie"):
            virtual["search_aliases"] = search_names(subject)
        virtual.update(provider_identity(virtual))
        rows.append((scanned, virtual))
    route_cumulative_seasons(rows)
    return LocalMaterialization(revision, len(roots), tuple(rows), video_visibility)
