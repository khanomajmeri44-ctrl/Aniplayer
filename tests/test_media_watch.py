"""文件变化自动增量扫描(auto_scan_on_change, 默认开)回归.

- 状态机: 首见建基线不为存量触发 / 无变化不触发 / 变化安定(连续两次一致)才触发 /
  变化中(两次不一致)不触发 / 触发后基线前移不重复 / 冷却期内跳过 /
  开关关闭或停用根忽略 / 根删除清理状态 / 指纹失败(None)跳过且不崩.
- 集成: 真实临时目录 + listing_fingerprint —— 新增/删除/下载中(mtime 持续变)行为.
- 持久化: 列默认 True、逐根独立、旧库加列迁移默认 1.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import MediaLibraryService
from ab_monitor.services.media_watch import MediaChangeWatcher, listing_fingerprint, media_watch_scope


def make_watcher(roots, *, clock=None, cooldown=120.0, fingerprint=None, active_writers=None, repeat_backoff=1800.0):
    triggered: list[list[int]] = []
    watcher = MediaChangeWatcher(
        lambda: roots,
        lambda ids, _observation: triggered.append(list(ids)) or SimpleNamespace(ok=True),
        poll_seconds=0.01,
        cooldown_seconds=cooldown,
        repeat_backoff_seconds=repeat_backoff,
        active_writers=active_writers,
        clock=clock,
        fingerprint=fingerprint,
    )
    return watcher, triggered


def root_row(root_id=1, enabled=True, auto=True, path="/media/x", depth=5):
    return {"id": root_id, "enabled": enabled, "auto_scan_on_change": auto, "host_path": path, "recursive_depth": depth, "ignore_patterns": []}


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now


def test_first_sighting_seeds_baseline_without_triggering():
    watcher, triggered = make_watcher([root_row()], fingerprint=lambda *a, **k: "A")
    assert watcher.poll_once() == []
    assert triggered == []
    assert watcher.watch_state(1) == ("A", "A", 0.0)


def test_worker_detects_files_added_while_it_was_stopped(tmp_path, monkeypatch):
    from ab_monitor.worker import Worker
    from test_metadata_callers import config_for

    media = tmp_path / "library"
    show = media / "Watch Fixture"
    show.mkdir(parents=True)
    (show / "EP01.mp4").write_bytes(b"original")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    monkeypatch.setattr(Worker, "_qb_active_writer_roots", lambda _: set())
    monkeypatch.setattr(MediaLibraryService, "scrape_item", lambda *args, **kwargs: {})
    config = config_for(tmp_path / "runtime")
    config.ensure_directories()
    first = Worker(config)
    try:
        library = first.runtime.media_library
        assert library is not None
        [root] = library.repository.list_roots(enabled_only=True)
        root_id = root["id"]
        library.scan_root(root_id)
        assert "scan_listing_fingerprint" not in library.repository.get_root(root_id)
        [internal] = library.repository.list_roots(enabled_only=True, include_scan_baseline=True)
        assert internal["scan_listing_fingerprint"] == listing_fingerprint(str(media))
        assert first.media_watcher.poll_once() == []
    finally:
        first.runtime.close()

    (show / "EP02.mp4").write_bytes(b"added while stopped")
    restarted = Worker(config)
    try:
        library = restarted.runtime.media_library
        assert library is not None
        restarted.media_watcher._clock = FakeClock()
        assert restarted.media_watcher.poll_once() == []
        assert restarted.media_watcher.poll_once() == [root_id]
        [queued] = library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        media.rename(tmp_path / "disconnected")
        assert not library.run_scan_job(queued["id"])
        (tmp_path / "disconnected").rename(media)
        restarted.retry_media_fetch_scans()
        [retry] = library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        assert retry["root_ids"] == [root_id] and retry["id"] != queued["id"]
        assert library.run_scan_job(retry["id"])
        [item] = library.repository.list_items()
        assert {row["filename"] for row in library.repository.files_for_item(item["id"])} == {"EP01.mp4", "EP02.mp4"}
        restarted.last_fetch_scan_retry = -60.0
        restarted.retry_media_fetch_scans()
        assert restarted.media_watcher.poll_once() == []
        assert not library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
    finally:
        restarted.runtime.close()


def test_worker_rescans_when_an_empty_submount_returns_after_restart(tmp_path, monkeypatch):
    from ab_monitor.worker import Worker
    from test_metadata_callers import config_for

    media = (tmp_path / "library").resolve()
    share = media / "Library Share"
    share.mkdir(parents=True)
    video = share / "EP01.mp4"
    video.write_bytes(b"old media")
    top = {"path": str(media), "filesystem": "ext4", "source": "fixture-root"}
    child = {"path": str(share), "filesystem": "nfs", "source": "fixture:/library"}
    mounts = [top, child]
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    monkeypatch.setattr(Worker, "_qb_active_writer_roots", lambda _: set())
    monkeypatch.setattr(MediaLibraryService, "scrape_item", lambda *args, **kwargs: {})
    monkeypatch.setattr(MediaLibraryService, "scan_mounts", lambda _: mounts.copy())
    config = config_for(tmp_path / "runtime")
    config.ensure_directories()
    first = Worker(config)
    try:
        library = first.runtime.media_library
        assert library is not None
        [root] = library.repository.list_roots(enabled_only=True)
        root_id = root["id"]
        library.repository.patch_root(root_id, {"scan_interval_seconds": 0})
        library.scan_root(root_id)
        assert "scan_submounts" not in library.repository.get_root(root_id)
        assert first.media_watcher.poll_once() == []

        video.rename(tmp_path / "detached-video")
        mounts.remove(child)
        library.scan_root(root_id)
        assert library.repository.get_root(root_id)["last_error"]
    finally:
        first.runtime.close()

    mounts.append(child)  # The genuine mount is online again but no longer contains the episode.
    restarted = Worker(config)
    try:
        library = restarted.runtime.media_library
        assert library is not None
        restarted.media_watcher._clock = FakeClock()
        assert restarted.media_watcher.poll_once() == []
        assert restarted.media_watcher.poll_once() == [root_id]
        [queued] = library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        assert library.run_scan_job(queued["id"])
        assert not library.repository.get_root(root_id)["last_error"]
        [item] = library.repository.list_items()
        assert library.repository.files_for_item(item["id"])[0]["missing_scans"] == 1
    finally:
        restarted.runtime.close()


def test_root_rebind_starts_from_the_new_directory_without_old_cooldown():
    root = {**root_row(), "last_scan_at": 100.0, "scan_listing_fingerprint": "original"}
    clock = FakeClock()
    fp = {"value": "original"}
    watcher, triggered = make_watcher([root], clock=clock, fingerprint=lambda *a, **k: fp["value"])
    assert watcher.poll_once() == []
    fp["value"] = "changed"
    assert watcher.poll_once() == []
    assert watcher.poll_once() == [1]

    root.update(host_path="/media/new", scan_listing_fingerprint="")
    clock.now += 1
    fp["value"] = "new binding"
    assert watcher.poll_once() == []
    assert watcher.poll_once() == [1]
    assert triggered == [[1], [1]]


def test_worker_does_not_rediscover_a_cancelled_watch_event_after_restart(tmp_path, monkeypatch):
    from ab_monitor.jobs import JobActor
    from ab_monitor.worker import Worker
    from test_metadata_callers import config_for

    media = tmp_path / "library"
    media.mkdir()
    (media / "EP01.mp4").write_bytes(b"indexed")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    monkeypatch.setattr(Worker, "_qb_active_writer_roots", lambda _: set())
    monkeypatch.setattr(MediaLibraryService, "scrape_item", lambda *args, **kwargs: {})
    config = config_for(tmp_path / "runtime")
    config.ensure_directories()
    worker = Worker(config)
    try:
        library = worker.runtime.media_library
        assert library is not None
        [root] = library.repository.list_roots(enabled_only=True)
        root_id = root["id"]
        library.scan_root(root_id)
        assert worker.media_watcher.poll_once() == []
        (media / "EP02.mp4").write_bytes(b"cancel this scan")
        assert worker.media_watcher.poll_once() == []
        assert worker.media_watcher.poll_once() == [root_id]
        [job] = library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        actor = JobActor.system()
        control = worker.runtime.jobs.web.control
        assert control.job_action({"job_id": job["id"], "action": "cancel"}, actor)["ok"]
        assert control.job_action({"job_id": job["id"], "action": "delete"}, actor)["deleted"]
        worker.retry_media_fetch_scans()
    finally:
        worker.runtime.close()

    restarted = Worker(config)
    try:
        assert restarted.media_watcher.poll_once() == []
        assert restarted.media_watcher.poll_once() == []
        (media / "EP03.mp4").write_bytes(b"new change after cancellation")
        assert restarted.media_watcher.poll_once() == []
        assert restarted.media_watcher.poll_once() == [root_id]
    finally:
        restarted.runtime.close()


def test_existing_index_without_a_baseline_gets_one_incremental_pass():
    root = {**root_row(), "last_scan_at": 100.0}
    watcher, triggered = make_watcher([root], fingerprint=lambda *a, **k: "snapshot")
    assert watcher.poll_once() == []
    assert watcher.poll_once() == [1]
    root["scan_listing_fingerprint"] = "snapshot"
    assert watcher.poll_once() == []
    assert triggered == [[1]]


def test_previous_watch_observation_cannot_suppress_a_new_root_binding():
    root = {**root_row(), "last_scan_at": 100.0}
    previous_scope = media_watch_scope(root)
    root.update(host_path="/media/replacement", watch_observation={
        "scope": previous_scope, "fingerprint": "same listing", "indexed_at": 100.0,
    })
    watcher, triggered = make_watcher([root], fingerprint=lambda *a, **k: "same listing")
    assert watcher.poll_once() == []
    assert watcher.poll_once() == [1]
    assert triggered == [[1]]


def test_stable_change_triggers_once_then_advances_baseline():
    clock = FakeClock()
    fp = {"value": "A"}
    watcher, triggered = make_watcher([root_row()], clock=clock, fingerprint=lambda *a, **k: fp["value"])
    watcher.poll_once()  # baseline A
    fp["value"] = "B"
    assert watcher.poll_once() == []  # 第一次见到 B: 记录不触发(防抖)
    assert watcher.poll_once() == [1]  # 第二次仍为 B: 安定, 触发
    assert triggered == [[1]]
    clock.now += 10
    assert watcher.poll_once() == []  # 基线已前移到 B, 不再触发
    fp["value"] = "C"
    clock.now += 1000  # 离开冷却
    watcher.poll_once()
    assert watcher.poll_once() == [1]  # 新变更同样走 安定→触发


def test_unstable_change_never_triggers():
    fp = {"n": 0}

    def churn(*a, **k):
        fp["n"] += 1
        return f"changing-{fp['n']}"

    watcher, triggered = make_watcher([root_row()], fingerprint=churn)
    watcher.poll_once()  # baseline = changing-1
    for _ in range(5):
        assert watcher.poll_once() == []
    assert triggered == [], "指纹持续变化(如下载写入中)绝不触发"


def test_cooldown_blocks_immediate_retrigger():
    clock = FakeClock()
    fp = {"value": "A"}
    watcher, triggered = make_watcher([root_row()], clock=clock, fingerprint=lambda *a, **k: fp["value"])
    watcher.poll_once()
    fp["value"] = "B"
    watcher.poll_once()
    assert watcher.poll_once() == [1]
    fp["value"] = "C"
    clock.now += 10  # 仍在退避冷却(连续第 2 次需 240s)
    watcher.poll_once()
    watcher.poll_once()
    assert triggered == [[1]], "冷却期内不重复触发"
    clock.now += 240
    assert watcher.poll_once() == [1], "冷却过后恢复触发"


def test_disabled_or_opted_out_roots_are_ignored_and_state_cleaned():
    watcher, _triggered = make_watcher(
        [root_row(1, enabled=False), root_row(2, auto=False), root_row(3, enabled=True)],
        fingerprint=lambda *a, **k: "A",
    )
    assert watcher.poll_once() == []
    # 根 1/2 不建状态; 根 3 建基线
    assert watcher.watch_state(1) is None and watcher.watch_state(2) is None
    assert watcher.watch_state(3) == ("A", "A", 0.0)
    # 列表里消失(删除/停用)的根状态被清理
    watcher._list_roots = lambda: []  # type: ignore[method-assign]
    watcher.poll_once()
    assert watcher.watch_state(3) is None


def test_fingerprint_failure_is_skipped_silently():
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        return None

    watcher, triggered = make_watcher([root_row()], fingerprint=flaky)
    assert watcher.poll_once() == [] and triggered == []
    assert watcher.watch_state(1) is None, "指纹失败不建状态, 下轮重试"
    # list_roots 抛错也不崩
    watcher._list_roots = lambda: (_ for _ in ()).throw(RuntimeError("db down"))  # type: ignore[method-assign]
    assert watcher.poll_once() == []


def test_enqueue_failure_does_not_crash_or_consume_state():
    clock = FakeClock()
    fp = {"value": "A"}

    def failing_enqueue(ids, _observation):
        raise RuntimeError("queue down")

    watcher = MediaChangeWatcher(
        lambda: [root_row()], failing_enqueue, poll_seconds=0.01, cooldown_seconds=120.0, clock=clock,
        fingerprint=lambda *a, **k: fp["value"],
    )
    watcher.poll_once()
    fp["value"] = "B"
    watcher.poll_once()
    assert watcher.poll_once() == []  # 触发路径抛错被吞
    state = watcher.watch_state(1)
    assert state is not None and state[1] == "B", "基线保持 A(未消费), 恢复后可重试"


# ---------------------------------------------------------- 真实目录集成

def test_active_qb_writers_suppress_without_consuming_baseline():
    """qB 仍在写此根: 静默且基线不动; 写入停止后安定变更照常触发。"""
    clock = FakeClock()
    fp = {"value": "A"}
    writers = {"active": True}
    watcher, triggered = make_watcher(
        [root_row()], clock=clock, fingerprint=lambda *a, **k: fp["value"],
        active_writers=lambda: {1} if writers["active"] else set(),
    )
    watcher.poll_once()  # baseline A
    fp["value"] = "B"
    for _ in range(5):
        assert watcher.poll_once() == [], "qB 写入期间绝不触发"
    state = watcher.watch_state(1)
    assert state is not None and state[0] == "A", "抑制不前移基线"
    assert triggered == []
    writers["active"] = False  # 下载停下/完成
    # 抑制期间 last_poll 已是安定指纹: 解除后第一个轮询即触发, 无需再等两拍。
    assert watcher.poll_once() == [1], "写入停止后照常触发"


def test_active_writers_probe_failure_fails_open():
    clock = FakeClock()
    fp = {"value": "A"}

    def broken_probe():
        raise RuntimeError("qb down")

    watcher, _triggered = make_watcher(
        [root_row()], clock=clock, fingerprint=lambda *a, **k: fp["value"],
        active_writers=broken_probe,
    )
    watcher.poll_once()
    fp["value"] = "B"
    watcher.poll_once()
    assert watcher.poll_once() == [1], "探针失败按无写入者处理, 不吞触发"


def test_repeat_triggers_escalate_backoff_and_reset_on_quiet():
    clock = FakeClock()
    fp = {"value": "A"}
    watcher, triggered = make_watcher(
        [root_row()], clock=clock, cooldown=120.0, fingerprint=lambda *a, **k: fp["value"],
    )
    watcher.poll_once()  # baseline A
    fp["value"] = "B"
    watcher.poll_once()
    assert watcher.poll_once() == [1]  # 第 1 次: 冷却 120
    fp["value"] = "C"
    clock.now += 130  # 第 2 次连续触发冷却 240: 130 < 240 不触发
    watcher.poll_once()
    assert watcher.poll_once() == []
    clock.now += 120  # 250 >= 240
    assert watcher.poll_once() == [1]  # 第 2 次
    fp["value"] = "D"
    clock.now += 100
    watcher.poll_once()
    clock.now += 150  # 250 < 480(第 3 次)
    watcher.poll_once()
    assert triggered == [[1], [1]], "第 3 次触发仍在退避冷却内"
    clock.now += 240  # 590 >= 480
    assert watcher.poll_once() == [1]
    # 回到基线 → 退避复位, 下一次变更恢复 120 冷却
    assert triggered == [[1], [1], [1]]
    fp["value"] = "A"
    clock.now += 2000
    assert watcher.poll_once() == [], "回到基线不触发, 复位退避"
    fp["value"] = "E"
    clock.now += 130
    watcher.poll_once()
    assert watcher.poll_once() == [1], "复位后第 1 次触发只需基础冷却"


def test_listing_fingerprint_and_full_flow_on_real_dir(tmp_path: Path):
    media = tmp_path / "media"
    show = media / "Show"
    show.mkdir(parents=True)
    video = show / "Show - 01 [1080p].mkv"
    video.write_bytes(b"v" * 1024)

    def real_fp(path, **kwargs):
        return listing_fingerprint(path, **kwargs)

    clock = FakeClock()
    watcher, _triggered = make_watcher(
        [root_row(path=str(media))],
        clock=clock,
        fingerprint=real_fp,
    )
    assert watcher.poll_once() == [], "存量文件只建基线"
    # 新增一集 → 安定后触发
    (show / "Show - 02 [1080p].mkv").write_bytes(b"v" * 1024)
    assert watcher.poll_once() == []  # 首见新指纹
    assert watcher.poll_once() == [1]
    # 删除一集 → 安定后触发(先离开触发冷却)
    clock.now += 300
    (show / "Show - 01 [1080p].mkv").unlink()
    watcher.poll_once()
    assert watcher.poll_once() == [1]
    # 非视频文件变化不影响指纹
    (media / "notes.txt").write_text("hello")
    assert watcher.poll_once() == []
    assert watcher.poll_once() == []


def test_listing_fingerprint_ignores_depth_and_patterns_and_missing_root(tmp_path: Path):
    media = tmp_path / "m"
    (media / "deep" / "deeper").mkdir(parents=True)
    (media / "deep" / "deeper" / "buried.mp4").write_bytes(b"x")
    (media / "top.mp4").write_bytes(b"x")
    (media / "trailer").mkdir()
    (media / "trailer" / "t.mp4").write_bytes(b"x")
    fp_all = listing_fingerprint(str(media), recursive_depth=5)
    fp_depth1 = listing_fingerprint(str(media), recursive_depth=1)
    fp_ignore = listing_fingerprint(str(media), recursive_depth=5, ignore_patterns=["trailer"])
    assert fp_all and fp_all != fp_depth1, "深度限制改变可见集合"
    assert fp_ignore != fp_all, "忽略规则排除目录"
    # 内容变化(size/mtime)改变指纹
    (media / "top.mp4").write_bytes(b"y" * 2048)
    assert listing_fingerprint(str(media), recursive_depth=5) != fp_all
    assert listing_fingerprint(str(tmp_path / "missing"), recursive_depth=5) is None


# ---------------------------------------------------------- 持久化

def _repo(tmp_path: Path) -> MediaRepository:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    return MediaRepository(state)


def test_auto_scan_on_change_defaults_on_and_persists_per_root(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo.create_root({"name": "默认根", "host_path": "/data/a", "downloader_path": "/downloads"})
    assert root["auto_scan_on_change"] is True, "默认开"
    flipped = repo.patch_root(root["id"], {"auto_scan_on_change": False})
    assert flipped["auto_scan_on_change"] is False
    reread = repo.get_root(root["id"])
    assert reread is not None and reread["auto_scan_on_change"] is False
    other = repo.create_root({"name": "另一根", "host_path": "/data/b", "auto_scan_on_change": True})
    assert other["auto_scan_on_change"] is True
    assert repo.get_root(root["id"])["auto_scan_on_change"] is False, "逐根独立"


def test_media_roots_gain_auto_scan_column_on_migration(tmp_path: Path) -> None:
    """旧库(无该列)加列后默认 1(开), 既有行不受影响。"""
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE media_roots (id INTEGER PRIMARY KEY, name TEXT NOT NULL,"
        " host_path TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1,"
        " scrape_sidecar INTEGER NOT NULL DEFAULT 0, created_at REAL, updated_at REAL)"
    )
    conn.execute(
        "INSERT INTO media_roots (name, host_path, enabled, scrape_sidecar, created_at, updated_at)"
        " VALUES ('旧根', '/data/old', 1, 0, 1.0, 1.0)"
    )
    conn.commit()
    conn.close()
    StateRepository(db).initialize()
    columns = {row[1] for row in sqlite3.connect(db).execute("PRAGMA table_info(media_roots)").fetchall()}
    assert "auto_scan_on_change" in columns
    value = sqlite3.connect(db).execute("SELECT auto_scan_on_change FROM media_roots").fetchone()[0]
    assert value == 1


def test_worker_wires_watcher_with_system_task_enqueue() -> None:
    """worker 装配冒烟: watcher 存在且入队回调走 enqueue_scan(system_task)不抛错。"""
    from ab_monitor.worker import Worker

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=None)
    # media_library 为 None 时: 列根返回空、入队为 no-op(如 web-only 部署)。
    assert Worker._watchable_roots(worker) == []
    Worker._enqueue_watcher_scan(worker, [1])  # 不抛错


def test_worker_run_starts_the_change_watcher(monkeypatch) -> None:
    """回归: run() 必须启动 media_watcher(首版部署时 start 调用被失败的
    编辑脚本整段吞掉, 构造/停止都在而线程从未运行——本用例锁死接线。"""
    import threading
    from types import SimpleNamespace

    from ab_monitor.worker import Worker

    calls: list[str] = []
    watcher = SimpleNamespace(start=lambda: calls.append("start"), stop=lambda timeout=3: calls.append("stop"))
    worker = Worker.__new__(Worker)
    worker.stop_event = threading.Event()
    worker.stop_event.set()  # 跳过主循环, 只走启停路径
    worker.media_watcher = watcher
    worker.heartbeat_thread = None
    worker._phase_name = "test"
    worker._phase_started_at = 0.0
    worker.job_dispatcher = SimpleNamespace(stop=lambda: None, join_idle=lambda timeout=0: None)
    worker.refresh_controller = SimpleNamespace(stop=lambda: None, join=lambda timeout=0: None)
    worker.maintenance_lane = SimpleNamespace(stop=lambda: None, join=lambda timeout=0: None)
    worker.seeded_media_thread = None
    worker.acoustic_scan_thread = None
    worker.media_scan_thread = None
    monkeypatch.setattr("signal.signal", lambda *a: None)
    worker.run()
    assert "start" in calls and "stop" in calls, calls


def test_watcher_enqueues_same_size_same_mtime_replacement(tmp_path: Path):
    video = tmp_path / "episode.mp4"
    video.write_bytes(b"original")
    original = video.stat()
    watcher, queued = make_watcher([root_row(path=str(tmp_path))])
    assert watcher.poll_once() == []
    stage = tmp_path / "episode.part"
    stage.write_bytes(b"replaced")
    os.utime(stage, ns=(original.st_atime_ns, original.st_mtime_ns))
    stage.replace(video)
    assert video.stat().st_size == original.st_size
    assert video.stat().st_mtime_ns == original.st_mtime_ns
    assert watcher.poll_once() == []
    assert watcher.poll_once() == [1]
    assert queued == [[1]]


def test_watcher_retries_stable_change_if_enqueue_fails():
    observed = ["baseline"]
    calls = []

    def enqueue(ids, _observation):
        calls.append(ids)
        if len(calls) == 1:
            raise RuntimeError("temporary queue failure")

    watcher = MediaChangeWatcher(lambda: [root_row()], enqueue, clock=FakeClock(),
                                 fingerprint=lambda *_args, **_kwargs: observed[0])
    watcher.poll_once()
    observed[0] = "replacement"
    assert watcher.poll_once() == []
    assert watcher.poll_once() == []
    assert watcher.watch_state(1) == ("baseline", "replacement", 0.0)
    assert watcher.poll_once() == [1]
    assert calls == [[1], [1]]


def test_watcher_and_scanner_ignore_the_same_files(tmp_path: Path):
    from ab_monitor.catalog.root_scan import discover_videos

    visible = tmp_path / "Episode.m2ts"
    visible.write_bytes(b"video")
    ignored = tmp_path / "Exclude this"
    ignored.mkdir()
    baseline = listing_fingerprint(str(tmp_path), ignore_patterns=["Exclude *"])
    (ignored / "another.mkv").write_bytes(b"video")
    (tmp_path / ".hidden.mkv").write_bytes(b"video")
    (tmp_path / "link.mkv").symlink_to(visible)
    assert list(discover_videos(tmp_path.resolve(), 5, ["Exclude *"], lambda: False)) == [visible.resolve()]
    assert listing_fingerprint(str(tmp_path), ignore_patterns=["Exclude *"]) == baseline
    visible.write_bytes(b"changed")
    assert listing_fingerprint(str(tmp_path), ignore_patterns=["Exclude *"]) != baseline
def test_listing_fingerprint_watches_video_suffixes_with_spaces(tmp_path: Path):
    first = listing_fingerprint(str(tmp_path))
    (tmp_path / "Show E01.MKV ").write_bytes(b"media")
    second = listing_fingerprint(str(tmp_path))
    (tmp_path / "Show E02.m2ts").write_bytes(b"another supported container")
    third = listing_fingerprint(str(tmp_path))
    assert first != second != third
