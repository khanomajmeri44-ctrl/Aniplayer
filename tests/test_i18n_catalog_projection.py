"""i18n 目录码(B2): episode_statuses/篇章/集名兜底的语言中立字段契约。

设计对应 B1 的 test_i18n_jobs: 载荷中文兼容字段(status_text/tooltip/label/
name)保持逐字节不变, 新增码/键字段(status_code/tooltip_lines/
retry_unavailable_reason_code/arc/name_fallback)供 Web 查看时按界面语言渲染;
本文件钉住三件事:
1. 各状态分支的码值与中文文案成对出现;
2. tooltip_lines 与中文 tooltip 平行产出(行数=中文行数-前两行), 键属于
   前端目录已知键集(键集在此镜像, 双侧任一侧改名都会红);
3. 篇章/集名兜底的中立字段(kind/season/arc/name_fallback)可用。
"""

from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import pytest
from ab_monitor.catalog.projection import CatalogProjectionService
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from ab_monitor.rules.installments import annotate_series_installments
from fastapi.testclient import TestClient
from runtime_test_support import graph_for

ROOT = Path(__file__).resolve().parents[1]
DAY = dt.date(2026, 7, 6)

# projection.py 会产出的全部 tooltip 键(镜像 frontend/src/i18n/messages/
# zh-Hans/catalog.ts 的 catalog.tooltip.*; tsc 保证四语对齐, 这里防后端拼错键)。
TOOLTIP_KEYS = {
    "catalog.tooltip.resourceTotalEpisode",
    "catalog.tooltip.officialAirdate",
    "catalog.tooltip.officialAirdateNamed",
    "catalog.tooltip.globalNumbering",
    "catalog.tooltip.noEpisodeDetail",
    "catalog.tooltip.downloadProgressNoTask",
    "catalog.tooltip.downloadProgress",
    "catalog.tooltip.downloadProgressSize",
    "catalog.tooltip.downloadProgressEta",
    "catalog.tooltip.downloadProgressSizeEta",
    "catalog.tooltip.landed",
    "catalog.tooltip.landedManual",
    "catalog.tooltip.qbNotVerified",
    "catalog.tooltip.qbTask",
    "catalog.tooltip.abRecords",
    "catalog.tooltip.missingFiles",
    "catalog.tooltip.replacementSource",
    "catalog.tooltip.replacementSourceTitled",
    "catalog.tooltip.replacementSourceNoGroup",
    "catalog.tooltip.replacementSourceNoGroupTitled",
    "catalog.tooltip.notFoundAnywhere",
    "catalog.tooltip.retryReason.collection_covered",
    "catalog.tooltip.retryReason.no_source",
    "catalog.tooltip.retryReason.already_complete",
    "catalog.tooltip.retryReason.no_link",
    "catalog.tooltip.autoRefreshOn",
    "catalog.tooltip.autoRefreshManual",
}


def _official() -> list[dict]:
    return [
        {"sort": 1, "ep": 1, "type": 0, "airdate": "2026-07-05", "name": "ep1"},
        {"sort": 2, "ep": 2, "type": 0, "airdate": "2026-07-07", "name": "ep2"},
        {"sort": 3, "ep": 3, "type": 0, "airdate": "bad", "name": "ep3"},
        # 第 4 集已过放送日但本地/qB 均无资源 → missing 分支。
        {"sort": 4, "ep": 4, "type": 0, "airdate": "2026-07-05", "name": "ep4"},
    ]


def test_status_code_branches_pair_with_chinese_text() -> None:
    """五个状态分支的 (status, status_text, status_code) 成对一致。"""
    service = CatalogProjectionService(today_fn=lambda: DAY)
    local = {"files": [{"name": "Show S01E01.mkv", "kind": "video", "episode": 1, "size": 300000000, "completed": True}]}
    rows, _ = service.episodes(4, _official(), local, [], [], [])
    by_episode = {int(row["episode"]): row for row in rows}
    assert (by_episode[1]["status"], by_episode[1]["status_text"], by_episode[1]["status_code"]) == (
        "complete", "已下载", "downloaded"
    )
    assert (by_episode[2]["status"], by_episode[2]["status_text"], by_episode[2]["status_code"]) == (
        "upcoming", "未放送", "not_aired"
    )
    assert (by_episode[3]["status"], by_episode[3]["status_text"], by_episode[3]["status_code"]) == (
        "upcoming", "未确认放送", "unconfirmed_air"
    )
    assert (by_episode[4]["status"], by_episode[4]["status_text"], by_episode[4]["status_code"]) == (
        "missing", "缺失", "missing"
    )


