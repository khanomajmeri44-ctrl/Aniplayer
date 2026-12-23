from __future__ import annotations

import copy
import datetime
import threading
import urllib.parse
import urllib.request
from typing import Any, cast

from ..images.gate import MikanRequestGate
from ..images.ports import ImageExecution
from ..images.service import COVER_USER_AGENT as USER_AGENT
from ..rules.sources import MIKAN_PRIMARY_HOST, is_mikan_host, mikan_url_candidates
from .parsing import (
    MIKAN_BASE_URL,
    MIKAN_DAY_LABELS,
    MIKAN_DAY_MAP,
    MIKAN_DETAIL_TTL,
    MIKAN_SEARCH_TTL,
    MikanHtmlParser,
    mikan_relative_url,
    mikan_search_queries,
    normalize_title,
    validate_mikan_id,
)
from .ports import Clock, MikanCache, MikanConfiguration, MikanCovers, MikanMetadata, MikanTransport, SystemClock


class MikanCatalogService:
    """Owns discovery, HTML parsing, cache/fallback and metadata hydration rules."""
    PREFERRED_ROUTE_TTL_SECONDS = 300.0

    def __init__(self, *, configuration: MikanConfiguration, cache: MikanCache,
                 transport: MikanTransport, metadata: MikanMetadata, images: MikanCovers,
                 gate: MikanRequestGate, execution: ImageExecution, clock: Clock | None = None,
                 direct_transport: MikanTransport | None = None) -> None:
        self.configuration = configuration
        self.cache = cache
        self.transport = transport
        self.direct_transport = direct_transport
        self.metadata = metadata
        self.images = images
        self.gate = gate
        self.execution = execution
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.parser = MikanHtmlParser(self.clock)
        self._route_lock = threading.Lock()
        self._preferred_route: tuple[float, str, bool] | None = None

    def _save_cache(self, section: str, key: str, value: Any) -> None:
        self.execution.checkpoint()
        self.execution.commit(lambda: self.cache.set(section, key, value))

    def parse_calendar(self, raw: str) -> dict[str, Any]:
        return self.parser.parse_calendar(raw)

    def parse_bangumi_cards(self, raw: str) -> list[dict[str, Any]]:
        return self.parser.parse_bangumi_cards(raw)

    def parse_detail(self, raw: str, mikan_id: int, fetch_bangumi: bool = True) -> dict[str, Any]:
        payload = self.parser.parse_detail(raw, mikan_id)
        subject_id = payload["bangumi"]["id"]
        if subject_id and fetch_bangumi:
            try:
                subject = self.metadata.subject(subject_id)
                rating = subject.get("rating") if isinstance(subject, dict) else {}
                payload["bangumi"].update({
                    "name": subject.get("name") if isinstance(subject, dict) else None,
                    "name_cn": subject.get("name_cn") if isinstance(subject, dict) else None,
                    "rating_score": rating.get("score") if isinstance(rating, dict) else None,
                    "rating_total": rating.get("total") if isinstance(rating, dict) else None,
                    "rank": rating.get("rank") if isinstance(rating, dict) else None,
                })
            except InterruptedError:
                raise
            except Exception as exc:
                payload["bangumi"]["error"] = f"{type(exc).__name__}: {exc}"
        return payload

    def prefetch_cover(self, url: str | None) -> bool:
        return self.images.prefetch_cover(url)

    def localize_card(self, item: dict[str, Any]) -> dict[str, Any]:
        result = dict(item)
        remote = result.get("cover_remote") or result.get("cover")
        if remote:
            result["cover_remote"] = remote
            result["cover"] = self.images.cached_cover_url(remote, fetch_missing=False)
            result["cover_cached"] = bool(result.get("cover") and str(result["cover"]).startswith("/static/"))
        return result

    def localize_detail(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = dict(payload)
        remote = result.get("cover_remote") or result.get("cover")
        if remote:
            result["cover_remote"] = remote
            result["cover"] = self.images.cached_cover_url(remote, fetch_missing=False)
            result["cover_cached"] = bool(result.get("cover") and str(result["cover"]).startswith("/static/"))
        return result

    def _throttle(self, priority: bool = False) -> None:
        self.gate.acquire(priority=priority)

    def _request_routes(self, url: str) -> list[tuple[str, MikanTransport, bool]]:
        if self.direct_transport is None:
            return [(url, self.transport, False)]
        routes: list[tuple[str, MikanTransport, bool]] = []
        for candidate in mikan_url_candidates(url):
            host = urllib.parse.urlparse(candidate).netloc.lower()
            if host == MIKAN_PRIMARY_HOST:
                routes.append((candidate, self.transport, False))
            else:
                routes.append((candidate, self.direct_transport, True))
                if self.transport is not self.direct_transport:
                    routes.append((candidate, self.transport, False))
        now = self.clock.time()
        with self._route_lock:
            preferred = self._preferred_route
        if preferred is not None and now - preferred[0] <= self.PREFERRED_ROUTE_TTL_SECONDS:
            pref_host, pref_direct = preferred[1], preferred[2]
            for idx, (candidate, _transport, use_direct) in enumerate(routes):
                if urllib.parse.urlparse(candidate).netloc.lower() == pref_host and use_direct == pref_direct:
                    routes.insert(0, routes.pop(idx))
                    break
        return routes

    def _request_text(self, url: str, priority: bool = False) -> str:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or not is_mikan_host(parsed.netloc):
            raise ValueError("只允许访问 Mikan 信任域名")
        attempts = max(self.configuration.retries, 1)
        routes = self._request_routes(url)
        last_exc: BaseException | None = None
        for attempt in range(attempts):
            for candidate_url, transport, use_direct in routes:
                self._throttle(priority=priority)
                req = urllib.request.Request(
                    candidate_url,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    },
                )
                try:
                    self.execution.checkpoint()
                    with transport.open(req, timeout=self.configuration.request_timeout_seconds) as response:
                        raw = response.read()
                        self.execution.checkpoint()
                        if self.direct_transport is not None:
                            host = urllib.parse.urlparse(candidate_url).netloc.lower()
                            with self._route_lock:
                                self._preferred_route = (self.clock.time(), host, use_direct)
                        return raw.decode("utf-8", "replace")
                except InterruptedError:
                    raise
                except Exception as exc:
                    last_exc = exc
            if attempt >= attempts - 1:
                assert last_exc is not None
                raise last_exc
            self.execution.wait(self.configuration.retry_delay_seconds * (attempt + 1))
        raise RuntimeError(f"Mikan request failed: {last_exc}")

    def calendar(
        self,
        day: str | None = None,
        force_refresh: bool = False,
        allow_stale: bool = False,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        payload: dict[str, Any] | None = None
        cache_entry = None if force_refresh else self.cache.get_entry("mikan_calendar", "home")
        if cache_entry is not None:
            age = self.clock.time() - float(cache_entry.get("ts", 0) or 0)
            cached_value = cache_entry.get("value")
            if not isinstance(cached_value, dict):
                cached_value = None
            if cached_value is not None and age <= self.configuration.cache_ttl_seconds:
                payload = copy.deepcopy(cached_value)
                payload["cache_age_seconds"] = int(max(age, 0))
            elif cached_value is not None and allow_stale:
                payload = copy.deepcopy(cached_value)
                payload["cache_age_seconds"] = int(max(age, 0))
                payload["cache_stale"] = True
        if payload is None:
            try:
                raw = self._request_text(MIKAN_BASE_URL + "/")
                payload = self.parse_calendar(raw)
                payload["cache_age_seconds"] = 0
                self._save_cache("mikan_calendar", "home", payload)
            except InterruptedError:
                raise
            except Exception as exc:
                stale_entry = self.cache.get_entry("mikan_calendar", "home")
                stale = stale_entry.get("value") if stale_entry else None
                if stale is None:
                    raise
                payload = copy.deepcopy(stale)
                payload["stale_error"] = f"{type(exc).__name__}: {exc}"
                payload["cache_stale"] = True
                payload["cache_age_seconds"] = int(max(self.clock.time() - float(cast(dict[str, Any], stale_entry).get("ts", 0) or 0), 0))

        if day:
            day = day.strip()
            if day not in MIKAN_DAY_MAP:
                raise ValueError("未知 Mikan 分类")
            items = [self.localize_card(item) for item in payload.get("days", {}).get(day, [])]
            return {
                "ok": True,
                "day": day,
                "label": MIKAN_DAY_LABELS[day],
                "items": items,
                "count": len(items),
                "generated_at": payload.get("generated_at"),
                "stale_error": payload.get("stale_error"),
                "cache_stale": payload.get("cache_stale", False),
                "cache_age_seconds": payload.get("cache_age_seconds"),
            }
        result = copy.deepcopy(payload)
        result["days"] = {
            key: [self.localize_card(item) for item in value]
            for key, value in (payload.get("days") or {}).items()
        }
        return {"ok": True, **result}

    def search(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
        self.execution.checkpoint()
        query = (query or "").strip()
        if not query:
            raise ValueError("搜索关键词不能为空")
        key = query[:120]
        cached = None if force_refresh else self.cache.get("mikan_search", key, MIKAN_SEARCH_TTL)
        if isinstance(cached, dict) and cached.get("items"):
            payload = copy.deepcopy(cached)
            payload["items"] = [self.localize_card(item) for item in payload.get("items") or []]
            return {"ok": True, **payload}
        try:
            items: list[dict[str, Any]] = []
            fallback_query = ""
            for candidate in mikan_search_queries(query):
                url = mikan_relative_url("/Home/Search?" + urllib.parse.urlencode({"searchstr": candidate}))
                raw = self._request_text(url)
                items = self.parse_bangumi_cards(raw)
                if items:
                    fallback_query = candidate if candidate != query else ""
                    break
            if not items:
                stale = self.cache.get_any("mikan_search", key)
                if isinstance(stale, dict) and stale.get("items"):
                    payload = copy.deepcopy(stale)
                    payload["stale_error"] = "Mikan 搜索页本次没有返回番剧卡片，已使用旧缓存"
                    payload["items"] = [self.localize_card(item) for item in payload.get("items") or []]
                    return {"ok": True, **payload}
                for candidate in mikan_search_queries(query):
                    items = self.search_calendar_fallback(candidate)
                    if items:
                        fallback_query = candidate if candidate != query else ""
                        break
            payload = {"query": query, "items": items, "generated_at": self.clock.iso()}
            if fallback_query:
                payload["fallback_query"] = fallback_query
            if items and any(item.get("source") == "calendar_fallback" for item in items):
                payload["fallback"] = "calendar"
            self._save_cache("mikan_search", key, payload)
            payload["items"] = [self.localize_card(item) for item in payload.get("items") or []]
            return {"ok": True, **payload}
        except InterruptedError:
            raise
        except Exception as exc:
            stale = self.cache.get_any("mikan_search", key)
            if stale is None:
                raise
            payload = copy.deepcopy(stale)
            payload["stale_error"] = f"{type(exc).__name__}: {exc}"
            payload["items"] = [self.localize_card(item) for item in payload.get("items") or []]
            return {"ok": True, **payload}

    def search_calendar_fallback(self, query: str) -> list[dict[str, Any]]:
        try:
            calendar = self.calendar(force_refresh=False)
        except InterruptedError:
            raise
        except Exception:
            return []
        needle = normalize_title(query)
        matches: list[dict[str, Any]] = []
        seen: set[int] = set()
        for items in (calendar.get("days") or {}).values():
            for item in items:
                title = normalize_title(item.get("title") or "")
                if not needle or needle not in title:
                    continue
                item_copy = dict(item)
                item_copy["source"] = "calendar_fallback"
                if int(item_copy["id"]) not in seen:
                    matches.append(item_copy)
                    seen.add(int(item_copy["id"]))
        return matches

    def _detail_html_fresh(self, payload: Any, ttl: int) -> bool:
        if not isinstance(payload, dict):
            return False
        raw = payload.get("generated_at")
        if not isinstance(raw, str) or not raw.strip():
            return True
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            generated = datetime.datetime.fromisoformat(text)
        except ValueError:
            return True
        if generated.tzinfo is None:
            generated = generated.replace(tzinfo=datetime.UTC)
        age = self.clock.time() - generated.timestamp()
        return age <= ttl

    def detail(
        self,
        mikan_id: int,
        force_refresh: bool = False,
        refresh_bangumi: bool = False,
        priority: bool = False,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        mikan_id = validate_mikan_id(mikan_id)
        key = str(mikan_id)
        cached = None if force_refresh else self.cache.get("mikan_detail", key, MIKAN_DETAIL_TTL)
        if cached is not None and not self._detail_html_fresh(cached, MIKAN_DETAIL_TTL):
            cached = None
        if cached is not None:
            payload = copy.deepcopy(cached)
            hydrated = self.hydrate_detail_bangumi_from_cache(payload)
            if hydrated != payload:
                payload = hydrated
                self._save_cache("mikan_detail", key, payload)
            bangumi = cast(dict[str, Any], payload.get("bangumi")) if isinstance(payload.get("bangumi"), dict) else {}
            if refresh_bangumi and bangumi.get("id") and (bangumi.get("error") or bangumi.get("rating_score") is None):
                try:
                    payload = self.refresh_detail_bangumi(payload, force_refresh=True)
                    self._save_cache("mikan_detail", key, payload)
                except InterruptedError:
                    raise
                except Exception:
                    pass
            return {"ok": True, **self.localize_detail(payload)}
        url = mikan_relative_url(f"/Home/Bangumi/{mikan_id}")
        try:
            raw = self._request_text(url, priority=priority)
            payload = self.parse_detail(raw, mikan_id, fetch_bangumi=refresh_bangumi)
            self._save_cache("mikan_detail", key, payload)
            return {"ok": True, **self.localize_detail(payload)}
        except InterruptedError:
            raise
        except Exception as exc:
            stale = self.cache.get_any("mikan_detail", key)
            if stale is None:
                raise
            payload = copy.deepcopy(stale)
            payload["stale_error"] = f"{type(exc).__name__}: {exc}"
            return {"ok": True, **self.localize_detail(payload)}

    def apply_subject_to_detail(
        self,
        payload: dict[str, Any],
        subject: dict[str, Any],
    ) -> dict[str, Any]:
        bangumi = cast(dict[str, Any], payload.get("bangumi")) if isinstance(payload.get("bangumi"), dict) else {}
        subject_id = bangumi.get("id")
        if not subject_id:
            return payload
        rating = cast(dict[str, Any], subject.get("rating")) if isinstance(subject.get("rating"), dict) else {}
        updated = dict(payload)
        updated["bangumi"] = {
            **bangumi,
            "id": int(subject_id),
            "url": f"https://bangumi.tv/subject/{int(subject_id)}",
            "name": subject.get("name") or bangumi.get("name"),
            "name_cn": subject.get("name_cn") or bangumi.get("name_cn"),
            "rating_score": rating.get("score"),
            "rating_total": rating.get("total"),
            "rank": rating.get("rank"),
        }
        updated["bangumi"].pop("error", None)
        return updated

    def hydrate_detail_bangumi_from_cache(self, payload: dict[str, Any]) -> dict[str, Any]:
        bangumi = cast(dict[str, Any], payload.get("bangumi")) if isinstance(payload.get("bangumi"), dict) else {}
        subject_id = bangumi.get("id")
        if not subject_id or bangumi.get("rating_score") is not None:
            return payload
        subject = self.cache.get_any("subjects", str(int(subject_id)))
        if not isinstance(subject, dict):
            return payload
        return self.apply_subject_to_detail(payload, subject)

    def refresh_detail_bangumi(self, payload: dict[str, Any], force_refresh: bool = False) -> dict[str, Any]:
        bangumi = cast(dict[str, Any], payload.get("bangumi")) if isinstance(payload.get("bangumi"), dict) else {}
        subject_id = bangumi.get("id")
        if not subject_id:
            return payload
        subject = self.metadata.subject(int(subject_id), force_refresh=force_refresh)
        if not isinstance(subject, dict):
            return payload
        return self.apply_subject_to_detail(payload, subject)

    def prefetch_cards(self, items: list[dict[str, Any]], include_details: bool = True, limit: int | None = None) -> dict[str, int]:
        self.execution.checkpoint()
        stats = {"covers": 0, "details": 0}
        selected = items[:limit] if limit else items
        for item in selected:
            self.execution.checkpoint()
            if self.prefetch_cover(item.get("cover_remote") or item.get("cover")):
                stats["covers"] += 1
            if include_details:
                try:
                    detail = self.detail(int(item["id"]), force_refresh=False, refresh_bangumi=True)
                    if self.prefetch_cover(detail.get("cover_remote") or detail.get("cover")):
                        stats["covers"] += 1
                    stats["details"] += 1
                except InterruptedError:
                    raise
                except Exception:
                    pass
        return stats

    def prefetch_calendar_assets(
        self,
        day: str | None = None,
        include_details: bool = True,
        detail_limit: int | None = None,
    ) -> dict[str, int]:
        self.execution.checkpoint()
        calendar = self.calendar(day=day, force_refresh=False) if day else self.calendar(force_refresh=False)
        if day:
            items = calendar.get("items") or []
        else:
            items = []
            for value in (calendar.get("days") or {}).values():
                items.extend(value)
        return self.prefetch_cards(items, include_details=include_details, limit=detail_limit)
