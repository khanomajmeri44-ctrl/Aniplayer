"""Wait queue rules with atomic addition and conditional result publication."""

from __future__ import annotations

import copy
import time
from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.clock import now_iso
from .ports import QueueCache, SmartFollowStore

_T = TypeVar("_T")



# 订阅提交已落定(无需重试)的判定:稳定错误码优先 + 旧中文文本兜底。
SUBSCRIBE_SETTLED_CODES = frozenset({"subscription.already_subscribed", "subscription.duplicate_blocked", "subscription.exists"})
SUBSCRIBE_SETTLED_MARKERS = ("已经全部订阅", "已阻止重复添加", "已经存在订阅")

class CacheSmartFollowStore:
    def __init__(self, cache: QueueCache) -> None:
        self.cache = cache

    def read(self) -> Any:
        return self.cache.get_any("smart_follow", "queue")

    def replace(self, value: dict[str, Any]) -> None:
        self.cache.set("smart_follow", "queue", value)

    def update(self, mutation: Callable[[Any], dict[str, Any]]) -> Any:
        return self.cache.update("smart_follow", "queue", mutation)


class SmartFollowQueueService:
    def __init__(
        self,
        store: SmartFollowStore,
        *,
        subscribe: Callable[[dict[str, Any]], dict[str, Any]],
        requirements: Callable[[], str],
        filters: Callable[[], list[str]],
        begin_commit: Callable[[], None] | None = None,
        timestamp: Callable[[], str] = now_iso,
        clock: Callable[[], float] = time.time,
        execution: ExecutionControl | None = None,
    ) -> None:
        self.store, self.subscribe, self.requirements, self.filters = store, subscribe, requirements, filters
        self.begin_commit = begin_commit if begin_commit is not None else lambda: None
        self.timestamp, self.clock = timestamp, clock
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    @staticmethod
    def _normalize(value: Any) -> dict[str, Any]:
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def smart_follow_queue(self) -> dict[str, Any]:
        return self._normalize(self._observe(self.store.read))

    def save_smart_follow_queue(self, queue: dict[str, Any]) -> None:
        # Explicit historical replace capability; queue processing uses update.
        self._observe(partial(self.execution.commit, partial(self.store.replace, copy.deepcopy(queue))))

    def public_smart_follow_queue(self) -> list[dict[str, Any]]:
        return self._observe(self._public_queue)

    def _public_queue(self) -> list[dict[str, Any]]:
        fields = ("mikan_bangumi_id", "title", "created_at", "last_checked_at", "last_message", "requirements")
        items = [
            {field: item.get(field) for field in fields}
            for item in self.smart_follow_queue().values()
            if isinstance(item, dict)
        ]
        return sorted(items, key=lambda item: str(item.get("created_at") or ""), reverse=True)

    def add_smart_follow_wait(
        self, detail: dict[str, Any], requirements: str, filters: list[str], message: str
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}

        def mutation(value: Any) -> dict[str, Any]:
            nonlocal result
            self.execution.checkpoint()
            queue = self._normalize(value)
            key = str(int(detail.get("id") or 0))
            existing = queue.get(key) if isinstance(queue.get(key), dict) else {}
            # Guarded above and narrowed without trusting the stored JSON shape.
            assert isinstance(existing, dict)
            result = {
                "mikan_bangumi_id": int(detail.get("id") or 0),
                "title": detail.get("title"),
                "requirements": requirements,
                "filters": copy.deepcopy(filters),
                "created_at": existing.get("created_at") or self._observe(self.timestamp),
                "last_checked_at": self._observe(self.timestamp),
                "last_message": message,
                "attempts": int(existing.get("attempts") or 0),
            }
            queue[key] = copy.deepcopy(result)
            self.execution.checkpoint()
            return queue

        self._observe(partial(self.execution.commit, partial(self.store.update, mutation)))
        return copy.deepcopy(result)

    def process_smart_follow_queue(self, limit: int = 2) -> dict[str, Any]:
        queue = self.smart_follow_queue()
        if not queue:
            return {"checked": 0, "submitted": 0, "waiting": 0, "errors": []}
        now = self._observe(self.clock)
        checked = submitted = waiting = 0
        errors: list[str] = []
        changes: list[tuple[str, Any, dict[str, Any] | None]] = []
        for key, item in queue.items():
            self.execution.checkpoint()
            if checked >= limit:
                break
            if not isinstance(item, dict):
                changes.append((key, item, None))
                continue
            next_check_ts = float(item.get("next_check_ts") or 0)
            if next_check_ts and next_check_ts > now:
                continue
            checked += 1
            attempts = int(item.get("attempts") or 0) + 1
            expected = copy.deepcopy(item)
            try:
                result = self._observe(
                    partial(
                        self.subscribe,
                        {
                            "mikan_bangumi_id": item.get("mikan_bangumi_id"),
                            "auto_select": True,
                            "requirements": item.get("requirements") or self._observe(self.requirements),
                            "filters": item.get("filters") if item.get("filters") is not None else self._observe(self.filters),
                            "dry_run": False,
                            "queue_if_waiting": False,
                        },
                    )
                )
                if result.get("waiting"):
                    item["attempts"] = attempts
                    item["last_checked_at"] = self._observe(self.timestamp)
                    item["last_message"] = result.get("message")
                    item["next_check_ts"] = now + 180
                    waiting += 1
                    changes.append((key, expected, item))
                else:
                    submitted += 1
                    changes.append((key, expected, None))
            except InterruptedError:
                raise
            except Exception as exc:
                self.execution.checkpoint()
                message = f"{type(exc).__name__}: {exc}"
                # B1 雷区:订阅提交「已落定」判定优先看稳定错误码(域错误带
                # code),旧文本标记保留为兜底(B3 消息键化后中文标记退役)。
                settled_code = getattr(exc, "code", "")
                if settled_code in SUBSCRIBE_SETTLED_CODES or any(term in message for term in SUBSCRIBE_SETTLED_MARKERS):
                    changes.append((key, expected, None))
                else:
                    item["attempts"] = attempts
                    item["last_checked_at"] = self._observe(self.timestamp)
                    item["last_message"] = message
                    item["next_check_ts"] = now + min(1800, 180 * max(attempts, 1))
                    errors.append(message)
                    changes.append((key, expected, item))
        if changes:

            def mutation(value: Any) -> dict[str, Any]:
                self.execution.checkpoint()
                current = self._normalize(value)
                for key, expected, updated in changes:
                    # Network work runs without the storage lock. A concurrent
                    # change to this entry must survive the older result.
                    if key not in current or current[key] != expected:
                        continue
                    if updated is None:
                        current.pop(key, None)
                    else:
                        current[key] = copy.deepcopy(updated)
                self.execution.checkpoint()
                return current

            self._observe(partial(self.execution.commit, partial(self.store.update, mutation)))
        self.execution.checkpoint()
        return {"checked": checked, "submitted": submitted, "waiting": waiting, "errors": errors[:5]}

    def waiting_follow_response(
        self,
        detail: dict[str, Any],
        requirements: str,
        filters: list[str],
        candidates: list[dict[str, Any]],
        dry_run: bool,
        reason: str,
        parse_errors: list[str] | None = None,
        queue_if_waiting: bool = True,
    ) -> dict[str, Any]:
        return self._observe(
            partial(
                self._waiting_response,
                detail,
                requirements,
                filters,
                candidates,
                dry_run,
                reason,
                parse_errors,
                queue_if_waiting,
            )
        )

    def _waiting_response(
        self,
        detail: dict[str, Any],
        requirements: str,
        filters: list[str],
        candidates: list[dict[str, Any]],
        dry_run: bool,
        reason: str,
        parse_errors: list[str] | None = None,
        queue_if_waiting: bool = True,
    ) -> dict[str, Any]:
        public_candidates = [
            {
                "group_id": item.get("group_id"),
                "group_name": item.get("group_name"),
                "score": item.get("score"),
                "reasons": item.get("reasons"),
                "latest_episode": item.get("latest_episode"),
                "first_episode": item.get("first_episode"),
                "target_episode": item.get("target_episode"),
                "initial_start_episode": item.get("initial_start_episode"),
                "initial_episode_count": item.get("initial_episode_count"),
                "initial_episodes": item.get("initial_episodes"),
                "initial_missing_after_start": item.get("initial_missing_after_start"),
                "special_episode_count": item.get("special_episode_count"),
                "acceptable": item.get("acceptable"),
                "acceptable_count": item.get("acceptable_count"),
                "acceptable_titles": item.get("acceptable_titles"),
                "acceptable_items": item.get("acceptable_items"),
                "rejected_examples": item.get("rejected_examples"),
                "error": item.get("error"),
            }
            for item in candidates[:8]
        ]
        message = f"当前还没有任意满足资源要求的可用单集资源，已等待后续字幕组更新。{reason}"
        queued = None
        if not dry_run and queue_if_waiting:
            self.execution.checkpoint()
            self._observe(self.begin_commit)
            queued = self.add_smart_follow_wait(detail, requirements, filters, message)
        return {
            "ok": True,
            "dry_run": dry_run,
            "auto_select": True,
            "waiting": True,
            "queued": bool(queued),
            "queue_item": queued,
            "message": ("dry_run: " if dry_run else "") + message,
            "mikan": {
                "id": detail.get("id"),
                "title": detail.get("title"),
                "bangumi": detail.get("bangumi"),
                "group": None,
                "requested_group": None,
                "fallback_group": False,
            },
            "filters": filters,
            "requirements": requirements,
            "candidates": public_candidates,
            "parse_errors": parse_errors or [],
        }