def test_active_qb_states_map_to_fine_grained_codes() -> None:
    """qB 准备/校验/元数据等中间态映射到细粒度码, 中文标签不变。"""
    for state, text, code in [
        ("metaDL", "获取元数据", "fetching_metadata"),
        ("checkingResumeData", "准备下载", "preparing"),
        ("checkingDL", "校验文件", "checking"),
        ("stalledDL", "等待种子", "waiting_seeds"),
        ("downloading", "下载中", "downloading"),
    ]:
        service = CatalogProjectionService(today_fn=lambda: DAY)
        qb = [{"name": "Show S01E01.mkv", "hash": "a" * 40, "state": state, "progress": 0.1,
               "size": 300000000, "completed": 0, "dlspeed": 1000}]
        rows, _ = service.episodes(1, _official()[:1], {"files": []}, qb, [], [])
        assert (rows[0]["status_text"], rows[0]["status_code"]) == (text, code), state


def test_tooltip_lines_parallel_chinese_tooltip_with_known_keys() -> None:
    """tooltip_lines 行数与中文 tooltip(去前两行)一致, 键都在前端目录键集内。"""
    service = CatalogProjectionService(today_fn=lambda: DAY)
    local = {"files": [{"name": "Show S01E01.mkv", "kind": "video", "episode": 1, "size": 3145728,
                        "completed": True, "relative": "Show/S01E01.mkv", "manual_upload": True}]}
    qb = [{"name": "Show S01E01.mkv", "hash": "a" * 40, "state": "downloading", "progress": 0.5,
           "size": 3145728, "completed": 1572864, "dlspeed": 1000}]
    rows, _ = service.episodes(1, _official()[:1], local, qb, [], [])
    row = rows[0]
    chinese_lines = row["tooltip"].split("\n")
    assert chinese_lines[0].startswith("第 1") and chinese_lines[1].startswith("状态: ")
    assert len(row["tooltip_lines"]) == len(chinese_lines) - 2
    keys = [entry["key"] for entry in row["tooltip_lines"]]
    assert set(keys) <= TOOLTIP_KEYS, keys
    # 本地上传落盘行带 path/size 参数; 中文兼容行保持原样。
    landed = next(entry for entry in row["tooltip_lines"] if entry["key"] == "catalog.tooltip.landedManual")
    assert landed["params"] == {"path": "Show/S01E01.mkv", "size": "3.0"}
    assert "本地上传落盘: Show/S01E01.mkv (3.0 MB)" in chinese_lines
    assert "qB 尚未校验为 100%，但文件已通过本工具上传到目标路径" in chinese_lines


def test_retry_reason_codes_cover_reachable_variants() -> None:
    """缺源/合集覆盖两种可达变体携带 reason_code, 可重试行为 None。"""
    service = CatalogProjectionService(today_fn=lambda: DAY)
    rows, _ = service.episodes(4, _official(), {"files": []}, [], [], [])
    missing = next(row for row in rows if row["status"] == "missing")
    assert missing["retry_unavailable_reason_code"] == "no_source"
    assert "AB 数据库和当前 RSS 中都没有这一集的种子来源" in missing["tooltip"]
    assert "catalog.tooltip.retryReason.no_source" in [entry["key"] for entry in missing["tooltip_lines"]]

    covered = CatalogProjectionService(today_fn=lambda: DAY)
    collections = [{"name": "Show 01-04", "episode_start": 1, "episode_end": 4,
                    "url": "https://example.invalid/batch.torrent", "source_type": "rss"}]
    rows2, _ = covered.episodes(4, _official(), {"files": []}, [], [], [], collections)
    missing2 = next(row for row in rows2 if row["status"] == "missing")
    assert missing2["retry_unavailable_reason_code"] == "collection_covered"

    retryable = CatalogProjectionService(today_fn=lambda: DAY)
    sources = [{"url": "https://example.invalid/4.torrent", "source_type": "rss", "episode": 4,
                "name": "Show - 04", "hash": "b" * 40}]
    rows3, _ = retryable.episodes(4, _official(), {"files": []}, [], [], sources)
    retry_row = next(row for row in rows3 if int(row["episode"]) == 4)
    assert retry_row["can_retry_download"] is True
    assert retry_row["retry_unavailable_reason_code"] is None
    assert "catalog.tooltip.autoRefreshManual" in [entry["key"] for entry in retry_row["tooltip_lines"]]


