"""One immutable publication of provider rows before series assembly.

Reuse requires unchanged local inputs, complete source-row identities and
unchanged ordered matching identities. Non-JSON or aliased input retains the
original full-copy path. Public callers receive isolated catalog copies.
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..rules.media_catalog import normalize_title
from .local_materialization import LocalMaterialization
from .local_ownership import catalog_local_paths
from .source_fingerprint import source_items_fingerprint


def _unaliased_json(payload: Any) -> bool:
    seen: set[int] = set()
    pending: list[Any] = [payload]
    while pending:
        value = pending.pop()
        kind = type(value)
        if kind in (dict, list):
            if id(value) in seen:
                return False
            seen.add(id(value))
            if kind is dict:
                if any(type(key) is not str for key in value):
                    return False
                pending.extend(value.values())
            else:
                pending.extend(value)
        elif kind not in (str, int, float, bool, type(None)):
            return False
    return True


def _matching_identity(row: dict[str, Any]) -> tuple[Any, ...]:
    bangumi = row.get('bangumi_tv')
    bangumi = bangumi if isinstance(bangumi, dict) else {}
    subject = bangumi.get('subject')
    subject = subject if isinstance(subject, dict) else {}
    return (int(subject.get('id') or bangumi.get('subject_id') or 0),
            int(row.get('season') or 1), str(row.get('installment_kind') or 'tv'),
            normalize_title(str(row.get('title') or '')))


@dataclass(frozen=True)
class ProviderMergePublication:
    local: LocalMaterialization
    signatures: tuple[str | None, ...]
    identities: tuple[tuple[Any, ...], ...]
    rows: tuple[dict[str, Any], ...]
    virtuals: tuple[dict[str, Any], ...]


class ProviderMergePlan:
    def __init__(self, payload: dict[str, Any], local: LocalMaterialization,
                 previous: ProviderMergePublication | None,
                 provider_identity: Callable[[dict[str, Any]], dict[str, Any]]):
        sources = [row for row in payload.get('items') or [] if isinstance(row, dict)]
        self.local = local
        self.source_paths = tuple(catalog_local_paths(row) for row in sources)
        self.signatures = tuple(source_items_fingerprint({'items': [row]}) for row in sources)
        self.rows: list[dict[str, Any]] = []
        candidates: set[int] = set()
        for index, source in enumerate(sources):
            signature = self.signatures[index]
            if (previous is not None and previous.local is local and index < len(previous.rows)
                    and signature is not None and signature == previous.signatures[index]):
                row = dict(previous.rows[index])
                candidates.add(index)
            else:
                row = copy.deepcopy(source)
                row.update(provider_identity(row))
            self.rows.append(row)
        self.identities: tuple[tuple[Any, ...], ...] | None
        try:
            self.identities = tuple(
                (*_matching_identity(row), paths) for row, paths in zip(self.rows, self.source_paths, strict=True)
            )
        except (ValueError, TypeError, OverflowError):
            # Planning must not introduce validation absent from the old
            # merge path (e.g. an unrelated JSON subject id of "unknown").
            self.identities = None
        if previous is None or self.identities != previous.identities:
            # An earlier provider may stop claiming a local source. Even an
            # unchanged later provider must then receive those local files.
            for index in candidates:
                row = copy.deepcopy(sources[index])
                row.update(provider_identity(row))
                self.rows[index] = row
            candidates.clear()
        self.reused_virtuals: tuple[dict[str, Any], ...] | None = (
            previous.virtuals if previous is not None and previous.local is local
            and self.identities == previous.identities else None)
        self.skip_targets = {id(self.rows[index]) for index in candidates}
        self.publication: ProviderMergePublication | None = None

    def capture(self, items: list[dict[str, Any]]) -> None:
        # Later series assembly writes only top-level fields and replaces its
        # entry lists. Keep separate top-level rows for this immutable input.
        assert self.identities is not None
        self.publication = ProviderMergePublication(
            self.local, self.signatures, self.identities, tuple(dict(row) for row in self.rows),
            tuple(dict(row) for row in items[len(self.rows):]))


def provider_merge_plan(payload: dict[str, Any], local: LocalMaterialization,
                        previous: ProviderMergePublication | None,
                        provider_identity: Callable[[dict[str, Any]], dict[str, Any]]) -> ProviderMergePlan | None:
    if not _unaliased_json(payload):
        return None
    plan = ProviderMergePlan(payload, local, previous, provider_identity)
    return plan if plan.identities is not None else None
