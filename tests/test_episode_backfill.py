"""自动补全缺集调度器回归: 适用范围/分流/重试/任务卡同步。"""
from __future__ import annotations

import datetime as dt
import time
from types import SimpleNamespace
from typing import Any

from ab_monitor.jobs import InsertOp, UpdateOp
from ab_monitor.services.episode_backfill import (
    EpisodeBackfillScheduler,
    backfill_notice_key,
    episode_label,
)
from job_domain_test_support import build_job_service, read_job_rows


class FakeCache:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], Any] = {}
        self.stamps: dict[tuple[str, str], float] = {}

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        stamp = self.stamps.get((section, key))
        if stamp is not None and time.time() - stamp > ttl:
            return None
        return self.entries.get((section, key))

    def set(self, section: str, key: str, value: Any) -> None:
        self.entries[(section, key)] = value
        self.stamps[(section, key)] = time.time()


class FakeClock:
    def __init__(self, value: float = 1_000_000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeRepository:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items

    def load_status(self) -> tuple[dict[str, Any], float]:
        return {"items": self._items}, 100.0


class FakeConfiguration:
    def __init__(self, services: dict[str, Any]) -> None:
        self.services = services

    def private_payload(self) -> dict[str, Any]:
        return {"services": dict(self.services)}


class FakeRetry:
    """dry_run 按脚本回答; 真实提交记录调用。"""

    def __init__(self, outcomes: dict[float, Exception | dict[str, Any]]) -> None:
        self.outcomes = outcomes
        self.submitted: list[tuple[int, float]] = []
        self.probes: list[tuple[int, float, bool]] = []

    def __call__(self, bangumi_id: int, episode: float, *, source_url: str | None = None,
                 source_hash: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        self.probes.append((bangumi_id, float(episode), dry_run))
        outcome = self.outcomes.get(float(episode))
        if isinstance(outcome, Exception):
            raise outcome
        if dry_run:
            return {"ok": True, "dry_run": True, "title": f"测试种子 {episode:g}", "source_type": "rss"}
        self.submitted.append((bangumi_id, float(episode)))
        return {"ok": True, "title": f"测试种子 {episode:g}", "message": "已提交到 qB，等待下载"}


class FakeCoordination:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}
        self.calls = 0

    def reconcile(self, job_type: str, actor: Any, builder: Any) -> int:
        self.calls += 1
        snapshot = {
            job_id: dict(job) for job_id, job in self.store.items()
            if job.get("type") == job_type and str(job.get("owner_id") or "") == actor.user_id
        }
        applied = 0
        for op in builder(snapshot):
            if isinstance(op, InsertOp):
                fields = dict(op.fields)
                if fields["id"] in self.store and str(self.store[fields["id"]].get("status")) in {"queued", "running", "waiting_input"}:
                    continue
                fields.setdefault("created_at", "2026-10-18T00:00:00")
                fields.setdefault("updated_at", "2026-10-18T00:00:00")
                self.store[fields["id"]] = fields
                applied += 1
            elif isinstance(op, UpdateOp):
                job = self.store.get(op.job_id)
                if not isinstance(job, dict):
                    continue
                job.update(dict(op.updates))
                if job.get("status") in {"succeeded", "failed", "canceled"}:
                    job.setdefault("completed_at", "2026-10-18T00:00:00")
                applied += 1
        return applied


class FakeDownloadService:
    """Replacement/Mikan 能力的最小桩: 当前组与其他组各自提供 RSS 条目。"""

    def __init__(
        self,
        *,
        groups: list[dict[str, Any]],
        feeds: dict[int, list[dict[str, Any]]],
        current_group_id: int,
        save_path: str = "/downloads/伪恋/Season 1",
    ) -> None:
        self.groups = groups
        self.feeds = feeds
        self.current_group_id = current_group_id
        self.save_path = save_path
        self.submitted: list[tuple[dict[str, Any], str]] = []
        self.history: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        self.refreshed = 0
        self.rss = SimpleNamespace(feed_items=self._feed_items)

    def _feed_items(self, url: str, force_refresh: bool = False, *, purpose: str = "general") -> list[dict[str, Any]]:
        group_id = next((int(group["id"]) for group in self.groups if group.get("rss_url") == url), 0)
        return list(self.feeds.get(group_id, []))

    def replacement_context(self, bangumi_id: int) -> tuple[dict[str, Any], int, int, dict[str, Any]]:
        return (
            {"id": bangumi_id, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=5000", "save_path": self.save_path},
            5000,
            self.current_group_id,
            {"groups": list(self.groups), "total_episodes": 12},
        )

    def submit_replacement_source(
        self, source: dict[str, Any], save_path: str, dry_run: bool, *, delete_superseded: bool = True
    ) -> dict[str, Any]:
        assert dry_run is False and delete_superseded is False
        self.submitted.append((dict(source), save_path))
        return {
            "episode": source.get("episode"),
            "hash": source.get("hash"),
            "title": source.get("name"),
            "already_in_qb": False,
        }

    def replacement_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        group_id = int(payload.get("subgroup_id") or 0)
        group = next(group for group in self.groups if int(group["id"]) == group_id)
        episodes = payload.get("episodes") or []
        episode = float(episodes[0])
        source = next(
            item for item in self.feeds.get(group_id, [])
            if float(item.get("episode") or 0) == episode and not item.get("is_collection")
        )
        submitted_source = dict(source)
        submitted_source.update({"group_id": group_id, "group_name": group.get("name")})
        self.submitted.append((submitted_source, self.save_path))
        self.history.append((dict(group), [dict(submitted_source)]))
        self.refreshed += 1
        return {
            "ok": True,
            "mode": "append",
            "group": dict(group),
            "episodes": [episode],
            "submitted": [{
                "episode": episode,
                "hash": source.get("hash"),
                "title": source.get("name"),
                "already_in_qb": False,
                "save_path": self.save_path,
            }],
            "message": "已追加 1 集新下载任务（旧任务保持不变）",
        }

    def record_replacement_history(
        self, _ab: dict[str, Any], group: dict[str, Any], submitted: list[dict[str, Any]]
    ) -> None:
        self.history.append((dict(group), list(submitted)))

    def start_background_refresh(self, *, force_refresh: bool = False) -> None:
        self.refreshed += 1


def episode_item(name: str, episode: float, hash_char: str, *, kind: str = "tv") -> dict[str, Any]:
    return {
        "name": name,
        "url": f"https://mikanani.me/Download/20261020/{hash_char * 40}.torrent",
        "hash": hash_char * 40,
        "episode": episode,
        "episode_kind": kind,
        "is_collection": False,
    }


def make_runtime(
    items: list[dict[str, Any]],
    *,
    services: dict[str, Any] | None = None,
    retry: FakeRetry | None = None,
    enqueue_agent=None,
    users: list[dict[str, Any]] | None = None,
    model_available: bool = False,
    clock: FakeClock | None = None,
    today_fn=None,
) -> tuple[Any, FakeRetry, FakeCoordination, FakeCache]:
    cache = FakeCache()
    retry = retry or FakeRetry({})
    coordination = FakeCoordination()
    runtime = SimpleNamespace(
        repository=FakeRepository(items),
        configuration=FakeConfiguration(services or {"auto_backfill_enabled": True}),
        cache=cache,
        downloads=SimpleNamespace(retry=retry),
        jobs=SimpleNamespace(coordination=coordination),
        web_auth=SimpleNamespace(list_users=lambda: users or []),
        research=SimpleNamespace(model=lambda: SimpleNamespace(available=lambda: model_available)),
    )
    scheduler = EpisodeBackfillScheduler(
        runtime,
        clock=clock or FakeClock(),
        today_fn=today_fn or (lambda: dt.date(2026, 10, 18)),
        enqueue_agent=enqueue_agent,
    )
    return scheduler, retry, coordination, cache


def item(bangumi_id: int, title: str, episodes: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"id": bangumi_id, "title": title, "episode_statuses": episodes, **extra}


def ep(number: float, status: str, **extra: Any) -> dict[str, Any]:
    return {"episode": number, "display_episode": f"{number:g}", "status": status, **extra}


def test_auto_refresh_download_switch_alone_enables_scheduler() -> None:
    """「自动刷新下载」默认开: 与「自动补全缺集」任一开启即运行补集调度。"""
    scheduler, _retry, _coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"auto_backfill_enabled": False, "auto_refresh_download": True},
        retry=FakeRetry({2.0: {"ok": True}}),
    )
    assert scheduler.enabled() is True
    both_off, _r, _c, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"auto_backfill_enabled": False, "auto_refresh_download": False},
    )
    assert both_off.enabled() is False
    legacy_on, _r, _c, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"auto_backfill_enabled": True},
    )
    assert legacy_on.enabled() is True
    default_on, _r, _c, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"other_setting": 1},
    )
    assert default_on.enabled() is True, "开关缺省(未写入设置)按默认开处理"