def test_download_progress_entry_variants() -> None:
    """下载进度行四种 size/eta 组合键 + 中立 eta 单位。"""
    service = CatalogProjectionService(today_fn=lambda: DAY)
    qb = [{"name": "Show S01E01.mkv", "hash": "a" * 40, "state": "downloading", "progress": 0.5,
           "size": 314572800, "completed": 157286400, "dlspeed": 100000}]
    rows, _ = service.episodes(1, _official()[:1], {"files": []}, qb, [], [])
    entry = next(e for e in rows[0]["tooltip_lines"] if str(e["key"]).startswith("catalog.tooltip.downloadProgress"))
    assert entry["key"] == "catalog.tooltip.downloadProgressSizeEta"
    assert entry["params"]["percent"] == "50.0"
    assert entry["params"]["eta"].endswith("min")


def test_series_entries_carry_neutral_arc_and_kind() -> None:
    """series_entries 同步携带 kind/season/arc, label 中文兼容不变。"""
    items = [
        {"id": 1, "title": "Show 第二季 夺还篇", "season": 2, "host_save_path": "", "summary": {"landed_count": 4}},
        {"id": 2, "title": "Show 剧场版", "season": 1, "host_save_path": "", "summary": {"landed_count": 1}},
    ]
    annotate_series_installments(items)
    entries = items[0]["series_entries"]
    combos = {(entry["kind"], entry["season"], entry["arc"]) for entry in entries}
    assert ("tv", 2, "夺还篇") in combos
    assert ("movie", 1, "") in combos
    label_by_kind = {entry["kind"]: entry["label"] for entry in entries}
    assert label_by_kind["tv"] == "第 2 季 夺还篇"
    assert label_by_kind["movie"] == "剧场版"


def _client(tmp_path: Path):
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py",
                       state_db=tmp_path / "state.db", frontend_dist=ROOT / "frontend-dist",
                       upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, public_https=False,
                       worker_poll_seconds=0.25, worker_concurrency=2)
    return TestClient(create_app(config), base_url="http://testserver")


@pytest.mark.parametrize("kind,row_name,fallback", [
    ("tv", "第 5 集", "tv"),
    ("sp", "SP 2", "sp"),
])
def test_episode_catalog_name_fallback_code(tmp_path, kind, row_name, fallback) -> None:
    """无任何元数据的集名兜底携带 name_fallback 码; 有文件名时为 None。"""
    with _client(tmp_path) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        runtime = client.app.state.runtime
        statuses = [{"episode": 5 if kind == "tv" else 2, "status": "complete", "video_files": []}]
        items = [{
            "id": 7, "title": "Show", "season": 1,
            "bangumi_tv": {"subject": {"id": 99}},
            "episode_statuses": statuses if kind == "tv" else [],
            "special_episode_statuses": statuses if kind == "sp" else [],
        }]
        runtime.repository.save_status({"items": items}, time.time())
        graph_for(runtime).cache.set("episodes", "99", [])
        response = client.get("/api/v1/library/7/episodes")
        assert response.status_code == 200
        row = response.json()["items"][0]
        assert row["name"] == row_name
        assert row["name_fallback"] == fallback

        # 有本地文件名时不走兜底, name_fallback 为 None。
        items[0]["episode_statuses" if kind == "tv" else "special_episode_statuses"] = [
            {"episode": 5 if kind == "tv" else 2, "status": "complete",
             "video_files": [{"index": 0, "name": "Show - 05 [Group].mkv"}]}
        ]
        runtime.repository.save_status({"items": items}, time.time())
        row2 = client.get("/api/v1/library/7/episodes").json()["items"][0]
        assert row2["name"] == "Show - 05 [Group]"
        assert row2["name_fallback"] is None
