"""worker 生命周期: 心跳反映调度器存活、刷新总时限+陈旧回退、阶段/队列等待暴露。"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace
from typing import Any

from ab_monitor.integrations.capabilities import LegacyStatusRefreshAdapter
from ab_monitor.worker import Worker

ROOT = None


def _meta_store():
    data: dict[str, str] = {}

    class Store:
        def set_meta(self, key: str, value: str) -> None:
            data[key] = value

        def get_meta(self, key: str) -> str:
            return data.get(key, "")

    return Store, data


def _worker_for_refresh(monkey_like: dict[str, Any], *, deadline: float = 0.2) -> Worker:
    """裸 Worker: 只装配 refresh_status 需要的部件。"""
    Store, data = _meta_store()
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=2)
    worker.stop_event = threading.Event()
    worker.job_handlers = None
    worker.job_dispatcher = None
    worker._refresh_thread = None
    worker._refresh_started_at = 0.0
    worker._phase_name = "refresh"
    worker._phase_started_at = time.time()
    worker.last_queue_stats = {}
    worker.REFRESH_DEADLINE_SECONDS = deadline
    worker.last_refresh = 0.0
    monitor = SimpleNamespace(
        status_lock=threading.Lock(),
        refreshing=False,
        refresh_started_at="",
        last_refresh_error=None,
        _refresh_worker=monkey_like.get("_refresh_worker", lambda force: None),
    )
    def begin_refresh() -> None:
        with monitor.status_lock:
            monitor.refreshing = True
            monitor.refresh_started_at = "2026-09-30T00:00:00+08:00"

    worker.owner = "test-worker"
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda _k, _o, _s: True, set_meta=Store().set_meta, get_meta=Store().get_meta),
        legacy=SimpleNamespace(now_iso=lambda: "2026-09-30T00:00:00+08:00"),
        settings=SimpleNamespace(refresh_interval_seconds=10),
        monitor=monitor,
        maintenance=SimpleNamespace(refresh=LegacyStatusRefreshAdapter(
            lambda: 10, begin_refresh, lambda: monitor._refresh_worker(False), lambda: monitor.last_refresh_error)),
    )
    worker._meta_data = data  # type: ignore[attr-defined]
    return worker


def test_refresh_timeout_records_degradation_and_serves_stale() -> None:
    """外部站点卡住: 刷新超过总时限后弃权——记 refresh_state 超时、
    不阻塞调用方(陈旧快照继续服务), 遗留线程退出前不启动新一轮。"""
    release = threading.Event()
    started = threading.Event()

    def stuck_refresh(force: bool) -> None:
        started.set()
        release.wait(30)

    worker = _worker_for_refresh({"_refresh_worker": stuck_refresh}, deadline=0.2)
    worker.refresh_status()
    assert started.wait(1)
    assert "refresh_state" not in worker._meta_data
    time.sleep(0.21)
    worker.refresh_status()
    # Nonblocking start and a later control tick collect the deadline result.
    record = json.loads(worker._meta_data["refresh_state"])
    assert record["timed_out"] is True
    assert record["ok"] is False
    # 遗留线程仍在跑: 不启动新一轮(无第二次 set_meta 变化)。
    first = worker._meta_data["refresh_state"]
    worker.refresh_status()
    assert worker._meta_data["refresh_state"] == first
    release.set()
    worker._refresh_thread.join(timeout=5)


def test_refresh_success_records_ok() -> None:
    worker = _worker_for_refresh({"_refresh_worker": lambda force: None}, deadline=5.0)
    worker.refresh_status()
    worker._refresh_thread.join(1)
    worker.refresh_status()
    record = json.loads(worker._meta_data["refresh_state"])
    assert record["ok"] is True and record["timed_out"] is False


def test_refresh_failure_records_error() -> None:
    def failing(force: bool) -> None:
        # 与真实 _refresh_worker 契约一致: 自捕异常并写 last_refresh_error。
        try:
            raise RuntimeError("boom")
        except Exception as exc:
            worker.runtime.monitor.last_refresh_error = f"{type(exc).__name__}: {exc}"

    worker = _worker_for_refresh({"_refresh_worker": failing}, deadline=5.0)
    worker.refresh_status()
    worker._refresh_thread.join(1)
    worker.refresh_status()
    record = json.loads(worker._meta_data["refresh_state"])
    assert record["ok"] is False
    assert "RuntimeError" in record.get("error", "")
    assert "boom" not in record.get("error", "")


def test_heartbeat_stops_when_scheduler_stuck_and_exposes_phase() -> None:
    """心跳语义: 调度循环阶段推进正常时按节拍写; 阶段停滞超阈值则停写
    (心跳过期=调度器真卡死), 阶段名与队列等待写 worker_state。"""
    Store, data = _meta_store()
    worker = Worker.__new__(Worker)
    worker.stop_event = threading.Event()
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(set_meta=Store().set_meta, get_meta=Store().get_meta),
    )
    worker._phase_name = "jobs"
    worker._phase_started_at = time.time()
    worker.last_queue_stats = {"queued": 3, "oldest_wait_seconds": 42.0}
    worker.HEARTBEAT_INTERVAL_SECONDS = 0.05
    worker.PHASE_STUCK_SECONDS = 300

    heartbeat = threading.Thread(target=worker._heartbeat_loop, daemon=True)
    heartbeat.start()
    deadline = time.time() + 1.0
    while time.time() < deadline and "worker_heartbeat" not in data:
        time.sleep(0.02)
    assert "worker_heartbeat" in data, "正常阶段必须按节拍写心跳"
    state = json.loads(data["worker_state"])
    assert state["phase"] == "jobs"
    assert state["queue"] == {"queued": 3, "oldest_wait_seconds": 42.0}

    # 阶段停滞: 心跳停写(时间戳不再前进)。
    worker._phase_started_at = time.time() - 600
    heartbeat.join(timeout=2)
    stale_at = data.get("worker_heartbeat")
    assert stale_at is not None
    time.sleep(0.2)
    assert data.get("worker_heartbeat") == stale_at
    worker.stop_event.set()
    heartbeat.join(timeout=2)
