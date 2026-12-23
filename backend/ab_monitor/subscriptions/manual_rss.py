"""Manual RSS subscription helpers: public-target validation and feed analysis."""

from __future__ import annotations

import urllib.parse
from typing import Any

from ..rules.sources import ab_filter_values
from .feed_analysis import MAX_SAMPLES, analyse_feed
from .store import SqliteSubscriptionStore

DEFAULT_MANUAL_RSS_GROUP = "手动 RSS"
MAX_RSS_URL_LENGTH = 2048


def validate_manual_rss_url(raw: Any) -> str:
    """Validate a user-supplied feed URL before it reaches the shared RSS client.

    The outbound transport already rejects non-http(s), credentials and
    public-to-private redirects. This fail-closed preflight additionally blocks
    direct requests to loopback/private hosts and DNS names resolving to them.
    """
    url = str(raw or "").strip()
    if not url:
        raise ValueError("请填写 RSS 地址")
    if len(url) > MAX_RSS_URL_LENGTH:
        raise ValueError("RSS 地址过长")
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("RSS 地址格式无效") from exc
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("只支持 http/https 协议")
    if not host:
        raise ValueError("RSS 地址缺少主机名")
    if parsed.username or parsed.password:
        raise ValueError("RSS 地址不能包含用户名或密码")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("RSS 地址端口无效")
    private, _reason = is_private_target(host)
    if private:
        raise ValueError("RSS 地址必须指向公网服务器")
    return url


def analyse_manual_rss(
    url: str,
    items: list[dict[str, Any]],
    *,
    title: str = "",
    group_name: str = "",
    season: int = 0,
) -> dict[str, Any]:
    """Analyse normalized feed items and apply explicit user overrides."""
    if not items:
        raise ValueError("RSS 中没有可读取的条目")
    clean_title = str(title or "").strip()
    clean_group = str(group_name or "").strip()
    analysis = analyse_feed(
        {"name": clean_title, "url": url},
        items[:MAX_SAMPLES],
        group_name=clean_group or DEFAULT_MANUAL_RSS_GROUP,
        fallback_title=clean_title,
    )
    data = dict(analysis["data"])
    detected_title = clean_title or str(data.get("official_title") or "").strip()
    if not detected_title or detected_title == "Unknown":
        raise ValueError("无法从 RSS 标题识别作品，请填写作品名后重试")
    try:
        requested_season = int(season or 0)
    except (TypeError, ValueError):
        requested_season = 0
    detected_season = int(data.get("season") or 1)
    chosen_season = min(max(requested_season or detected_season, 1), 99)
    data["official_title"] = detected_title
    data["title_raw"] = detected_title
    data["group_name"] = clean_group or str(data.get("group_name") or "").strip() or DEFAULT_MANUAL_RSS_GROUP
    data["season"] = chosen_season
    data["season_raw"] = str(chosen_season)
    return {
        "data": data,
        "rss": {"name": detected_title, "url": url},
        "confidence": analysis["confidence"],
        "warnings": analysis["warnings"],
        "samples": [str(item.get("name") or "")[:300] for item in items[:8] if item.get("name")],
        "item_count": len(items),
    }


def manual_rss_habit(requirements: str, filters: list[str], download_existing: bool) -> dict[str, Any]:
    """Only stable form habits are persisted; URL/title/group stay per feed."""
    return {
        "requirements": requirements,
        "filters": list(filters),
        "download_existing": bool(download_existing),
    }


def _is_manual_rss(row: dict[str, Any]) -> bool:
    return str(row.get("parser") or "").strip().lower() in {"rss", "general"}


def _manual_rss_row(store: SqliteSubscriptionStore, rss_id: Any) -> dict[str, Any]:
    try:
        identifier = int(rss_id)
    except (TypeError, ValueError):
        raise ValueError("手动 RSS 订阅不存在") from None
    rows = store.rss_by_id(identifier)
    if not rows or not _is_manual_rss(rows[0]):
        raise ValueError("手动 RSS 订阅不存在")
    return rows[0]


def _public_manual_rss(rss: dict[str, Any], bangumi: dict[str, Any]) -> dict[str, Any]:
    url = str(rss.get("url") or "")
    return {
        "rss_id": int(rss["id"]),
        "bangumi_id": int(bangumi["id"]),
        "title": str(bangumi.get("official_title") or bangumi.get("title_raw") or rss.get("name") or "手动 RSS"),
        "group_name": str(bangumi.get("group_name") or DEFAULT_MANUAL_RSS_GROUP),
        "season": int(bangumi.get("season") or 1),
        "filters": ab_filter_values(bangumi.get("filter")),
        "cover": str(bangumi.get("cover") or bangumi.get("poster_link") or bangumi.get("cover_remote") or ""),
        "source_host": urllib.parse.urlsplit(url).hostname or "",
    }


def manual_rss_subscriptions(store: SqliteSubscriptionStore) -> list[dict[str, Any]]:
    rss_by_url: dict[str, dict[str, Any]] = {}
    for row in store.rss_items():
        if not _is_manual_rss(row):
            continue
        url = str(row.get("url") or "").strip()
        if url:
            rss_by_url[url] = row
    bangumi_by_url = {
        str(row.get("rss_link") or ""): row
        for row in store.bangumi_items()
        if row.get("rss_link")
    }
    items = [
        _public_manual_rss(rss, bangumi_by_url[url])
        for url, rss in rss_by_url.items()
        if url in bangumi_by_url
    ]
    return sorted(items, key=lambda item: int(item["rss_id"]))


def update_manual_rss(store: SqliteSubscriptionStore, rss_id: Any, patch: dict[str, Any]) -> dict[str, Any]:
    rss = _manual_rss_row(store, rss_id)
    url = str(rss.get("url") or "").strip()
    rows = store.bangumi_by_rss(url)
    if not rows:
        raise ValueError("手动 RSS 订阅记录不完整")
    bangumi = dict(rows[0])
    title = str(patch.get("title") or "").strip()[:160]
    if title:
        bangumi["official_title"] = title
        bangumi["title_raw"] = title
        rss = {**rss, "name": title}
    if "group_name" in patch:
        bangumi["group_name"] = str(patch.get("group_name") or "").strip()[:120] or DEFAULT_MANUAL_RSS_GROUP
    if patch.get("season") is not None:
        season = max(1, min(99, int(patch["season"])))
        bangumi["season"] = season
        bangumi["season_raw"] = str(season)
    if patch.get("filters") is not None:
        filters = [
            str(value).strip()[:80]
            for value in patch.get("filters") or []
            if str(value).strip()
        ][:16]
        bangumi["filter"] = ",".join(filters)
    store.upsert_bangumi(bangumi)
    store.upsert_rss(rss)
    return _public_manual_rss(rss, bangumi)


def delete_manual_rss(store: SqliteSubscriptionStore, rss_id: Any) -> dict[str, Any]:
    rss = _manual_rss_row(store, rss_id)
    url = str(rss.get("url") or "").strip()
    rows = store.bangumi_by_rss(url)
    if rows:
        store.upsert_bangumi({**rows[0], "deleted": True})
    store.delete_rss(int(rss["id"]))
    return {
        "ok": True,
        "rss_id": int(rss["id"]),
        "message": "已取消订阅；已下载的媒体文件和 qB 任务不会被删除。",
    }


def is_private_target(host: str) -> tuple[bool, str]:
    """proxy_guard 顶层 import 会拉起可选 proxy.py 插件(应用导入边界), 惰性转发。"""
    from ..proxy_guard import is_private_target as _impl

    return _impl(host)
