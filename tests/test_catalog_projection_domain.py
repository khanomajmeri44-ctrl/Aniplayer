from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from runtime_test_support import graph_for


class ClockedProjection:
    def __init__(self, module):
        self.module = module

    def __getattr__(self, name):
        function = getattr(self.module, name)
        if name in {"episode_air_sets", "build_episode_statuses", "build_special_episode_statuses"}:
            return lambda *args, **kwargs: function(*args, **kwargs, today_fn=lambda: dt.date(2026, 7, 6))
        return function


def test_projection_and_installments_match_fifty_nine_real_old_observations() -> None:
    from ab_monitor.catalog import projection
    from ab_monitor.rules import installments
    from catalog_projection_parity_scenarios import observations

    expected = json.loads((Path(__file__).parent / "fixtures/catalog_projection_parity_transcript.json").read_text())
    assert observations(ClockedProjection(projection), installments) == expected


def test_retry_tooltip_switches_wording_when_auto_refresh_enabled() -> None:
    """「自动刷新下载」开: 服务端提示改为自动补齐(can_retry_download 语义保持不变,
    前端按设置隐藏手动按钮); 关/未接线: 维持历史「点刷新下载」文案。"""
    from ab_monitor.catalog.projection import CatalogProjectionService

    day = dt.date(2026, 7, 6)
    official = [{"sort": 1, "ep": 1, "type": 0, "airdate": "2026-07-05"}]
    sources = [{"url": "https://mikanani.me/RSS/episode.torrent", "source_type": "rss", "episode": 1, "name": "Show - 01"}]

    auto_service = CatalogProjectionService(today_fn=lambda: day, auto_refresh_download=lambda: True)
    rows, _ = auto_service.episodes(1, official, {"files": []}, [], [], sources)
    assert rows[0]["can_retry_download"] is True
    assert "系统将自动补齐下载" in rows[0]["tooltip"]
    assert "点「刷新下载」" not in rows[0]["tooltip"]

    manual_service = CatalogProjectionService(today_fn=lambda: day)
    rows_manual, _ = manual_service.episodes(1, official, {"files": []}, [], [], sources)
    assert "点「刷新下载」即可补齐" in rows_manual[0]["tooltip"]


def test_checking_resume_data_counts_as_active_download_not_missing() -> None:
    """换源后 qB 常先进入 checkingResumeData 0%: 必须显示下载中/准备下载,
    否则详情页会一直停在「缺失」且不再轮询进度。"""
    from ab_monitor.catalog.projection import CatalogProjectionService

    day = dt.date(2026, 7, 6)
    service = CatalogProjectionService(today_fn=lambda: day)
    official = [{"sort": 1, "ep": 1, "type": 0, "airdate": "2026-07-05"}]
    qb = [
        {
            "hash": "a" * 40,
            "name": "Show - 01 [1080p]",
            "state": "checkingResumeData",
            "progress": 0,
            "size": 0,
            "completed": 0,
            "dlspeed": 0,
        }
    ]
    rows, _ = service.episodes(1, official, {"files": []}, qb, [], [])
    assert rows[0]["status"] == "downloading"
    assert rows[0]["status_text"] == "准备下载"
    assert "checkingResumeData" in rows[0]["tooltip"]

def test_official_cumulative_episodes_remap_shared_season_files_to_display_numbers() -> None:
    """共享保存目录里有全五季文件时, 第 5 季的官方 sort 49-60 应映射为
    显示 1-12; 缺分集详情时才会退化成 1-60 的全局缺失列表。"""
    from ab_monitor.catalog.projection import CatalogProjectionService

    day = dt.date(2026, 7, 6)
    service = CatalogProjectionService(today_fn=lambda: day)
    official = [
        {"sort": 49 + index, "ep": index + 1, "type": 0, "airdate": f"2026-04-{10 + index:02d}"}
        for index in range(12)
    ]
    local = {
        "files": [
            {
                "kind": "video",
                "episode": number,
                "name": f"租借女友 - {number:02d}.mkv",
                "relative": f"租借女友 - {number:02d}.mkv",
                "size": 100,
                "completed": True,
            }
            for number in range(1, 61)
        ]
    }

    rows, numbering = service.episodes(12, official, local, [], [], [], season=5)

    assert numbering["global"] is False
    assert [(row["episode"], row["display_episode"]) for row in rows] == [
        (49 + index, index + 1) for index in range(12)
    ]
    assert all(row["status"] == "complete" for row in rows)
    assert all(row["official_airdate"] for row in rows)