def test_disabled_toggle_short_circuits_without_probes() -> None:
    scheduler, retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"auto_backfill_enabled": False, "auto_refresh_download": False},
        retry=FakeRetry({2.0: {"ok": True}}),
    )
    result = scheduler.run_once()
    assert result == {"status": "disabled"}
    assert retry.probes == []
    assert coordination.store == {}


def test_auto_refresh_default_on_runs_scheduler_without_explicit_backfill_flag() -> None:
    """「自动刷新下载」默认开: 只关 auto_backfill_enabled 时补集仍自动运行。"""
    retry = FakeRetry({2.0: {"ok": True}})
    scheduler, _r, _coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        services={"auto_backfill_enabled": False, "auto_refresh_download": True},
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]


def test_missing_episode_backfills_and_reports_detailed_task_card() -> None:
    retry = FakeRetry({2.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing", official_airdate="2026-10-01")],
              group_name="测试字幕组")],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    # 先 dry_run 探测, 再真实提交; 只走订阅 feed(同字幕组), 不带 url/hash。
    assert retry.probes == [(7, 2.0, True), (7, 2.0, False)]
    assert retry.submitted == [(7, 2.0)]
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    assert job["title"] == "缺集自动补全：《伪恋》第 2 集"
    assert "已从订阅字幕组 RSS 提交下载" in job["message"]
    detail = job["backfill"]
    assert detail["official_airdate"] == "2026-10-01"
    assert detail["group_name"] == "测试字幕组"
    assert [stage["key"] for stage in detail["stages"]] == ["detect", "source", "submit"]
    assert all(stage["status"] == "success" for stage in detail["stages"])
    assert detail["source_title"] == "测试种子 2"


