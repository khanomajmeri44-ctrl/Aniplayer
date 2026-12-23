from __future__ import annotations

from typing import Any

from ab_monitor.subscriptions.calendar_rating_refresh import (
    PASS_BUDGET,
    CalendarRatingRefresher,
)

DAY = 24 * 60 * 60


class FakeCache:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], dict[str, Any]] = {}
        self.sets: list[tuple[str, str]] = []

    def put(self, namespace: str, key: str, value: Any, ts: float) -> None:
        self.entries[(namespace, key)] = {"ts": ts, "value": value}

    def get_entry(self, namespace: str, key: str) -> dict[str, Any] | None:
        return self.entries.get((namespace, key))

    def get_any(self, namespace: str, key: str) -> Any | None:
        entry = self.entries.get((namespace, key))
        return entry.get("value") if entry else None

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.sets.append((namespace, key))
        self.entries[(namespace, key)] = {"ts": 0, "value": value}


class FakeExecution:
    def __init__(self) -> None:
        self.waits: list[float] = []
        self.checkpoints = 0
        self.fail_checkpoint = False

    def checkpoint(self) -> None:
        self.checkpoints += 1
        if self.fail_checkpoint:
            raise InterruptedError("fixture cancelled")

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)

    def commit(self, callback):
        self.checkpoint()
        callback()


def make_service(cache: FakeCache, calendar_payload: dict[str, Any], subjects: dict[int, Any] | None = None,
                 *, now: float = 10_000.0):
    subjects = subjects if subjects is not None else {}
    refreshed: list[int] = []

    def refresh_subject(subject_id: int, force_refresh: bool = False):
        del force_refresh
        refreshed.append(subject_id)
        value = subjects.get(subject_id)
        if isinstance(value, Exception):
            raise value
        return value

    def apply_subject(detail: dict[str, Any], subject: dict[str, Any]) -> dict[str, Any]:
        updated = dict(detail)
        updated["bangumi"] = {**detail.get("bangumi", {}), "rating_score": subject.get("rating", {}).get("score")}
        return updated

    execution = FakeExecution()
    service = CalendarRatingRefresher(
        calendar=lambda **kwargs: calendar_payload,
        cache=cache,
        refresh_subject=refresh_subject,
        apply_subject=apply_subject,
        execution=execution,
        clock=lambda: now,
    )
    return service, refreshed, execution


def week_payload(*mikan_ids: int) -> dict[str, Any]:
    return {"ok": True, "days": {"Mon": [{"id": mikan_id, "title": f"番剧{mikan_id}"} for mikan_id in mikan_ids]}}


def test_stale_subject_refreshed_first_and_detail_updated() -> None:
    cache = FakeCache()
    # mikan 11 → subject 900(3 天前, 旧); mikan 12 → subject 901(1 小时前, 新鲜)
    cache.put("mikan_detail", "11", {"bangumi": {"id": 900, "rating_score": 5.0}}, 0)
    cache.put("subjects", "900", {"rating": {"score": 5.0}}, 10_000.0 - 3 * DAY)
    cache.put("mikan_detail", "12", {"bangumi": {"id": 901, "rating_score": None}}, 0)
    cache.put("subjects", "901", {"rating": {"score": 6.5}}, 10_000.0 - 3600)
    service, refreshed, _execution = make_service(
        cache, week_payload(11, 12), {900: {"rating": {"score": 7.7}}}
    )

    stats = service.run_pass()

    assert refreshed == [900], "只刷过期的 900, 新鲜的 901 不动"
    assert stats["refreshed"] == 1 and stats["stale"] == 1
    updated = cache.get_any("mikan_detail", "11")
    assert updated["bangumi"]["rating_score"] == 7.7, "新评分回写 mikan_detail, 展示层立即可见"


def test_missing_subject_entry_counts_as_stale() -> None:
    cache = FakeCache()
    cache.put("mikan_detail", "21", {"bangumi": {"id": 950}}, 0)
    service, refreshed, _execution = make_service(
        cache, week_payload(21), {950: {"rating": {"score": 8.0}}}
    )

    stats = service.run_pass()

    assert refreshed == [950]
    assert stats["refreshed"] == 1


def test_budget_caps_refreshes_per_pass() -> None:
    cache = FakeCache()
    mikan_ids = tuple(range(100, 100 + PASS_BUDGET + 2))
    for offset, mikan_id in enumerate(mikan_ids):
        cache.put("mikan_detail", str(mikan_id), {"bangumi": {"id": 900 + offset}}, 0)
    subjects = {900 + offset: {"rating": {"score": 6.0}} for offset in range(len(mikan_ids))}
    service, refreshed, execution = make_service(cache, week_payload(*mikan_ids), subjects)

    stats = service.run_pass()

    assert len(refreshed) == PASS_BUDGET, "单轮预算封顶, 剩余留待下一轮"
    assert stats["refreshed"] == PASS_BUDGET
    assert len(execution.waits) == PASS_BUDGET, "每个 subject 刷新之间都保留节流间隔"


def test_cooldown_blocks_immediate_second_pass() -> None:
    cache = FakeCache()
    cache.put("mikan_detail", "31", {"bangumi": {"id": 970}}, 0)
    service, refreshed, _execution = make_service(cache, week_payload(31), {970: {"rating": {"score": 7.0}}})

    assert service.due() is True
    service.run_pass()
    assert service.due() is False
    second = service.run_pass()
    assert second.get("skipped") == 1
    assert refreshed == [970], "冷却期内第二轮不发起任何刷新"


def test_refresh_failure_does_not_abort_pass() -> None:
    cache = FakeCache()
    cache.put("mikan_detail", "41", {"bangumi": {"id": 980}}, 0)
    cache.put("mikan_detail", "42", {"bangumi": {"id": 981}}, 0)
    subjects: dict[int, Any] = {980: RuntimeError("bgm 5xx"), 981: {"rating": {"score": 9.0}}}
    service, refreshed, _execution = make_service(cache, week_payload(41, 42), subjects)

    stats = service.run_pass()

    assert sorted(refreshed) == [980, 981], "单个失败不中断本轮"
    assert stats["failed"] == 1 and stats["refreshed"] == 1


def test_detail_subject_id_mismatch_not_overwritten() -> None:
    cache = FakeCache()
    # mikan_detail 在扫描后被其他流程更新为另一个 subject: 不误写。
    cache.put("mikan_detail", "51", {"bangumi": {"id": 990}}, 0)
    service, refreshed, _execution = make_service(cache, week_payload(51), {990: {"rating": {"score": 3.0}}})
    original_set_count = len(cache.sets)

    service._stale_candidates(10_000.0)
    cache.put("mikan_detail", "51", {"bangumi": {"id": 999999}}, 0)
    service._apply_to_detail(51, 990, {"rating": {"score": 3.0}})

    assert refreshed == []
    assert len(cache.sets) == original_set_count, "id 不匹配时不得覆盖他人的 detail 更新"


def test_interrupted_error_propagates() -> None:
    cache = FakeCache()
    cache.put("mikan_detail", "61", {"bangumi": {"id": 995}}, 0)
    service, _refreshed, execution = make_service(cache, week_payload(61), {995: {"rating": {"score": 1.0}}})
    execution.fail_checkpoint = True

    try:
        service.run_pass()
    except InterruptedError:
        pass
    else:
        raise AssertionError("取消必须向上传播")
