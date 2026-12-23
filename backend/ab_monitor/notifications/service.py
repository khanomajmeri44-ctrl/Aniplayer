from __future__ import annotations

import contextlib
import copy
import hashlib
import threading
from collections.abc import Callable
from typing import Any, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.clock import parse_iso_timestamp
from .follows import UserFollowService
from .ports import Clock, FollowFeedStore
from .rules import episode_release_signature, user_follow_id, user_follow_identity_keys
from .storage import GuardedFeedStore


class NotificationService:
    EPISODE_RELEASE_FEED_LIMIT = 50
    EPISODE_RELEASE_FEED_TTL_SECONDS = 30 * 24 * 60 * 60

    def __init__(self, store: FollowFeedStore, follows: UserFollowService, clock: Clock,
                 users: Callable[[], list[dict[str, Any]]], forwarder: Callable[[str, dict[str, Any]], None] | None = None,
                 execution: ExecutionControl | None = None) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.cache, self.follows, self.clock = GuardedFeedStore(store, self.execution), follows, clock
        self.users, self.forwarder = users, forwarder
        self.sweep_lock = threading.Lock()


    def episode_release_signature(self, episode_statuses: Any) -> tuple[list[float], str]:
        return episode_release_signature(episode_statuses)

    def sweep_episode_release_notifications(self, payload: dict[str, Any]) -> None:
        """快照落盘后调用: 比对在追番剧的落盘剧集签名, 追加用户通知条目。

        幂等: 条目 id 由 番剧+新集签名 派生, 重复扫描不会产生重复通知;
        首次见到某番剧只建档不提醒, 避免存量番库刚上线时轰炸。
        """
        if not isinstance(payload, dict):
            return
        with self.sweep_lock:
            try:
                users = [row for row in (self.users() or []) if isinstance(row, dict) and (row.get("id") or row.get("username"))]
            except Exception:
                return
            follows: dict[str, set[str]] = {}
            for user in users:
                user_id = user_follow_id(user)
                follows[user_id] = self.follows._user_follow_keys(user)
            for item in payload.get("items") or []:
                if not isinstance(item, dict):
                    continue
                keys = set(user_follow_identity_keys(item))
                if not keys:
                    continue
                followers = [uid for uid, user_keys in follows.items() if keys & user_keys]
                if not followers:
                    continue
                numbers, signature = self.episode_release_signature(item.get("episode_statuses"))
                if not numbers:
                    continue
                item_key = str(item.get("id") or "")
                seen = self.cache.get_any("notify_seen", item_key)
                seen_signature = str(seen.get("signature") or "") if isinstance(seen, dict) else ""
                if seen_signature == signature:
                    continue
                fresh: list[float] = []
                if seen_signature:
                    previous = {part for part in seen_signature.split(",") if part}
                    fresh = [n for n in numbers if f"{n:g}" not in previous]
                if fresh:
                    self._append_episode_release_entries(followers, item, fresh)
                self.cache.set("notify_seen", item_key, {"signature": signature, "checked_at": self.clock.time()})

    def _append_episode_release_entries(self, follower_ids: list[str], item: dict[str, Any], episodes: list[float]) -> None:
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        images = cast(dict[str, Any], subject.get("images")) if isinstance(subject.get("images"), dict) else {}
        cover = str(item.get("cover_remote") or images.get("large") or images.get("common") or images.get("medium") or "")
        title = str(item.get("title") or item.get("raw_title") or "")
        now = self.clock.iso()
        episode_key = ",".join(f"{n:g}" for n in episodes)
        entry_id = "rel-{}-{}".format(item.get("id"), hashlib.sha1(episode_key.encode()).hexdigest()[:10])
        for user_id in follower_ids:
            inserted = False

            def mutate(value: Any) -> dict[str, Any]:
                nonlocal inserted
                store = value if isinstance(value, dict) else {}
                items = cast(list[Any], store.get("items")) if isinstance(store.get("items"), list) else []
                items = copy.deepcopy(items)
                if any(isinstance(row, dict) and row.get("id") == entry_id for row in items):
                    return store
                inserted = True
                items.append({
                    "id": entry_id,
                    "bangumi_id": item.get("id"),
                    "title": title,
                    "episodes": list(episodes),
                    "cover": cover,
                    "created_at": now,
                    "read": False,
                })
                items.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
                cutoff = self.clock.time() - self.EPISODE_RELEASE_FEED_TTL_SECONDS
                kept: list[dict[str, Any]] = []
                for row in items:
                    created = parse_iso_timestamp(str(row.get("created_at") or "")) or 0
                    if len(kept) < self.EPISODE_RELEASE_FEED_LIMIT and created >= cutoff:
                        kept.append(row)
                return {"version": 1, "items": kept, "updated_at": now}

            try:
                self.cache.update("notify_feed", user_id, mutate)
            except InterruptedError:
                raise
            except Exception:
                continue
            if not inserted:
                continue
            # 厂商推送转发钩子由 backend 运行时注入(可无): feed 落库即转发到
            # 该用户注册的厂商通道(Mi/OPPO/vivo), 设备端系统级投递不依赖 app 存活。
            forwarder = self.forwarder
            if callable(forwarder):
                self.execution.checkpoint()
                with contextlib.suppress(Exception):
                    forwarder(user_id, {
                        "id": entry_id,
                        "bangumi_id": item.get("id"),
                        "title": title,
                        "episodes": list(episodes),
                        "cover": cover,
                        "created_at": now,
                    })

    def notifications_payload(self, user: dict[str, Any]) -> dict[str, Any]:
        user_id = user_follow_id(user)
        store = self.cache.get_any("notify_feed", user_id)
        items = cast(list[Any], store.get("items")) if isinstance(store, dict) and isinstance(store.get("items"), list) else []
        rows = [row for row in items if isinstance(row, dict)]
        unread = sum(1 for row in rows if not row.get("read"))
        return {"ok": True, "items": rows[: self.EPISODE_RELEASE_FEED_LIMIT], "unread_count": unread}

    def mark_notifications_read(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        user_id = user_follow_id(user)
        ids = {str(value) for value in (payload.get("ids") or []) if str(value or "").strip()}
        mark_all = bool(payload.get("mark_all"))
        now = self.clock.iso()

        def mutate(value: Any) -> dict[str, Any]:
            store = value if isinstance(value, dict) else {}
            items = copy.deepcopy(cast(list[Any], store.get("items"))) if isinstance(store.get("items"), list) else []
            for row in items:
                if not isinstance(row, dict) or row.get("read"):
                    continue
                if mark_all or (ids and str(row.get("id") or "") in ids):
                    row["read"] = True
                    row["read_at"] = now
            return {**store, "items": items, "updated_at": now}

        self.cache.update("notify_feed", user_id, mutate)
        return self.notifications_payload(user)