def test_other_downloading_episode_does_not_block_historical_gap() -> None:
    """系列里另有下载中任务时, 历史缺集仍要补; 只有该集自身下载中才不是 missing。"""
    retry = FakeRetry({2.0: {"ok": True}, 3.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing"), ep(3.0, "downloading")])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]
    assert len(coordination.store) == 1


def test_series_with_no_settled_episode_is_still_backfilled() -> None:
    """订阅流程未落地的作品同样缺集, 不能因为「没有已落地集」永久跳过。"""
    retry = FakeRetry({1.0: {"ok": True}, 2.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(8, "新作", [ep(1.0, "missing"), ep(2.0, "missing")])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 2
    assert retry.submitted == [(8, 1.0), (8, 2.0)]
    assert len(coordination.store) == 2


def test_latest_episode_of_airing_series_is_excluded() -> None:
    """放送中番剧只看最新一集: 最新缺失集不补, 更早的缺口照补。"""
    retry = FakeRetry({2.0: {"ok": True}, 4.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "连载番", [
            ep(1.0, "complete"),
            ep(2.0, "missing"),
            ep(3.0, "complete"),
            ep(4.0, "missing"),
            ep(5.0, "upcoming"),
        ])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]
    assert retry.probes == [(7, 2.0, True), (7, 2.0, False)]
    (job,) = coordination.store.values()
    assert job["backfill"]["episode"] == "2"


def test_latest_airing_episode_with_failed_qb_task_is_repaired() -> None:
    """生产回归: 最新已播集 qB 任务 file_open 失败(error 0%)时, 「最新集暂缓」
    必须让位于修复——否则自动补齐永远跳过它, 任务也永远无人重建。"""
    retry = FakeRetry({3.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "连载番", [
            ep(1.0, "complete"),
            ep(2.0, "complete"),
            ep(3.0, "missing", official_airdate="2026-10-17", qb_tasks=[{"state": "error", "progress": 0}]),
            ep(4.0, "upcoming", official_airdate="2026-10-24"),
        ])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 3.0)]
    (job,) = coordination.store.values()
    assert job["backfill"]["episode"] == "3"


def test_latest_airing_episode_with_healthy_qb_task_stays_excluded() -> None:
    """任务未失败时仍不重复提交: 最新集暂缓规则只对停摆任务让路。"""
    retry = FakeRetry({3.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "连载番", [
            ep(1.0, "complete"),
            ep(2.0, "complete"),
            ep(3.0, "missing", qb_tasks=[{"state": "downloading", "progress": 0.4}]),
            ep(4.0, "upcoming"),
        ])],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 0
    assert retry.submitted == []
    assert coordination.store == {}


def test_future_mislabeled_missing_does_not_bypass_airing_latest_exclusion() -> None:
    """未放送集即使被误标 missing, 也不能把「已放送的最新一集」从排除位置挤掉。"""
    retry = FakeRetry({2.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "连载番", [
            ep(1.0, "complete"),
            ep(2.0, "missing", official_airdate="2026-10-17"),
            ep(3.0, "missing", official_airdate="2026-10-25"),
        ], bangumi_tv={"expected_count": 12, "aired_count": 2})],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 0
    assert retry.probes == []
    assert coordination.store == {}


def test_airing_latest_complete_allows_older_gap() -> None:
    """最新一集已落地时, 其他缺集都属于可补范围。"""
    retry = FakeRetry({2.0: {"ok": True}})
    scheduler, _r, _coordination, _cache = make_runtime(
        [item(7, "连载番", [
            ep(1.0, "complete"),
            ep(2.0, "missing"),
            ep(3.0, "complete"),
            ep(4.0, "upcoming"),
        ])],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]


def test_airing_detected_from_bangumi_counts_without_upcoming_rows() -> None:
    retry = FakeRetry({2.0: {"ok": True}, 3.0: {"ok": True}})
    scheduler, _r, _coordination, _cache = make_runtime(
        [item(7, "统计连载", [
            ep(1.0, "complete"),
            ep(2.0, "missing"),
            ep(3.0, "missing"),
        ], bangumi_tv={"expected_count": 12, "aired_count": 3})],
        retry=retry,
    )
    result = scheduler.run_once()
    # 最新已放送第 3 集排除, 第 2 集补齐。
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]


def test_final_episode_within_seven_days_is_excluded() -> None:
    """完结未满 7 天: 最后一话暂缓, 更早的缺口照补。"""
    retry = FakeRetry({2.0: {"ok": True}, 3.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "刚完结", [
            ep(1.0, "complete"),
            ep(2.0, "missing"),
            ep(3.0, "missing", official_airdate="2026-10-14"),
        ])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert retry.submitted == [(7, 2.0)]
    (job,) = coordination.store.values()
    assert job["backfill"]["episode"] == "2"


def test_final_episode_after_seven_day_grace_is_backfilled() -> None:
    retry = FakeRetry({3.0: {"ok": True}})
    scheduler, _r, _coordination, _cache = make_runtime(
        [item(7, "已完结", [
            ep(1.0, "complete"),
            ep(2.0, "complete"),
            ep(3.0, "missing", official_airdate="2026-10-10"),
        ])],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 1
    assert retry.submitted == [(7, 3.0)]


def test_future_airdate_is_not_backfilled() -> None:
    retry = FakeRetry({3.0: {"ok": True}})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "未播集", [
            ep(1.0, "complete"),
            ep(2.0, "complete"),
            ep(3.0, "missing", official_airdate="2026-10-25"),
        ])],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 0
    assert retry.probes == []
    assert coordination.store == {}


def test_feed_without_episode_creates_detailed_notice_card_when_no_agent() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing", official_airdate="2026-10-02")],
              group_name="测试字幕组")],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["notices"] == 1 and result["errors"] == 0
    (job,) = coordination.store.values()
    assert job["type"] == "backfill_notice" and job["status"] == "waiting_input"
    assert job["mikan_bangumi_id"] == 7
    assert job["system_task"] is True
    assert job["title"] == "缺集自动补全：《伪恋》第 2 集"
    assert "下一次" in job["message"] or "后再试" in job["message"]
    detail = job["backfill"]
    assert detail["reason"] == "no_source"
    assert detail["official_airdate"] == "2026-10-02"
    assert detail["group_name"] == "测试字幕组"
    stages = {stage["key"]: stage for stage in detail["stages"]}
    assert stages["source"]["status"] == "failed"
    assert stages["agent"]["status"] == "skipped"
    assert stages["manual"]["status"] == "pending"


