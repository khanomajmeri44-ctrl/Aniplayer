"""jobs_payload read path must not write the jobs store (tasks page latency)."""
import threading
import time

from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.repositories.state import StateRepository

import ab_bangumi_monitor as core


def make_monitor(tmp_path) -> core.Monitor:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.job_lock = threading.RLock()
    monitor.state_repository = repo
    monitor.cache = SqliteCacheAdapter(repo)
    monitor._build_background_job_service()
    monitor._jobs_cleanup_scheduled = False
    # 生产 ModernMonitor 从不注入 auth 属性(FastAPI 栈走 role 回退),
    # 这里必须保持属性缺失, 不能画蛇添足设 None——否则测不出
    # job_action_payload 直接 self.auth 的 AttributeError(生产实锤)。
    monitor.__dict__.pop("auth", None)
    return monitor


def iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))


def seed(monitor: core.Monitor, jobs: dict) -> None:
    monitor.cache.set("background_jobs", "items", jobs)


def stored_ids(monitor: core.Monitor) -> set:
    entry = monitor.state_repository.get_cache_entry("background_jobs", "items")
    value = entry.get("value") if entry else {}
    return set(value.keys()) if isinstance(value, dict) else set()


def wait_until(predicate, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


USER = {"id": "u1", "role": "user"}


def test_jobs_payload_read_does_not_write_store(monkeypatch, tmp_path):
    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "job-run": {"id": "job-run", "type": "download", "status": "running", "percent": 40,
                    "title": "t", "owner_id": "u1", "created_at": iso(now), "updated_at": iso(now)},
        "job-done": {"id": "job-done", "type": "download", "status": "succeeded", "percent": 100,
                     "title": "t", "owner_id": "u1", "created_at": iso(now - 60),
                     "updated_at": iso(now - 30), "completed_at": iso(now - 30)},
    })
    calls = []
    gate = threading.Event()

    original = monitor._background_job_store.replace_all

    def spy(jobs):
        gate.wait(5)
        calls.append("save")
        return original(jobs)

    monkeypatch.setattr(monitor._background_job_store, "replace_all", spy)

    payload = monitor.jobs_payload(USER)

    assert payload["ok"] is True
    assert [job["id"] for job in payload["jobs"]] == ["job-run", "job-done"]
    assert payload["active_count"] == 1
    assert calls == []
    assert monitor._jobs_cleanup_scheduled is False
    gate.set()


def test_jobs_payload_filters_expired_then_persists_async_single_flight(monkeypatch, tmp_path):
    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "job-run": {"id": "job-run", "type": "download", "status": "running", "percent": 40,
                    "title": "t", "owner_id": "u1", "created_at": iso(now), "updated_at": iso(now)},
        "job-old": {"id": "job-old", "type": "download", "status": "succeeded", "percent": 100,
                    "title": "t", "owner_id": "u1", "created_at": iso(now - 3 * 24 * 3600),
                    "updated_at": iso(now - 2 * 24 * 3600), "completed_at": iso(now - 2 * 24 * 3600)},
    })
    calls = []
    gate = threading.Event()
    orig = monitor._background_job_store.replace_all

    def spy(jobs):
        gate.wait(5)
        calls.append("save")
        return orig(jobs)

    monkeypatch.setattr(monitor._background_job_store, "replace_all", spy)

    payload = monitor.jobs_payload(USER)

    assert [job["id"] for job in payload["jobs"]] == ["job-run"]
    assert calls == []
    assert "job-old" in stored_ids(monitor)

    gate.set()
    assert wait_until(lambda: "job-old" not in stored_ids(monitor))
    assert wait_until(lambda: monitor._jobs_cleanup_scheduled is False)
    assert calls == ["save"]

    # A follow-up read over an already-clean store triggers no further writes.
    monitor.jobs_payload(USER)
    time.sleep(0.2)
    assert len(calls) == 1


def test_job_delete_action_still_persists_synchronously(tmp_path):
    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "job-done": {"id": "job-done", "type": "download", "status": "succeeded", "percent": 100,
                     "title": "t", "owner_id": "u1", "created_at": iso(now - 60),
                     "updated_at": iso(now - 30), "completed_at": iso(now - 30)},
    })

    result = monitor.job_action_payload({"job_id": "job-done", "action": "delete"}, USER)

    assert result["ok"] is True and result["deleted"] is True
    assert "job-done" not in stored_ids(monitor)


def test_admin_can_delete_failed_system_tasks(tmp_path):
    """生产实锤: 定时媒体扫描是 system_task(owner_id="system"), 列表对
    管理员可见但操作端没有豁免——失败系统任务任何人都删不掉。回归契约:
    管理员可删/可取消系统任务; 非属主普通用户仍被拒。"""
    import pytest

    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "media-sys": {"id": "media-sys", "type": "media_scan", "status": "failed", "percent": 100,
                      "title": "增量扫描媒体目录", "owner_id": "system", "system_task": True,
                      "created_at": iso(now - 3600), "updated_at": iso(now - 60),
                      "completed_at": iso(now - 60)},
        "media-other": {"id": "media-other", "type": "agent_download", "status": "failed", "percent": 100,
                        "title": "他人任务", "owner_id": "someone-else",
                        "created_at": iso(now - 3600), "updated_at": iso(now - 60),
                        "completed_at": iso(now - 60)},
    })
    admin = {"id": "u-admin", "role": "admin"}
    normal = {"id": "u2", "role": "user"}

    # 非属主普通用户: 仍然拒绝
    with pytest.raises(ValueError, match="任务不存在或无权操作"):
        monitor.job_action_payload({"job_id": "media-sys", "action": "delete"}, normal)

    # 管理员删除系统任务: 成功
    result = monitor.job_action_payload({"job_id": "media-sys", "action": "delete"}, admin)
    assert result["ok"] is True and result["deleted"] is True
    assert "media-sys" not in stored_ids(monitor)

    # 管理员删除非系统任务的他人任务: 仍拒绝(列表里根本看不到)
    with pytest.raises(ValueError, match="任务不存在或无权操作"):
        monitor.job_action_payload({"job_id": "media-other", "action": "delete"}, admin)


