"""发现页(新番日历)评分的每日过期与低并发后台刷新。

发现页卡片的评分来自 mikan_detail 缓存, 并在展示时经 subjects 缓存水合;
subjects 条目一旦写入就被 get_any 永续使用, 评分实际永不更新。本服务按
24h TTL 找出过期的新番 subject, 以「单飞 + 小预算 + 固定间隔」逐个强制
刷新并回写 mikan_detail, 让评分最多滞后一天, 同时保证刷新只发生在后台
慢速通道 —— 页面访问路径不对 api.bgm.tv 形成突发(封控风险)。

只扫发现页日历收集到的 subject; 库内条目与详情页的评分刷新节奏不受影响。
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

# 评分视为过期前允许的缓存年龄: 「每天过期」
RATING_TTL_SECONDS = 24 * 60 * 60
# 两轮刷新之间的最小间隔: 一轮跑完后至少冷却半小时才允许下一轮
PASS_COOLDOWN_SECONDS = 30 * 60
# 单轮最多强制刷新的 subject 数: 控制对 bgm 的突发上限
PASS_BUDGET = 10
# 相邻两个 subject 刷新之间的间隔: 低并发的核心节流
PACE_SECONDS = 4.0


class RatingRefreshCache(Protocol):
    def get_entry(self, namespace: str, key: str) -> dict[str, Any] | None: ...
    def get_any(self, namespace: str, key: str) -> Any | None: ...
    def set(self, namespace: str, key: str, value: Any) -> None: ...


class RatingRefreshExecution(Protocol):
    def checkpoint(self) -> None: ...
    def wait(self, seconds: float) -> None: ...
    def commit(self, callback: Callable[[], None]) -> None: ...


class CalendarRatingRefresher:
    def __init__(
        self,
        *,
        calendar: Callable[..., dict[str, Any]],
        cache: RatingRefreshCache,
        refresh_subject: Callable[..., Any],
        apply_subject: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        execution: RatingRefreshExecution,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._calendar = calendar
        self._cache = cache
        self._refresh_subject = refresh_subject
        self._apply_subject = apply_subject
        self._execution = execution
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._last_pass_at = 0.0

    def due(self) -> bool:
        with self._lock:
            return float(self._clock()) - self._last_pass_at >= PASS_COOLDOWN_SECONDS

    def run_pass(self) -> dict[str, int]:
        """执行一轮刷新(在 browse 的后台单飞线程里跑); 冷却期内直接跳过。"""
        with self._lock:
            now = float(self._clock())
            if now - self._last_pass_at < PASS_COOLDOWN_SECONDS:
                return {"skipped": 1}
            self._last_pass_at = now
        candidates = self._stale_candidates(now)
        stats = {"scanned": candidates[0], "stale": len(candidates[1]), "refreshed": 0, "failed": 0}
        for _age, subject_id, mikan_id in candidates[1][:PASS_BUDGET]:
            self._execution.checkpoint()
            try:
                subject = self._refresh_subject(subject_id)
            except InterruptedError:
                raise
            except Exception:
                stats["failed"] += 1
                self._execution.wait(PACE_SECONDS)
                continue
            if isinstance(subject, dict):
                self._apply_to_detail(mikan_id, subject_id, subject)
                stats["refreshed"] += 1
            # 失败返回的 stale subject 不更新缓存 ts, 下一轮按年龄自然重试。
            self._execution.wait(PACE_SECONDS)
        return stats

    def _stale_candidates(self, now: float) -> tuple[int, list[tuple[float, int, int]]]:
        """扫描(缓存的)全周日历, 收集评分过期/缺失的 (age, subject_id, mikan_id)。"""
        try:
            payload = self._calendar(force_refresh=False, allow_stale=True)
        except InterruptedError:
            raise
        except Exception:
            return (0, [])
        items: list[dict[str, Any]] = []
        if isinstance(payload.get("items"), list):
            items = [row for row in payload["items"] if isinstance(row, dict)]
        else:
            for value in (payload.get("days") or {}).values():
                items.extend(row for row in (value or []) if isinstance(row, dict))
        candidates: list[tuple[float, int, int]] = []
        for item in items:
            self._execution.checkpoint()
            mikan_id = int(item.get("id") or 0)
            if not mikan_id:
                continue
            detail = self._cache.get_any("mikan_detail", str(mikan_id))
            bangumi = detail.get("bangumi") if isinstance(detail, dict) and isinstance(detail.get("bangumi"), dict) else None
            subject_id = int((bangumi or {}).get("id") or 0)
            if not subject_id:
                continue
            entry = self._cache.get_entry("subjects", str(subject_id))
            age = now - float((entry or {}).get("ts") or 0) if entry else float("inf")
            if age < RATING_TTL_SECONDS:
                continue
            candidates.append((age, subject_id, mikan_id))
        candidates.sort(reverse=True)
        return (len(items), candidates)

    def _apply_to_detail(self, mikan_id: int, subject_id: int, subject: dict[str, Any]) -> None:
        detail = self._cache.get_any("mikan_detail", str(mikan_id))
        if not isinstance(detail, dict):
            return
        raw_bangumi = detail.get("bangumi")
        bangumi = raw_bangumi if isinstance(raw_bangumi, dict) else {}
        if int(bangumi.get("id") or 0) != subject_id:
            return
        updated = self._apply_subject(detail, subject)
        if updated != detail:
            cache_key = str(mikan_id)
            self._execution.commit(lambda: self._cache.set("mikan_detail", cache_key, updated))