def test_unknown_series_notice_when_mikan_matching_missing() -> None:
    retry = FakeRetry({2.0: ValueError("找不到对应 AB 番剧")})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["notices"] == 1
    (job,) = coordination.store.values()
    assert job["backfill"]["reason"] == "missing_on_mikan"
    assert "Mikan" in str(job["message"])


def test_subscription_worded_errors_still_route_notice_not_cooldown() -> None:
    # 去 AB 化后下载链改用「订阅」措辞(e0c11ccf); 标记未同步时这两类错误
    # 会落进通用 error 分支进入 6 小时冷却, 而不是转小寻/通知。
    retry = FakeRetry({2.0: ValueError("找不到对应订阅番剧")})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["notices"] == 1
    (job,) = coordination.store.values()
    assert job["backfill"]["reason"] == "missing_on_mikan"

    retry_no_save = FakeRetry({2.0: ValueError("找不到对应订阅保存路径")})
    scheduler2, _r2, coordination2, _cache2 = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry_no_save,
    )
    result2 = scheduler2.run_once()
    assert result2["notices"] == 1
    (job2,) = coordination2.store.values()
    assert job2["backfill"]["reason"] == "no_source"


def test_agent_branch_uses_hidden_background_run_with_detail() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    handed: list[tuple[dict[str, Any], str, dict[str, Any]]] = []

    def enqueue(owner: dict[str, Any], query: str, **kwargs: Any) -> dict[str, Any]:
        handed.append((owner, query, kwargs))
        return {"ok": True}

    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
        enqueue_agent=enqueue,
        users=[{"id": "u1", "username": "chief", "role": "admin", "enabled": True}],
        model_available=True,
    )
    result = scheduler.run_once()
    assert result["agent_runs"] == 1 and result["notices"] == 0
    assert len(handed) == 1
    owner, query, kwargs = handed[0]
    assert owner["id"] == "u1"
    assert "伪恋" in query and "第 2 集" in query
    # 后台隐藏会话: 不进入用户与小寻的聊天记录。
    assert kwargs["hidden"] is True
    assert kwargs["job_title"] == "缺集自动补全：《伪恋》第 2 集"
    assert kwargs["job_extra"]["backfill"]["reason"] == "no_source"
    assert any(stage["key"] == "agent" and stage["status"] == "running"
               for stage in kwargs["job_extra"]["backfill"]["stages"])
    # 小寻任务本身就是任务页卡片, 不再额外挂等待卡。
    assert coordination.store == {}


