from __future__ import annotations

import hashlib
from typing import Any, cast

from ..rules.sources import mikan_rss_ids


def rss_follow_key(url: str | None) -> str | None:
    value = str(url or "").strip()
    if not value:
        return None
    return "rss:" + hashlib.sha1(value.encode("utf-8")).hexdigest()

def user_follow_identity_keys(item: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    try:
        item_id = int(item.get("id") or 0)
    except (TypeError, ValueError):
        item_id = 0
    if item_id > 0:
        keys.append(f"ab:{item_id}")
    rss_link = item.get("rss_link")
    rss_key = rss_follow_key(rss_link)
    if rss_key:
        keys.append(rss_key)
    mikan_id, _ = mikan_rss_ids(rss_link)
    if mikan_id:
        keys.append(f"mikan:{mikan_id}")
    return list(dict.fromkeys(keys))

def user_follow_card_keys(item: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    try:
        item_id = int(item.get("id") or 0)
    except (TypeError, ValueError):
        item_id = 0
    if item_id > 0:
        keys.append(f"ab:{item_id}")
    rss_key = rss_follow_key(item.get("rss_link"))
    if rss_key:
        keys.append(rss_key)
    return keys

def episode_release_signature(episode_statuses: Any) -> tuple[list[float], str]:
    """已落盘 TV 集号列表 + 稳定签名, 供刷新间比对。"""
    numbers: list[float] = []
    for row in episode_statuses or []:
        if not isinstance(row, dict) or str(row.get("status") or "") != "complete":
            continue
        try:
            number = float(cast(Any, row.get("episode")))
        except (TypeError, ValueError):
            continue
        numbers.append(number)
    numbers.sort()
    return numbers, ",".join(f"{n:g}" for n in numbers)

def user_follow_id(user: dict[str, Any] | str) -> str:
    if isinstance(user, dict):
        value = str(user.get("id") or user.get("username") or "").strip()
    else:
        value = str(user or "").strip()
    if not value:
        raise ValueError("user id is required")
    return value
