from __future__ import annotations

import copy
from typing import Any


def merge_push_config(raw_current: object, patch: dict[str, Any]) -> dict[str, Any]:
    """Merge detached push configuration; empty preserves, None clears."""
    current = copy.deepcopy(raw_current) if isinstance(raw_current, dict) else {}
    for provider, fields in (patch or {}).items():
        if not isinstance(fields, dict):
            continue
        section = current.setdefault(provider, {})
        for field, value in fields.items():
            if value is None:
                section.pop(field, None)
            elif str(value).strip():
                section[field] = str(value).strip()
    return current