def test_agent_enqueue_failure_falls_back_to_notice_with_agent_error() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})

    def enqueue(_owner: dict[str, Any], _query: str, **_kwargs: Any) -> dict[str, Any]:
        raise ValueError("今天的 AI 找番次数已用完，请明天再试")

    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
        enqueue_agent=enqueue,
        users=[{"id": "u1", "username": "chief", "role": "admin", "enabled": True}],
        model_available=True,
    )
    result = scheduler.run_once()
    assert result["agent_runs"] == 0 and result["notices"] == 1
    (job,) = coordination.store.values()
    stages = {stage["key"]: stage for stage in job["backfill"]["stages"]}
    assert stages["agent"]["status"] == "failed"
    assert "次数已用完" in stages["agent"]["detail"]


def test_agent_handoff_resolves_existing_notice_card() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    clock = FakeClock()
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
        clock=clock,
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"
    # 一小时后 AI 可用: 同一张等待卡转为已转交, 不遗留需人工处理的重复卡。
    clock.advance(3601)
    scheduler.runtime.research = SimpleNamespace(model=lambda: SimpleNamespace(available=lambda: True))
    scheduler._enqueue_agent = lambda *_args, **_kwargs: {"ok": True}
    scheduler.runtime.web_auth = SimpleNamespace(
        list_users=lambda: [{"id": "u1", "username": "chief", "role": "admin", "enabled": True}]
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    assert "不会写入聊天记录" in job["message"]


def test_attempts_are_idempotent_across_sweeps() -> None:
    retry = FakeRetry({2.0: {"ok": True}})
    scheduler, _r, _coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    assert scheduler.run_once()["backfilled"] == 1
    assert scheduler.run_once()["backfilled"] == 0
    # 成功提交按 6 小时去重, 本轮回合只提交过一次。
    assert retry.submitted.count((7, 2.0)) == 1


def test_no_source_retries_after_short_cooldown_and_updates_card() -> None:
    """无源不是永久失败: 1 小时后重新探测, 字幕组随后放源即可补上。"""
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    clock = FakeClock()
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
        clock=clock,
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"
    assert job["backfill"]["attempts"] == 1
    probes_after_first = len(retry.probes)
    # 冷却期内不重复探测。
    scheduler.run_once()
    assert len(retry.probes) == probes_after_first
    # 冷却结束后订阅源已有资源 -> 直接补种, 同一张任务卡转成功。
    clock.advance(3601)
    retry.outcomes[2.0] = {"ok": True}
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    assert retry.submitted == [(7, 2.0)]


def test_notice_card_reopens_if_episode_goes_missing_again() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    clock = FakeClock()
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
        clock=clock,
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"
    scheduler.runtime.repository = FakeRepository([item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "complete")])])
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    # 文件被删除/状态回退后再次缺集: 已结束的卡重新打开, 不能静默丢失任务。
    clock.advance(3601)
    scheduler.runtime.repository = FakeRepository([item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])])
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"


def test_error_puts_series_into_cooldown() -> None:
    retry = FakeRetry({2.0: RuntimeError("qB down")})
    scheduler, _r, _coordination, cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    result = scheduler.run_once()
    assert result["errors"] == 1
    assert cache.get("episode_backfill", "cooldown:7", 6 * 3600)
    assert scheduler.run_once()["errors"] == 0


def test_notice_card_auto_resolves_when_episode_no_longer_missing() -> None:
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    scheduler, _r, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"
    # 该集已被用户手动处理(不再缺失) -> 下一轮把卡片自动完成。
    scheduler.runtime.repository = FakeRepository([item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "complete")])])
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"


