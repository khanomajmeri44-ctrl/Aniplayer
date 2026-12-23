from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..mikan.parsing import validate_mikan_id
from .ports import Clock, FollowFeedStore
from .rules import user_follow_card_keys, user_follow_id, user_follow_identity_keys
from .storage import GuardedFeedStore


class UserFollowService:
    def __init__(self, store: FollowFeedStore, clock: Clock, lookup: Callable[[int], dict[str, Any] | None],
                 execution: ExecutionControl | None = None) -> None:
        execution = execution if execution is not None else ContextExternalExecution()
        self.cache, self.clock, self.lookup = GuardedFeedStore(store, execution), clock, lookup


    def _user_follow_id(self, user: dict[str, Any] | str) -> str:
        return user_follow_id(user)

    def _user_follow_store(self, user: dict[str, Any] | str) -> dict[str, Any]:
        user_id = self._user_follow_id(user)
        value = self.cache.get_any("user_follows", user_id)
        if not isinstance(value, dict):
            value = {}
        items = value.get("items")
        if not isinstance(items, dict):
            items = {}
        return {"version": 1, "items": copy.deepcopy(items)}

    def _user_follow_keys(self, user: dict[str, Any] | str) -> set[str]:
        return set(self._user_follow_store(user).get("items") or {})

    def annotate_user_follows(self, payload: dict[str, Any], user: dict[str, Any] | None) -> dict[str, Any]:
        if not user:
            return payload
        store = self._user_follow_store(user)
        followed = store.get("items") or {}
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            keys = user_follow_identity_keys(item)
            matches = [key for key in keys if key in followed]
            item["user_follow_keys"] = keys
            item["user_followed"] = bool(matches)
            item["user_follow_source"] = str((followed.get(matches[0]) or {}).get("source") or "") if matches else None
        payload["user_follow"] = {
            "count": len(followed),
            "updated_at": store.get("updated_at"),
        }
        return payload

    def _set_user_follow_keys(
        self,
        user: dict[str, Any] | str,
        keys: list[str],
        record: dict[str, Any],
        *,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        user_id = self._user_follow_id(user)
        clean_keys = [str(key) for key in keys if str(key or "").strip()]
        now = self.clock.iso()

        def mutate(value: Any) -> dict[str, Any]:
            store = value if isinstance(value, dict) else {}
            items = cast(dict[str, Any], store.get("items")) if isinstance(store.get("items"), dict) else {}
            items = copy.deepcopy(items)
            for key in clean_keys:
                if not overwrite and key in items:
                    continue
                existing = cast(dict[str, Any], items.get(key)) if isinstance(items.get(key), dict) else {}
                items[key] = {
                    **existing,
                    **record,
                    "key": key,
                    "created_at": existing.get("created_at") or now,
                    "updated_at": now,
                }
            return {"version": 1, "items": items, "updated_at": now}

        return cast(dict[str, Any], self.cache.update("user_follows", user_id, mutate))

    def _remove_user_follow_keys(self, user: dict[str, Any] | str, keys: list[str]) -> dict[str, Any]:
        user_id = self._user_follow_id(user)
        clean_keys = {str(key) for key in keys if str(key or "").strip()}
        now = self.clock.iso()

        def mutate(value: Any) -> dict[str, Any]:
            store = value if isinstance(value, dict) else {}
            items = cast(dict[str, Any], store.get("items")) if isinstance(store.get("items"), dict) else {}
            items = {key: copy.deepcopy(val) for key, val in items.items() if key not in clean_keys}
            return {"version": 1, "items": items, "updated_at": now}

        return cast(dict[str, Any], self.cache.update("user_follows", user_id, mutate))

    def record_user_mikan_follow(
        self,
        user: dict[str, Any] | str,
        mikan_id: Any,
        title: str = "",
        *,
        source_job_id: str | None = None,
        overwrite: bool = True,
    ) -> None:
        try:
            mikan_id = validate_mikan_id(mikan_id)
        except Exception:
            return
        record = {
            "source": "subscribe",
            "mikan_bangumi_id": mikan_id,
            "title": str(title or "")[:180],
        }
        if source_job_id:
            record["source_job_id"] = str(source_job_id)
        self._set_user_follow_keys(user, [f"mikan:{mikan_id}"], record, overwrite=overwrite)

    def remove_user_mikan_follow_if_job(self, user: dict[str, Any] | str, mikan_id: Any, job_id: str) -> None:
        try:
            mikan_id = validate_mikan_id(mikan_id)
        except Exception:
            return
        user_id = self._user_follow_id(user)
        key = f"mikan:{mikan_id}"
        job_id = str(job_id or "")
        now = self.clock.iso()

        def mutate(value: Any) -> dict[str, Any]:
            store = value if isinstance(value, dict) else {}
            items = cast(dict[str, Any], store.get("items")) if isinstance(store.get("items"), dict) else {}
            items = copy.deepcopy(items)
            record = items.get(key)
            if isinstance(record, dict) and str(record.get("source_job_id") or "") == job_id:
                items.pop(key, None)
            return {"version": 1, "items": items, "updated_at": now}

        self.cache.update("user_follows", user_id, mutate)

    def user_follow_payload(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        bangumi_id = int(payload.get("bangumi_id") or 0)
        if bangumi_id <= 0:
            raise ValueError("bangumi_id is required")
        follow = bool(payload.get("follow"))
        item = self.lookup(bangumi_id)
        if not item:
            raise ValueError("番剧不存在或状态缓存尚未刷新")
        if follow:
            keys = user_follow_card_keys(item)
            if not keys:
                raise ValueError("无法生成追番标识")
            self._set_user_follow_keys(
                user,
                keys,
                {
                    "source": "manual",
                    "bangumi_id": bangumi_id,
                    "title": str(item.get("title") or item.get("raw_title") or "")[:180],
                },
            )
        else:
            self._remove_user_follow_keys(user, user_follow_identity_keys(item))

        annotated = self.annotate_user_follows({"items": [copy.deepcopy(item)]}, user)["items"][0]
        return {
            "ok": True,
            "bangumi_id": bangumi_id,
            "followed": bool(annotated.get("user_followed")),
            "item": annotated,
            "user_follow": {
                "count": len(self._user_follow_keys(user)),
            },
        }