def test_projection_keeps_airdate_grace_and_resource_display_identities() -> None:
    from ab_monitor.catalog.projection import CatalogProjectionService

    day = dt.date(2026, 7, 6)
    service = CatalogProjectionService(today_fn=lambda: day)
    official = [
        {"sort": 25, "ep": 1, "type": 0, "airdate": "2026-07-05"},
        {"sort": 26, "ep": 2, "type": 0, "airdate": "2026-07-06"},
        {"sort": 26.5, "ep": 2.5, "type": 0, "airdate": "2026-07-07"},
    ]
    rows, numbering = service.episodes(3, official, {"files": []}, [], [], [])
    assert [(row["episode"], row["display_episode"], row["official_episode"], row["status"]) for row in rows] == [
        (25, 1, 25, "missing"),
        (26, 2, 26, "upcoming"),
        (26.5, 2.5, 26.5, "upcoming"),
    ]
    day = dt.date(2026, 7, 7)
    rows, _ = service.episodes(3, official, {"files": []}, [], [], [])
    assert [(row["episode"], row["status"]) for row in rows] == [(25, "missing"), (26, "missing"), (26.5, "upcoming")]
    assert numbering["display_mode"] == "season"


def test_projection_refuses_result_after_clock_revokes_execution_authority() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.projection import CatalogProjectionService

    current = True

    def day():
        nonlocal current
        current = False
        return dt.date(2026, 7, 6)

    def check():
        if not current:
            raise InterruptedError("expired projection")

    service = CatalogProjectionService(today_fn=day)
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - inner assertion must run before scope exit
        with pytest.raises(InterruptedError, match="expired projection"):
            service.episodes(1, [{"sort": 1, "airdate": "2026-07-05"}], {"files": []}, [], [], [])


def test_projection_checks_authority_after_failed_clock_read() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.projection import CatalogProjectionService

    current = True

    def day():
        nonlocal current
        current = False
        raise OSError("clock unavailable")

    def check():
        if not current:
            raise InterruptedError("expired failed projection")

    service = CatalogProjectionService(today_fn=day)
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - inner assertion must run before scope exit
        with pytest.raises(InterruptedError, match="expired failed projection"):
            service.episodes(1, [{"sort": 1, "airdate": "2026-07-05"}], {"files": []}, [], [], [])


