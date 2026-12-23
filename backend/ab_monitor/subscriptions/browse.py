"""Own subscription discovery projection and cancellable background prefetch."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import copy_context
from functools import wraps
from typing import Any, TypeVar

from ..capabilities.external import (
    EXTERNAL_EXECUTION_COMMIT,
    ContextExternalExecution,
    ExecutionControl,
    external_execution,
)
from .browse_ports import (
    BrowseCache,
    BrowseCatalog,
    BrowseFeed,
    BrowseSelection,
    PrefetchScheduler,
    RatingRefresher,
)

_T = TypeVar("_T")


def _controlled(method: Callable[..., _T]) -> Callable[..., _T]:
    @wraps(method)
    def call(self: SubscriptionBrowseService, *args: Any, **kwargs: Any) -> _T:
        return self._observe(method, self, *args, **kwargs)

    return call


class ThreadPrefetchScheduler:
    def start(self, callback: Callable[[], None]) -> None:
        threading.Thread(target=callback, name="mikan-browse-prefetch", daemon=True).start()


class SubscriptionBrowseService:
    def __init__(
        self,
        *,
        catalog: Callable[[], BrowseCatalog],
        cache: BrowseCache,
        selection: BrowseSelection,
        feed: BrowseFeed,
        scheduler: PrefetchScheduler | None = None,
        execution: ExecutionControl | None = None,
        rating_refresh: RatingRefresher | None = None,
    ) -> None:
        self.catalog = catalog
        self.cache = cache
        self.selection = selection
        self.feed = feed
        self.scheduler = scheduler if scheduler is not None else ThreadPrefetchScheduler()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.rating_refresh = rating_refresh
        self.prefetch_lock = threading.Lock()
        self.prefetching_keys: set[str] = set()
        self._closed = False

    def _checkpoint(self) -> None:
        self.execution.checkpoint()

    def _observe(self, callback: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        self._checkpoint()
        try:
            result = callback(*args, **kwargs)
        except BaseException:
            self._checkpoint()
            raise
        self._checkpoint()
        return result

    def _catalog(self) -> BrowseCatalog:
        return self._observe(self.catalog)

    def _save_cache(self, namespace: str, key: str, value: Any) -> None:
        self._checkpoint()
        self.execution.commit(lambda: self.cache.set(namespace, key, value))
        self._checkpoint()

    def close(self) -> None:
        # A network call already in flight may finish; its later writes are fenced.
        with self.prefetch_lock:
            self._closed = True

    def _schedule(self, key: str, operation: Callable[[], object]) -> bool:
        self._checkpoint()
        source_context = copy_context()
        source_commit = EXTERNAL_EXECUTION_COMMIT.get()
        with self.prefetch_lock:
            if self._closed:
                raise InterruptedError("subscription prefetch stopped")
            if key in self.prefetching_keys:
                return False
            self.prefetching_keys.add(key)

        def check() -> None:
            with self.prefetch_lock:
                if self._closed:
                    raise InterruptedError("subscription prefetch stopped")
            # Run the captured upstream check, avoiding recursion into this scope.
            source_context.copy().run(self.execution.checkpoint)

        def commit(callback: Callable[[], None]) -> None:
            check()

            def guarded() -> None:
                check()
                callback()

            if source_commit is not None:
                source_commit(guarded)
            else:
                guarded()

        def worker() -> None:
            try:
                with external_execution(check, commit):
                    self._observe(operation)
            except InterruptedError:
                pass
            finally:
                with self.prefetch_lock:
                    self.prefetching_keys.discard(key)

        try:
            self._observe(self.scheduler.start, lambda: source_context.copy().run(worker))
        except BaseException:
            with self.prefetch_lock:
                self.prefetching_keys.discard(key)
            raise
        return True

    @_controlled
    def start_mikan_prefetch(self) -> None:
        self.start_mikan_asset_prefetch(day=None, include_details=False)

    @_controlled
    def start_mikan_asset_prefetch(
        self, day: str | None = None, include_details: bool = True, detail_limit: int | None = None
    ) -> bool:
        key = f"{day or 'all'}:{1 if include_details else 0}:{detail_limit or 'all'}"
        return self._schedule(
            key,
            lambda: self._observe(
                self._catalog().prefetch_calendar_assets,
                day=day,
                include_details=include_details,
                detail_limit=detail_limit,
            ),
        )

    @_controlled
    def start_mikan_items_prefetch(self, items: list[dict[str, Any]], include_details: bool = True) -> bool:
        ids = [str(item.get("id")) for item in items if item.get("id")]
        if not ids:
            return False
        key = "items:" + ",".join(ids[:40])
        items_copy = [dict(item) for item in items[:40]]
        return self._schedule(
            key, lambda: self._observe(self._catalog().prefetch_cards, items_copy, include_details=include_details)
        )

    @_controlled
    def start_rating_refresh(self) -> bool:
        """发现页评分的每日过期刷新: 后台单飞线程按 24h TTL 慢速逐个刷新。

        单飞与取消围栏复用 _schedule; 冷却门(半小时)在 refresher 内部把关,
        页面高频访问不会放大成对 bgm 的请求突发。
        """
        refresher = self.rating_refresh
        if refresher is None or not self._observe(refresher.due):
            return False
        return self._schedule("calendar-rating-refresh", lambda: self._observe(refresher.run_pass))

    @_controlled
    def mikan_calendar_payload(self, day: str | None = None, force_refresh: bool = False) -> dict[str, Any]:
        payload = self._observe(
            self._catalog().calendar, day=day, force_refresh=force_refresh, allow_stale=not force_refresh
        )
        payload["default_filters"] = self._observe(self.selection.default_rss_filters)
        payload["default_requirements"] = self._observe(self.selection.follow_requirements_default)
        if day:
            items = payload.get("items") or []
            payload["items"] = self.enrich_mikan_cards(items, limit=len(items), network=False)
            self.start_mikan_asset_prefetch(day=day, include_details=True)
        else:
            self.start_mikan_asset_prefetch(day=None, include_details=False)
        self.start_rating_refresh()
        return payload

    @_controlled
    def enrich_mikan_cards(
        self, cards: list[dict[str, Any]], limit: int = 8, network: bool = True
    ) -> list[dict[str, Any]]:
        enriched = []
        for idx, card in enumerate(cards):
            item = dict(card)
            if idx < limit or not network:
                try:
                    detail: dict[str, Any] | None
                    if network:
                        detail = self._observe(self._catalog().detail, int(card["id"]))
                    else:
                        cached = self._observe(self.cache.get_any, "mikan_detail", str(int(card["id"])))
                        detail = cached if isinstance(cached, dict) else None
                    if not detail:
                        item["rating_state"] = "pending"
                        enriched.append(item)
                        continue
                    hydrated = self._observe(self._catalog().hydrate_detail_bangumi_from_cache, detail)
                    if hydrated != detail:
                        detail = hydrated
                        self._save_cache("mikan_detail", str(int(card["id"])), detail)
                    item["bangumi"] = detail.get("bangumi")
                    item["group_count"] = len(detail.get("groups") or [])
                    bangumi = item["bangumi"] if isinstance(item.get("bangumi"), dict) else {}
                    if bangumi.get("rating_score") is not None:
                        item["rating_state"] = "ready"
                    elif (
                        not bangumi.get("id")
                        or self._observe(self.cache.get_any, "subjects", str(int(bangumi["id"]))) is not None
                    ):
                        item["rating_state"] = "unavailable"
                    else:
                        item["rating_state"] = "pending"
                except InterruptedError:
                    raise
                except Exception as exc:
                    item["detail_error"] = f"{type(exc).__name__}: {exc}"
                    item["rating_state"] = "pending"
            enriched.append(item)
        return enriched

    @_controlled
    def mikan_search_payload(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
        payload = self._observe(self._catalog().search, query, force_refresh=force_refresh)
        payload["items"] = self.enrich_mikan_cards(payload.get("items") or [], limit=24, network=False)
        payload["fast_results"] = True
        payload["default_filters"] = self._observe(self.selection.default_rss_filters)
        payload["default_requirements"] = self._observe(self.selection.follow_requirements_default)
        self.start_mikan_items_prefetch(payload.get("items") or [], include_details=True)
        return payload

    @_controlled
    def mikan_detail_payload(
        self, mikan_id: int, subgroup_id: int | None = None, force_refresh: bool = False
    ) -> dict[str, Any]:
        detail = self._observe(
            self._catalog().detail, mikan_id, force_refresh=force_refresh, refresh_bangumi=True, priority=True
        )
        self._checkpoint()
        self.start_mikan_items_prefetch([{"id": mikan_id, "cover": detail.get("cover_remote") or detail.get("cover")}])
        existing = self._observe(self.selection.existing_rss_by_url)
        existing_subscriptions = self._observe(self.selection.existing_mikan_subscriptions, mikan_id)
        existing_by_subgroup = {
            int(item["subgroup_id"]): item for item in existing_subscriptions if item.get("subgroup_id") is not None
        }
        for group in detail.get("groups") or []:
            row = existing.get(group.get("rss_url"))
            group["already_subscribed"] = bool(row)
            group["rss_id"] = row.get("id") if row else None
            subgroup_existing = existing_by_subgroup.get(int(group.get("id") or 0))
            if subgroup_existing and (not group.get("rss_id")):
                group["rss_id"] = subgroup_existing.get("rss_id")
                group["already_subscribed"] = True
        detail["already_subscribed"] = bool(existing_subscriptions)
        detail["existing_subscriptions"] = existing_subscriptions
        detail["default_filters"] = self._observe(self.selection.default_rss_filters)
        detail["default_requirements"] = self._observe(self.selection.follow_requirements_default)
        if subgroup_id is not None:
            subgroup_id = validate_subgroup_id(subgroup_id)
            group = next((g for g in detail.get("groups") or [] if int(g.get("id") or 0) == subgroup_id), None)
            if not group:
                raise ValueError("该番剧详情页没有这个字幕组 RSS")
            try:
                detail["rss_preview"] = self._observe(
                    self.feed, group["rss_url"], force_refresh=force_refresh, purpose="mikan"
                )[:10]
            except InterruptedError:
                raise
            except Exception as exc:
                detail["rss_preview_error"] = f"{type(exc).__name__}: {exc}"
            detail["selected_group"] = group
        return detail

    @_controlled
    def refresh_mikan_payload(self) -> dict[str, Any]:
        payload = self._observe(self._catalog().calendar, force_refresh=True)
        self.start_mikan_asset_prefetch(day=None, include_details=False)
        return {
            "ok": True,
            "generated_at": payload.get("generated_at"),
            "counts": payload.get("counts") or {},
            "message": "已刷新 Mikan 当季列表缓存",
        }


def validate_subgroup_id(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("字幕组 ID 无效") from None
    if number <= 0 or number > 999999:
        raise ValueError("字幕组 ID 无效")
    return number