def test_notice_card_survives_next_sweep_while_still_missing() -> None:
    """已尝试过(冷却内不重试)的缺失集仍要保活等待卡片。"""
    retry = FakeRetry({2.0: ValueError("submitted source does not belong to this bangumi RSS or replacement history")})
    scheduler, retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "missing")])],
        retry=retry,
    )
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input"

    probes_after_first_round = len(retry.probes)
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input", "仍缺失的集, 等待卡片不得被自动完成"
    assert len(retry.probes) == probes_after_first_round

    scheduler.runtime.repository = FakeRepository([item(7, "伪恋", [ep(1.0, "complete"), ep(2.0, "complete")])])
    scheduler.run_once()
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"


def test_series_and_episode_caps_bound_each_sweep() -> None:
    def make_probe(value: float) -> Exception:
        return ValueError("submitted source does not belong to this bangumi RSS or replacement history")

    outcomes = {float(index): make_probe(float(index)) for index in range(1, 6)}
    retry = FakeRetry(outcomes)
    items = [
        item(100 + index, f"作品{index}", [ep(1.0, "complete"), ep(2.0, "missing")])
        for index in range(6)
    ]
    scheduler, _r, coordination, _cache = make_runtime(items, retry=retry)
    result = scheduler.run_once()
    # 每轮最多 3 部作品, 每部 1 个缺失集。
    probed_series = {bangumi_id for bangumi_id, _episode, _dry in retry.probes}
    assert len(probed_series) == 3
    assert result["notices"] == 3
    assert len(coordination.store) == 3


