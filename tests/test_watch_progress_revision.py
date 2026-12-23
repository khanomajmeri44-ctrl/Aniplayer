# ruff: noqa: RUF002, RUF003
"""进度修订原子比较 - 并发下旧记录不得覆盖新记录(缺陷五回归).

repository 层: 读取/比较/写入必须在同一锁内完成(路由层先读后写
存在跨设备 GET/PUT 竞争窗口). 旧客户端不带 revision 时保持原行为.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from ab_monitor.repositories.state import StateRepository


def make_repo(tmp_path: Path) -> StateRepository:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    return repo


def make_item(position: float) -> dict[str, Any]:
    return {
        "bangumi_id": 1,
        "episode": 1,
        "file": 0,
        "position": position,
        "duration": 240.0,
        "completed": False,
        "updated_at": time.time(),
    }


def test_stale_revision_cannot_overwrite_newer_record(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    user = "user-a"
    key = "1:1:0"
    # 设备 B: 修订 2000, 位置 80。
    newer = make_item(80.0)
    newer["updated_at"] = 2.0
    saved, conflict = repo.update_watch_progress(user, key, newer, revision_ms=2_000)
    assert conflict is False
    assert saved["position"] == 80.0

    # 设备 A(离线旧设备)乱序到达: 修订 1000, 位置 30 → 必须被拒。
    stale = make_item(30.0)
    stale["updated_at"] = 1.0
    saved, conflict = repo.update_watch_progress(user, key, stale, revision_ms=1_000)
    assert conflict is True
    assert saved["position"] == 80.0  # 已存的新记录保留。

    current = repo.get_preferences(user)["watch_progress"][key]
    assert current["position"] == 80.0


def test_newer_revision_wins_and_persists(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    user = "user-b"
    key = "1:1:0"
    older = make_item(20.0)
    older["updated_at"] = 1.0
    repo.update_watch_progress(user, key, older, revision_ms=1_000)

    newer = make_item(60.0)
    newer["updated_at"] = 3.0
    saved, conflict = repo.update_watch_progress(user, key, newer, revision_ms=3_000)
    assert conflict is False
    assert saved["position"] == 60.0


def test_missing_revision_keeps_legacy_overwrite_behavior(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    user = "user-legacy"
    key = "1:1:0"
    first = make_item(50.0)
    repo.update_watch_progress(user, key, first)  # 旧客户端：无 revision。
    second = make_item(10.0)
    saved, conflict = repo.update_watch_progress(user, key, second)
    assert conflict is False
    assert saved["position"] == 10.0  # 旧客户端保持原覆盖行为。


def test_future_revision_clamped_by_route_allows_progress(tmp_path: Path) -> None:
    """异常修订（未来时间戳）不得永久锁死进度。路由层把远未来修订收敛到
    服务端时钟，并把 item.updated_at 覆盖为服务端接收时间（本测试模拟
    路由行为）；后续正常修订仍可写入。"""
    repo = make_repo(tmp_path)
    user = "user-future"
    key = "1:1:0"
    now_ms = time.time() * 1000
    # 路由 clamp 后 revision_ms = 服务端时钟; item.updated_at = 接收时间。
    clamped = make_item(70.0)
    clamped["updated_at"] = time.time()
    saved, conflict = repo.update_watch_progress(user, key, clamped, revision_ms=now_ms)
    assert conflict is False
    assert saved["position"] == 70.0

    # 后续正常修订(时钟继续走)→ 允许推进, 不被未来值锁死。
    normal = make_item(80.0)
    normal["updated_at"] = time.time()
    saved, conflict = repo.update_watch_progress(user, key, normal, revision_ms=now_ms + 6_000_000)
    assert conflict is False
    assert saved["position"] == 80.0


def test_concurrent_stale_and_newer_writes_keep_newest(tmp_path: Path) -> None:
    """并发提交：旧修订与新修订同时到达，最终必须保留新修订。"""
    repo = make_repo(tmp_path)
    user = "user-concurrent"
    key = "1:1:0"
    results: dict[str, dict[str, Any]] = {}

    def write(tag: str, position: float, revision_ms: float, delay: float) -> None:
        time.sleep(delay)
        item = make_item(position)
        item["updated_at"] = revision_ms / 1000.0
        saved, _conflict = repo.update_watch_progress(user, key, item, revision_ms=revision_ms)
        results[tag] = saved

    threads = [
        threading.Thread(target=write, args=("stale", 30.0, 1_000, 0.0)),
        threading.Thread(target=write, args=("fresh", 80.0, 3_000, 0.005)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    final = repo.get_preferences(user)["watch_progress"][key]
    assert final["position"] == 80.0, f"stale write won: {results}"


def test_distinct_repositories_merge_preferences_and_progress(tmp_path: Path) -> None:
    """Independent repository locks must not lose either writer's JSON field."""
    repo_a = make_repo(tmp_path)
    repo_b = StateRepository(repo_a.path)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def progress() -> None:
        try:
            barrier.wait()
            for revision in range(1, 21):
                repo_a.update_watch_progress("separate-repos", "1:1:0", make_item(revision), revision_ms=revision)
        except BaseException as exc:
            errors.append(exc)

    def preferences() -> None:
        try:
            barrier.wait()
            for number in range(20):
                repo_b.patch_preferences("separate-repos", {"player_volume": number / 100})
        except BaseException as exc:
            errors.append(exc)

    workers = [threading.Thread(target=progress), threading.Thread(target=preferences)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=15)
    assert not any(worker.is_alive() for worker in workers)
    assert not errors
    saved = repo_b.get_preferences("separate-repos")
    assert saved["watch_progress"]["1:1:0"]["revision"] == 20
    assert saved["player_volume"] == 0.19
    repo_a.engine.dispose()
    repo_b.engine.dispose()
