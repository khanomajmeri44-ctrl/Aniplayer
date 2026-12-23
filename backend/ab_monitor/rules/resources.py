"""Canonical resource episode identity, separate from catalogue display numbering."""

from __future__ import annotations

import math
from typing import Any

from .episodes import same_episode_number


def historical_episode(value: Any) -> int | float | None:
    """Keep signed historical records readable without integer truncation."""
    if isinstance(value, bool):
        return None
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def resource_episode(value: Any) -> int | float | None:
    number = historical_episode(value)
    if number is None or not 0 < number <= 10000:
        return None
    return number


def require_resource_episode(value: Any) -> int | float:
    number = resource_episode(value)
    if number is None:
        raise ValueError("没有有效的目标集数")
    return number


def target_episode_list(value: Any, fallback: Any = None) -> list[int | float]:
    if isinstance(value, list):
        raw = value or ([fallback] if fallback is not None else [])
    elif value not in (None, ""):
        raw = [value]
    else:
        raw = [fallback] if fallback is not None else []
    result = []
    for item in raw:
        number = resource_episode(item)
        if number is not None and number not in result:
            result.append(number)
    if not result:
        raise ValueError("没有有效的目标集数")
    if len(result) > 80:
        raise ValueError("一次最多替换 80 集")
    return sorted(result)


def matching_episode_source(
    sources: list[dict[str, Any]], episode: int | float, source_url: str | None = None, source_hash: str | None = None
) -> dict[str, Any] | None:
    normalized_url = (source_url or "").strip()
    normalized_hash = (source_hash or "").lower().strip()
    episode_matches = [source for source in sources if same_episode_number(source.get("episode"), episode)]
    if normalized_url:
        return next((source for source in episode_matches if (source.get("url") or "").strip() == normalized_url), None)
    if normalized_hash:
        return next(
            (source for source in episode_matches if (source.get("hash") or "").lower().strip() == normalized_hash),
            None,
        )
    return episode_matches[0] if episode_matches else None


def from_head_episode_keys(
    available: list[int | float], limit: int
) -> tuple[list[int | float], int | float | None, int | None]:
    """Preserve decimal releases between consecutive mains; stop at a missing main."""
    if not available:
        return [], None, None
    ordered = sorted(set(available))
    start = 1 if 1 in ordered else ordered[0]
    count = max(int(limit or 0), 1)
    selected: list[int | float] = []
    next_main = math.floor(start) + 1
    missing = None
    for number in ordered:
        if number < start:
            continue
        if len(selected) >= count:
            break
        if number >= next_main and next_main not in ordered:
            missing = next_main
            break
        selected.append(number)
        if number == next_main:
            next_main += 1
    if missing is None and len(selected) < count and next_main not in ordered:
        missing = next_main
    return selected, start, missing