def test_finished_season_without_singles_triggers_whole_season_batch(monkeypatch) -> None:
    """订阅组只有第 1 集时, 完结季的 2-10 集由整季包一次补齐, 已落盘集跳过。"""
    from ab_monitor.services import episode_batch

    monkeypatch.setattr(
        episode_batch, "allocate_engine_ids", lambda repo, count: list(range(9000, 9000 + count))
    )
    info_hash = "b744a16734daa97451eef8c6f8272b4e733f62ad"
    save_path = "/downloads/赛博朋克：边缘行者 2/Season 1"

    class Store:
        def __init__(self) -> None:
            self.rows: list[dict[str, Any]] = []

        def torrent_items(self) -> list[dict[str, Any]]:
            return list(self.rows)

        def upsert_torrent(self, row: dict[str, Any]) -> None:
            self.rows.append(dict(row))

    class Service:
        def __init__(self) -> None:
            self.submitted: list[dict[str, Any]] = []
            self.priorities: list[tuple[str, int, int]] = []
            self.qb_torrents: list[dict[str, Any]] = []
            self.files = [
                {"index": index, "name": f"[NEST] 赛博朋克 [01-10Fin]/Cyberpunk - {index + 1:02d}.mkv"}
                for index in range(10)
            ]
            self.rss = SimpleNamespace(
                feed_items=lambda url, force_refresh=False, purpose=None: [{
                    "name": "[NEST] 赛博朋克：边缘行者 第二季 / Cyberpunk: Edgerunners [01-10Fin] "
                            "[NF WEB-DL 2160p HEVC DDP5.1][简繁日内封]",
                    "url": f"https://mikanani.me/Download/20261023/{info_hash}.torrent",
                    "hash": info_hash,
                    "episode_start": 1,
                    "episode_end": 10,
                }],
                episode_sources=lambda ab, force_refresh=False: [],
            )
            self.qb = SimpleNamespace(
                torrents=lambda: list(self.qb_torrents),
                torrent_files=lambda value: list(self.files),
                set_file_priority=lambda value, index, priority: self.priorities.append((value, index, priority)),
            )

        def ab_bangumi_row(self, bangumi_id: int) -> dict[str, Any]:
            return {"id": bangumi_id, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=4120",
                    "save_path": save_path}

        def retry_or_submit_download(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
            existing = self.prepare_existing_qb_retry(kwargs["info_hash"], kwargs["save_path"])
            return existing, {} if existing.get("reused") else self.add_download_source_to_qb(**kwargs)

        def prepare_existing_qb_retry(self, value: str, path: str) -> dict[str, Any]:
            return {"found": False, "reused": False, "removed": False}

        def add_download_source_to_qb(self, **kwargs: Any) -> dict[str, Any]:
            self.submitted.append(dict(kwargs))
            self.qb_torrents.append({"hash": kwargs["info_hash"], "save_path": kwargs["save_path"],
                                     "state": "downloading"})
            return {"submit_source_type": "torrent"}

        def qb_save_paths_match(self, actual: object, expected: str) -> bool:
            return actual == expected

        def finalize_qb_download(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {}

    retry = FakeRetry({float(n): ValueError(
        "submitted source does not belong to this bangumi RSS or replacement history"
    ) for n in range(2, 11)})
    clock = FakeClock()
    scheduler, _r, coordination, cache = make_runtime(
        [item(40, "赛博朋克：边缘行者 2",
              [ep(1.0, "complete")] + [
                  ep(float(n), "missing", official_airdate="2026-10-10") for n in range(2, 11)
              ],
              raw_title="赛博朋克：边缘行者 2", season=2, save_path=save_path,
              rss={"id": 39}, bangumi_tv={"expected_count": 10, "aired_count": 10})],
        retry=retry,
        clock=clock,
        today_fn=lambda: dt.date(2026, 10, 26),
    )
    service, store = Service(), Store()
    scheduler.runtime.download_service = service
    scheduler.runtime.subscription_store = store
    scheduler.runtime.downloads = SimpleNamespace(retry=retry, qb=service.qb)

    result = scheduler.run_once()
    assert result["backfilled"] == 1
    assert len(service.submitted) == 1
    submitted = service.submitted[0]
    assert submitted["info_hash"] == info_hash
    assert submitted["magnet"] is None
    assert submitted["save_path"] == save_path
    # 已落盘的第 1 集在 qB 任务里设为不下载, 不重复占盘。
    assert service.priorities == [(info_hash, 0, 0)]
    assert sorted(int(row["episode"]) for row in store.rows) == list(range(2, 11))
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    assert "整季包" in job["message"] and "1-10" in job["message"]
    assert job["backfill"]["batch"]["skipped_episodes"] == [1]
    assert cache.get("episode_backfill", "batch:40", 7 * 24 * 3600)["hash"] == info_hash

    # 冷却后重试: 命中已提交的整季包, 不再逐集探测订阅源, 也不再提交。
    clock.advance(6 * 3600 + 1)
    scheduler.run_once()
    assert len(service.submitted) == 1
    assert len(retry.probes) == 1


def test_missing_single_episode_searches_other_mikan_groups_and_appends() -> None:
    """生产事故回归: 订阅组缺 1 集时, 必须去 Mikan 其他字幕组找同一集并追加下载。"""
    retry = FakeRetry({4.0: ValueError(
        "submitted source does not belong to this bangumi RSS or replacement history"
    )})
    scheduler, retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [
            ep(1.0, "complete"), ep(2.0, "complete"), ep(3.0, "complete"),
            ep(4.0, "missing", official_airdate="2026-09-01", display_episode="4.0"),
        ], group_name="测试字幕组")],
        retry=retry,
    )
    service = FakeDownloadService(
        groups=[
            {"id": 11, "name": "测试字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=11"},
            {"id": 12, "name": "其他字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=12"},
        ],
        feeds={
            11: [episode_item("[测试字幕组] 伪恋 - 01 [1080p][简中]", 1, "a")],
            12: [episode_item("[其他字幕组] 伪恋 - 04 [1080p][简中]", 4, "b")],
        },
        current_group_id=11,
    )
    scheduler.runtime.download_service = service

    result = scheduler.run_once()

    assert result["backfilled"] == 1 and result["errors"] == 0
    # 仍先探测当前订阅源; 只在 no_source 后跨组扫描。
    assert retry.probes == [(7, 4.0, True)]
    (submitted, save_path) = service.submitted[0]
    assert submitted["episode"] == 4
    assert submitted["group_id"] == 12
    assert save_path == "/downloads/伪恋/Season 1"
    assert service.history and service.history[0][0]["id"] == 12
    assert service.refreshed == 1
    (job,) = coordination.store.values()
    assert job["status"] == "succeeded"
    assert job["title"] == "缺集自动补全：《伪恋》第 4 集"
    assert job["mikan_bangumi_id"] == 7
    assert "其他字幕组" in job["message"] and "Mikan RSS" in job["message"]
    detail = job["backfill"]
    assert detail["episode_label"] == "4"
    assert detail["source_type"] == "mikan_group"
    assert detail["source_group"] == "其他字幕组"
    assert detail["cross_group"] is True
    stages = {stage["key"]: stage for stage in detail["stages"]}
    assert stages["source"]["status"] == "success" and "其他字幕组" in stages["source"]["detail"]
    assert stages["submit"]["status"] == "success"


def test_missing_single_episode_prefers_current_group_after_feed_refresh() -> None:
    retry = FakeRetry({4.0: ValueError(
        "submitted source does not belong to this bangumi RSS or replacement history"
    )})
    scheduler, _retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [
            ep(1.0, "complete"), ep(2.0, "complete"), ep(3.0, "complete"),
            ep(4.0, "missing", official_airdate="2026-09-01"),
        ], group_name="测试字幕组")],
        retry=retry,
    )
    service = FakeDownloadService(
        groups=[
            {"id": 11, "name": "测试字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=11"},
            {"id": 12, "name": "其他字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=12"},
        ],
        feeds={
            11: [episode_item("[测试字幕组] 伪恋 - 04 [1080p][简中]", 4, "a")],
            12: [episode_item("[其他字幕组] 伪恋 - 04 [1080p][简中]", 4, "b")],
        },
        current_group_id=11,
    )
    scheduler.runtime.download_service = service

    result = scheduler.run_once()

    assert result["backfilled"] == 1
    submitted = service.submitted[0][0]
    assert submitted["group_id"] == 11
    (job,) = coordination.store.values()
    detail = job["backfill"]
    assert detail["cross_group"] is False
    assert detail["source_group"] == "测试字幕组"
    assert "刷新后找到" in job["message"]


