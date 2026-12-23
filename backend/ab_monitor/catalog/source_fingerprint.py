"""Content identity for immutable source items, independent of publication time."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def source_items_fingerprint(payload: dict[str, Any]) -> str | None:
    # Enrichment reads source items; volatile envelope fields are copied afresh.
    # Do not stringify unknown objects or consume arbitrary iterators. Legacy
    # non-JSON payloads keep the full-build path and their original contract.
    items = payload.get("items") or []
    pending: list[Any] = [items]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        kind = type(value)
        if kind in (dict, list):
            if id(value) in seen:
                continue  # json.dumps below rejects cycles; aliases are harmless.
            seen.add(id(value))
            if kind is dict:
                if any(type(key) is not str for key in value):
                    return None
                pending.extend(value.values())
            else:
                pending.extend(value)
        elif kind not in (str, int, float, bool, type(None)):
            return None  # No tuple/key/subclass coercion can hide a legacy change.
    try:
        encoded = json.dumps(items, sort_keys=True, ensure_ascii=True,
                             allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    return hashlib.sha256(encoded).hexdigest()