def test_admin_can_cancel_queued_system_task(tmp_path):
    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "media-q": {"id": "media-q", "type": "media_scan", "status": "queued", "percent": 2,
                    "title": "增量扫描媒体目录", "owner_id": "system", "system_task": True,
                    "created_at": iso(now - 30), "updated_at": iso(now - 30)},
    })
    admin = {"id": "u-admin", "role": "admin"}
    result = monitor.job_action_payload({"job_id": "media-q", "action": "cancel"}, admin)
    assert result["ok"] is True
    stored = monitor.state_repository.get_cache_entry("background_jobs", "items")["value"]
    assert stored["media-q"]["status"] == "canceled"


def test_job_action_accepts_injected_auth_object(tmp_path):
    """legacy 裸服务器形态: monitor 注入 auth 对象, is_admin 走 auth 判定
    (role 不是 admin 但 auth 认定的用户也要能操作系统任务)。"""
    import pytest

    monitor = make_monitor(tmp_path)
    now = time.time()
    seed(monitor, {
        "media-sys-a": {"id": "media-sys-a", "type": "media_scan", "status": "failed", "percent": 100,
                        "title": "增量扫描媒体目录", "owner_id": "system", "system_task": True,
                        "created_at": iso(now - 60), "updated_at": iso(now - 60),
                        "completed_at": iso(now - 60)},
        "media-sys-b": {"id": "media-sys-b", "type": "media_scan", "status": "failed", "percent": 100,
                        "title": "增量扫描媒体目录", "owner_id": "system", "system_task": True,
                        "created_at": iso(now - 60), "updated_at": iso(now - 60),
                        "completed_at": iso(now - 60)},
    })

    class FakeAuth:
        def is_admin(self, user: dict) -> bool:
            return bool(user.get("permissions"))

    monitor.auth = FakeAuth()

    result = monitor.job_action_payload(
        {"job_id": "media-sys-a", "action": "delete"}, {"id": "u3", "role": "user", "permissions": ["x"]}
    )
    assert result["ok"] is True and result["deleted"] is True

    with pytest.raises(ValueError, match="任务不存在或无权操作"):
        monitor.job_action_payload({"job_id": "media-sys-b", "action": "delete"}, {"id": "u4", "role": "user"})


def test_downloads_active_aggregates_downloading_and_waiting(tmp_path):
    """任务页下载概览: downloading 集按 qb_tasks join 实时种子聚合;
    waiting(speed=0 且非活跃 state)与 downloading 分组; qb 不可用时回落
    快照内缓存进度, 不抛错。"""
    from types import SimpleNamespace

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.state_repository = repo
    monitor.qb = SimpleNamespace(torrents=lambda: [
        {"hash": "h1", "state": "downloading", "dlspeed": 2_000_000, "progress": 0.5,
         "size": 700_000_000, "completed": 350_000_000},
        {"hash": "h2", "state": "queuedDL", "dlspeed": 0, "progress": 0.0,
         "size": 400_000_000, "completed": 0},
    ])
    repo.save_status({
        "items": [
            {"id": 7, "title": "番剧A", "episode_statuses": [
                {"episode": 2, "status": "downloading",
                 "qb_tasks": [{"hash": "h1", "size": 700_000_000, "completed": 350_000_000}]},
            ]},
            {"id": 8, "title": "番剧B", "episode_statuses": [
                {"episode": 1, "status": "downloading",
                 "qb_tasks": [{"hash": "h2", "size": 400_000_000, "completed": 0}]},
            ]},
        ]
    }, time.time())

    from ab_monitor.main import _downloads_active_rows

    rows = _downloads_active_rows(
        SimpleNamespace(torrents=monitor.qb.torrents, aggregate=core.aggregate_qb_progress), repo, None,
    )
    downloading = [row for row in rows if not row["waiting"]]
    waiting = [row for row in rows if row["waiting"]]
    assert [row["title"] for row in downloading] == ["番剧A"]
    assert downloading[0]["progress"]["download_speed"] == 2_000_000
    assert [row["title"] for row in waiting] == ["番剧B"]


def test_downloads_active_overview_caches_live_qb_reads(monkeypatch) -> None:
    """任务页弹窗轮询: 3 秒内复用同一份聚合结果, 不重复打 qB。"""
    from types import SimpleNamespace

    from ab_monitor import main

    calls: list[int] = []
    monkeypatch.setattr(main, "_downloads_active_rows", lambda *args: calls.append(1) or [{"title": "x"}])
    main._downloads_active_cache.update({"at": 0.0, "rows": None})
    rt = SimpleNamespace(download_status=None, repository=None, media_library=None)
    first = main._downloads_active_cached(rt)
    second = main._downloads_active_cached(rt)
    assert first == second == [{"title": "x"}]
    assert len(calls) == 1
