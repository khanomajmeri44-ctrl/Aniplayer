"""Controlled storage/transport for capturing old Mikan behavior, not its rules."""
from __future__ import annotations

import copy
import io
from types import SimpleNamespace
from typing import Any

CARD = '<li><a href="/Home/Bangumi/123" title="Demo 第二季">Demo</a><img data-src="/images/a.webp"><div class="date-text">今天</div></li>'
HOME = '<div class="sk-bangumi" data-dayofweek="5">' + CARD + '</section>'
DETAIL = ('<p class="bangumi-title">Demo 第二季</p><div style="background-image:url(/images/a.webp)"></div>'
          '<a href="https://bgm.tv/subject/456">bgm</a><p class="bangumi-info">总集数：12</p>'
          '<li class="leftbar-item"><a class="subgroup-name subgroup-9">字幕组</a><span class="date">今天</span></li>'
          '<a href="/RSS/Bangumi?bangumiId=123&amp;subgroupid=9">RSS</a>')
SUBJECT = {"name": "Demo", "name_cn": "示例", "rating": {"score": 7.6, "total": 321, "rank": 100}}


class Clock:
    def time(self) -> float:
        return 1_000_000.0

    def monotonic(self) -> float:
        return self.time()

    def iso(self) -> str:
        return "2026-10-05T00:00:00+00:00"


class Cache:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.writes: list[list[Any]] = []

    def seed(self, section: str, key: str, value: Any, age: float = 0) -> None:
        self.rows[section + ":" + key] = {"ts": Clock().time() - age, "value": copy.deepcopy(value)}

    def get_entry(self, section: str, key: str) -> dict[str, Any] | None:
        return copy.deepcopy(self.rows.get(section + ":" + key))

    def get_any(self, section: str, key: str) -> Any:
        row = self.get_entry(section, key)
        return row["value"] if row else None

    def get(self, section: str, key: str, ttl: int) -> Any:
        row = self.get_entry(section, key)
        return row["value"] if row and Clock().time() - row["ts"] <= ttl else None

    def set(self, section: str, key: str, value: Any) -> None:
        self.seed(section, key, value)
        self.writes.append([section, key, copy.deepcopy(value)])


class Transport:
    def __init__(self, replies: list[bytes | Exception]) -> None:
        self.replies = list(replies)
        self.calls: list[Any] = []

    def open(self, request: Any, *, timeout: float) -> io.BytesIO:
        self.calls.append([request.full_url, dict(request.header_items()), timeout])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)


class Metadata:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    def subject(self, value: int, force_refresh: bool = False) -> dict[str, Any]:
        self.calls.append([value, force_refresh])
        return copy.deepcopy(SUBJECT)


def scenarios(factory: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name in ["calendar", "calendar_day", "invalid_day", "calendar_hit", "calendar_stale",
                 "calendar_failure", "search", "search_broad", "search_empty", "search_hit",
                 "search_stale", "search_calendar", "empty_query", "detail", "detail_enriched",
                 "detail_hit", "detail_hydrate", "detail_refresh", "detail_stale", "invalid_id", "cards_parse",
                 "detail_metadata_failure", "detail_cached_metadata_failure", "prefetch_partial",
                 "prefetch_calendar_limited", "prefetch_no_details"]:
        cache = Cache()
        metadata = Metadata()
        if name in {"detail_metadata_failure", "detail_cached_metadata_failure"}:
            def failed_subject(value: int, force_refresh: bool = False, calls: list[Any] = metadata.calls) -> dict[str, Any]:
                calls.append([value, force_refresh])
                raise OSError("metadata offline")
            metadata.subject = failed_subject
        replies: list[bytes | Exception] = [HOME.encode()]
        if name.startswith("search"):
            replies = [CARD.encode()]
        if name == "search_broad":
            replies = [b"", CARD.encode()]
        if name in {"search_empty", "search_calendar"}:
            replies = [b"", b"", HOME.encode() if name == "search_calendar" else b""]
        if name.startswith("detail"):
            replies = [DETAIL.encode()]
        if name in {"calendar_failure", "search_stale", "detail_stale"}:
            replies = [OSError("offline"), OSError("offline")]
        if name == "prefetch_partial":
            replies = [DETAIL.encode(), OSError("detail offline"), OSError("detail offline")]
        if name == "prefetch_calendar_limited":
            replies = [HOME.encode(), DETAIL.encode()]
        if name == "prefetch_no_details":
            replies = []
        transport = Transport(replies)
        client = factory(cache, transport, metadata)
        if name in {"calendar_hit", "calendar_stale", "calendar_failure", "search_calendar"}:
            cache.seed("mikan_calendar", "home", {"days": {"Fri": [{"id": 123, "title": "Demo 第二季"}]}, "generated_at": "old"},
                       age=500 if name in {"calendar_stale", "calendar_failure"} else 0)
        if name in {"search_hit", "search_stale"}:
            cache.seed("mikan_search", "Demo 第二季", {"query": "Demo 第二季", "items": [{"id": 123, "title": "Demo"}]},
                       age=5000 if name == "search_stale" else 0)
        if name in {"detail_hit", "detail_hydrate", "detail_refresh", "detail_stale"}:
            cache.seed("mikan_detail", "123", {"id": 123, "title": "Demo", "bangumi": {"id": 456, "rating_score": None}, "groups": []},
                       age=90000 if name == "detail_stale" else 0)
        if name == "detail_cached_metadata_failure":
            cache.seed("mikan_detail", "123", {"id": 123, "title": "Demo", "bangumi": {"id": 456}, "groups": []})
        covers: list[Any] = []
        if name.startswith("prefetch"):
            def fetch_cover(url: str | None, calls: list[Any] = covers) -> bool:
                calls.append(url)
                return bool(url)
            client.prefetch_cover = fetch_cover
        if name == "detail_hydrate":
            cache.seed("subjects", "456", SUBJECT)
        try:
            if name.startswith("calendar") or name == "invalid_day":
                payload = client.calendar(day="Fri" if name == "calendar_day" else "BAD" if name == "invalid_day" else None,
                                          allow_stale=name == "calendar_stale")
            elif name.startswith("search") or name == "empty_query":
                payload = client.search("" if name == "empty_query" else "Demo 第二季")
            elif name.startswith("detail") or name == "invalid_id":
                payload = client.detail(0 if name == "invalid_id" else 123, refresh_bangumi=name in {"detail_enriched", "detail_refresh", "detail_metadata_failure", "detail_cached_metadata_failure"})
            elif name == "prefetch_calendar_limited":
                payload = client.prefetch_calendar_assets(day="Fri", include_details=True, detail_limit=1)
            elif name.startswith("prefetch"):
                payload = client.prefetch_cards([{"id": 123, "cover": "/images/a.webp"}, {"id": 124}],
                                                include_details=name != "prefetch_no_details")
            else:
                payload = client.parse_bangumi_cards(CARD + CARD + '<li><a href="/Home/Bangumi/125">Other</a><img src="http://evil.example/a"></li>')
        except Exception as exc:
            payload = {"exception": type(exc).__name__, "message": str(exc)}
        result[name] = {"result": payload, "requests": transport.calls, "metadata": metadata.calls,
                        "writes": cache.writes, "rows": cache.rows}
        if name.startswith("prefetch"):
            result[name]["cover_requests"] = covers
    return result


def configuration(static_dir: Any) -> Any:
    return SimpleNamespace(static_dir=static_dir, retries=2, retry_delay_seconds=0,
                           request_timeout_seconds=10, cache_ttl_seconds=60, mikan_images_proxied=False)