def test_projection_imports_and_runs_without_loading_old_core() -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = """
import datetime as dt
import sys
from ab_monitor.catalog.projection import CatalogProjectionService
from ab_monitor.rules.installments import annotate_series_installments
service=CatalogProjectionService(today_fn=lambda:dt.date(2026,7,6))
rows,_=service.episodes(1,[{'sort':1,'airdate':'2026-07-05'}],{'files':[]},[],[],[])
assert rows[0]['status']=='missing'
items=[{'id':1,'title':'Some Show Season 2 Part 2'}]
annotate_series_installments(items)
assert items[0]['installment_arc']=='Part 2'
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & sys.modules.keys()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_projects_one_hundred_reads_without_persistence_or_input_mutation(tmp_path: Path) -> None:
    import copy
    import hashlib

    from ab_monitor.integrations.legacy import build_runtime
    from sqlalchemy import event
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_projection
        assert service is graph_for(runtime).catalog_projection
        runtime.refresh_clients()
        assert runtime.catalog_projection is service
        episodes = [{"sort": 1, "ep": 1, "airdate": "2024-01-01"}]
        local = {
            "files": [{"kind": "video", "name": "Show - 01.mkv", "episode": 1, "completed": True, "size": 300000000}]
        }
        before = copy.deepcopy((episodes, local))
        writes = []

        def observe(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
                writes.append(statement)

        mapping = tmp_path / "unrelated-mapping.json"
        mapping.write_text('{"user-owned":"retained"}')
        fingerprint = hashlib.sha256(mapping.read_bytes()).hexdigest()
        event.listen(runtime.repository.engine, "before_cursor_execute", observe)
        try:
            for _ in range(100):
                rows, _ = service.episodes(1, episodes, local, [], [], [])
                assert rows[0]["status"] == "complete" and rows[0]["video_files"][0]["index"] == 0
        finally:
            event.remove(runtime.repository.engine, "before_cursor_execute", observe)
        assert writes == [] and (episodes, local) == before
        assert hashlib.sha256(mapping.read_bytes()).hexdigest() == fingerprint
    finally:
        runtime.close()


def test_projection_shared_instance_keeps_thread_clocks_and_execution_checks_separate() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import ContextVar
    from threading import Barrier

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.projection import CatalogProjectionService

    date = ContextVar("fixture_date")
    barrier = Barrier(2)

    def day():
        barrier.wait(timeout=5)
        return date.get()

    service = CatalogProjectionService(today_fn=day)

    def run(current_day, label):
        binding = date.set(current_day)
        checks = []

        def check():
            checks.append(label)

        try:
            with external_execution(check):
                rows, _ = service.episodes(1, [{"sort": 1, "airdate": "2026-07-06"}], {"files": []}, [], [], [])
            return rows[0]["status"], checks
        finally:
            date.reset(binding)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, dt.date(2026, 7, 6), "first")
        second = pool.submit(run, dt.date(2026, 7, 7), "second")
        first_result, second_result = first.result(), second.result()
    assert first_result == ("upcoming", ["first"] * 4)
    assert second_result == ("missing", ["second"] * 4)


def test_projection_capture_refuses_facades_and_actual_remote_archive_contains_tool(tmp_path: Path) -> None:
    import importlib.util
    import os
    import subprocess
    import sys
    import tarfile

    root = Path(__file__).resolve().parents[1]
    tool = root / "tools/catalog_projection_parity_capture.py"
    # strangler 阶段 legacy 顶层是转发门面(合法形态): 工具须能穿透门面从
    # catalog 真身捕获; 拒绝的只剩「真身被掏空标记」的假实现。
    result = subprocess.run(
        [sys.executable, str(tool), "--source-root", str(root), "--output", str(tmp_path / "captured.json")],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0 and (tmp_path / "captured.json").exists()
    captured = json.loads((tmp_path / "captured.json").read_text())
    assert isinstance(captured, list) and captured
    spec = importlib.util.spec_from_file_location(
        "projection_archive_runner", root / "tools/run_remote_backend_tests.py"
    )
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    archive = tmp_path / "snapshot.tar.gz"
    runner.build_archive(archive)
    with tarfile.open(archive) as package:
        archived = package.extractfile("tools/catalog_projection_parity_capture.py")
        assert archived is not None and archived.read() == tool.read_bytes()


def test_subscription_episode_counts_file_with_foreign_season_marker() -> None:
    """生产回归(2026-10-24): 订阅 season 1, 发布文件名 S02E01(系列续作编号),
    该集曾被判缺失且已落盘文件不可见。官方集号范围内本季无文件时回退同集号。"""
    import datetime as dt

    from ab_monitor.catalog.projection import build_episode_statuses

    local = {"files": [{
        "kind": "video", "name": "Show S02E01 [1080p].mkv", "relative": "Show S02E01 [1080p].mkv",
        "episode": 1, "season": 2, "completed": True, "size": 100,
    }]}
    statuses, _numbering = build_episode_statuses(
        10, [], local, [], [], [], season=1, today_fn=lambda: dt.date(2026, 10, 24),
    )
    first = next(row for row in statuses if float(row["episode"]) == 1.0)
    assert first["status"] == "complete"
    assert not any(float(row["episode"]) > 10 for row in statuses)