def test_single_group_scan_empty_keeps_notice_with_cross_group_reason() -> None:
    retry = FakeRetry({4.0: ValueError(
        "submitted source does not belong to this bangumi RSS or replacement history"
    )})
    scheduler, _retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [
            ep(1.0, "complete"), ep(2.0, "complete"), ep(3.0, "complete"),
            ep(4.0, "missing", official_airdate="2026-09-01"),
        ], group_name="测试字幕组")],
        retry=retry,
    )
    service = FakeDownloadService(
        groups=[
            {"id": 11, "name": "测试字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=11"},
            {"id": 12, "name": "其他字幕组", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=12"},
        ],
        feeds={11: [], 12: []},
        current_group_id=11,
    )
    scheduler.runtime.download_service = service

    result = scheduler.run_once()

    assert result["notices"] == 1 and result["backfilled"] == 0
    (job,) = coordination.store.values()
    assert job["status"] == "waiting_input" and job["type"] == "backfill_notice"
    detail = job["backfill"]
    assert detail["groups_checked"] == 2
    assert "其他字幕组" in detail["reason_text"]
    stages = {stage["key"]: stage for stage in detail["stages"]}
    assert stages["agent"]["status"] == "skipped"
    assert stages["manual"]["status"] == "pending"


def test_notice_card_uses_real_backfill_job_coordination() -> None:
    """生产 runtime.jobs 是 JobCapabilities, 不是裸 coordination; 等待卡必须真的落库。"""
    jobs = build_job_service()
    retry = FakeRetry({4.0: ValueError(
        "submitted source does not belong to this bangumi RSS or replacement history"
    )})
    scheduler, _retry, _coordination, _cache = make_runtime(
        [item(7, "伪恋", [
            ep(1.0, "complete"), ep(2.0, "complete"), ep(3.0, "complete"),
            ep(4.0, "missing", official_airdate="2026-09-01"),
        ])],
        retry=retry,
    )
    scheduler.runtime.jobs = jobs.capabilities()

    assert scheduler.run_once()["notices"] == 1

    rows = read_job_rows(jobs.capabilities().backfill)
    assert len(rows) == 1
    (job,) = rows.values()
    assert job["type"] == "backfill_notice"
    assert job["status"] == "waiting_input"
    assert job["mikan_bangumi_id"] == 7


def test_sp_missing_rows_do_not_enter_tv_backfill() -> None:
    """SP1 与 TV1 共用数字集号: 补种链不能把特别篇当正片搜索/下载。"""
    retry = FakeRetry({1.0: {"ok": True}})
    scheduler, retry, coordination, _cache = make_runtime(
        [item(7, "伪恋", [
            ep(1.0, "complete"),
            ep(2.0, "complete"),
            {"episode": 1.0, "episode_kind": "sp", "display_episode": "SP1",
             "status": "missing", "official_airdate": "2026-09-01"},
            ep(3.0, "complete"),
        ])],
        retry=retry,
    )

    result = scheduler.run_once()

    assert result["backfilled"] == 0 and result["notices"] == 0
    assert retry.probes == []
    assert coordination.store == {}


def test_episode_label_normalizes_float_display() -> None:
    assert episode_label(4.0, "4.0") == "4"
    assert episode_label(4.5, "4.50") == "4.5"
    assert episode_label(4, None) == "4"
    assert episode_label(4.0, "SP1") == "SP1"


def test_backfill_notice_key_format() -> None:
    assert backfill_notice_key(7, "2") == "7-2"
    assert backfill_notice_key(7, "10.5") == "7-10.5"


def test_worker_registers_backfill_scheduler() -> None:
    from ab_monitor.worker import Worker

    worker = Worker.__new__(Worker)
    worker.last_backfill_schedule = 0.0
    worker.owner = "worker-test"
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda *_: False, release_lease=lambda *_: None),
        refresh_proxy=lambda: None,
    )
    # 拿不到租约时必须静默返回; 循环注册表必须包含新调度器。
    worker.schedule_episode_backfill()
    names = [spec.name for spec in worker._build_periodic_specs()]
    assert "episode_backfill" in names
    assert "episode_backfill" not in [name for name, _op in Worker.CYCLE_PHASES]
