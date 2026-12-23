"""Regression tests for shared-directory ownership, media playability merge,
live episode prioritization, durable torrent recording, and backfill enrichment."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.downloads.episode_status import assemble_status
from ab_monitor.downloads.execution import DownloadExecutionService
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.main import create_app
from ab_monitor.rules.sources import aggregate_qb_progress
from ab_monitor.services.episode_backfill import EpisodeBackfillScheduler
from capability_test_support import new_media_test_service
from catalog_build_parity_scenarios import cases, make_environment
from fastapi.testclient import TestClient
from test_catalog_build_domain import make_builder
from test_media_library import repository_for
from test_metadata_callers import config_for
from test_modern_architecture import graph_for

# ---------------------------------------------------------------------------
# 1. Shared download directory ownership in CatalogBuildService._build
# ---------------------------------------------------------------------------


def test_shared_directory_associates_tasks_and_local_files_via_unique_rss_ownership(tmp_path: Path) -> None:
    import ab_bangumi_monitor as core

    h_s1 = "1" * 40
    h_s5_done = "5" * 40
    h_s5_active = "6" * 40
    h_foreign = "9" * 40

    s1_file = "[Group] Show - 01 [1080p].mkv"
    s5_done_file = "[Group] Show - 54 [1080p].mkv"
    s5_active_file = "[Group] Show - 50 [1080p].mp4"
    foreign_file = "[Other] Unrelated - 01.mkv"

    case = {
        "bangumi": [
            {
                "id": 101,
                "official_title": "Show",
                "season": 1,
                "save_path": "/downloads/Show",
                "rss_link": "https://mikan.example/RSS/Bangumi?bangumiId=101",
            },
            {
                "id": 105,
                "official_title": "Show Season 5",
                "season": 5,
                "save_path": "/downloads/Show",
                "rss_link": "https://mikan.example/RSS/Bangumi?bangumiId=105",
            },
        ],
        "rss": [],
        "torrents": [],  # Zero subscription_torrent rows (e.g. backfill/retry legacy state)
        "files": [
            (s1_file, 3_000_000),
            (s5_done_file, 3_000_000),
            (s5_active_file, 3_000_000),
            (foreign_file, 3_000_000),
        ],
        "qb_torrents": [
            {
                "hash": h_s1,
                "name": s1_file,
                "state": "forcedUP",
                "progress": 1.0,
                "size": 3_000_000,
                "completed": 3_000_000,
                "dlspeed": 0,
                "save_path": "/downloads/Show",
                "content_path": f"/downloads/Show/{s1_file}",
            },
            {
                "hash": h_s5_done,
                "name": s5_done_file,
                "state": "forcedUP",
                "progress": 1.0,
                "size": 3_000_000,
                "completed": 3_000_000,
                "dlspeed": 0,
                "save_path": "/downloads/Show",
                "content_path": f"/downloads/Show/{s5_done_file}",
            },
            {
                "hash": h_s5_active,
                "name": s5_active_file,
                "state": "forcedDL",
                "progress": 0.0,
                "size": 440_000_000,
                "completed": 0,
                "dlspeed": 0,
                "priority": 135,
                "save_path": "/downloads/Show",
                "content_path": f"/downloads/Show/{s5_active_file}",
            },
            {
                "hash": h_foreign,
                "name": foreign_file,
                "state": "forcedUP",
                "progress": 1.0,
                "size": 3_000_000,
                "completed": 3_000_000,
                "dlspeed": 0,
                "save_path": "/downloads/Show",
                "content_path": f"/downloads/Show/{foreign_file}",
            },
        ],
    }

    env = make_environment(core, case, tmp_path)
    env.core = core
    # Map each subscription's save_path to the shared directory under downloads_host
    shared_dir = env.monitor.settings.downloads_host / "Show"
    shared_dir.mkdir(parents=True, exist_ok=True)
    for name, _size in case["files"]:
        (shared_dir / name).write_bytes(b"x" * 16)

    rss_by_id = {
        101: [{"episode": 1.0, "hash": h_s1, "name": s1_file, "url": f"https://mikan.example/{h_s1}.torrent"}],
        105: [
            {"episode": 54.0, "hash": h_s5_done, "name": s5_done_file, "url": f"https://mikan.example/{h_s5_done}.torrent"},
            {"episode": 50.0, "hash": h_s5_active, "name": s5_active_file, "url": f"https://mikan.example/{h_s5_active}.torrent"},
        ],
    }
    bgm_by_id = {
        101: ({"id": 1001, "eps": 2}, [{"sort": 1, "ep": 1, "type": 0, "airdate": "2020-01-01"}]),
        105: (
            {"id": 1005, "eps": 2},
            [
                {"sort": 50, "ep": 2, "type": 0, "airdate": "2026-04-17"},
                {"sort": 54, "ep": 6, "type": 0, "airdate": "2026-05-15"},
            ],
        ),
    }

    class PerSubProviders:
        def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return list(rss_by_id.get(int(ab["id"]), []))

        def collection_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return []

        def single_episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return []

        def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
            for subj, _eps in bgm_by_id.values():
                if subj["id"] == subject_id:
                    return dict(subj)
            return None

        def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
            for subj, eps in bgm_by_id.values():
                if subj["id"] == subject_id:
                    return list(eps)
            return []

    providers = PerSubProviders()
    env.monitor.catalog_seed.subject_overrides.load = lambda: {"101": 1001, "105": 1005}
    builder = make_builder(env)
    builder.rss = lambda: providers
    builder.metadata = lambda: providers

    items = {item["id"]: item for item in builder.build()["items"]}

    # Sub 101 owns only h_s1 and s1_file; foreign_file is excluded.
    assert items[101]["qb"]["related_count"] == 1
    assert [f["name"] for f in items[101]["local"]["files"]] == [s1_file]
    assert items[101]["episode_statuses"][0]["status"] == "complete"
    assert items[101]["episode_statuses"][0]["playable"] is True

    # Sub 105 owns h_s5_done + h_s5_active; ep 54 is complete/playable, ep 50 is downloading with qb_tasks.
    assert items[105]["qb"]["related_count"] == 2
    assert {f["name"] for f in items[105]["local"]["files"]} == {s5_done_file, s5_active_file}
    eps_105 = {float(row["episode"]): row for row in items[105]["episode_statuses"]}
    assert eps_105[54.0]["status"] == "complete"
    assert eps_105[54.0]["playable"] is True
    assert eps_105[50.0]["status"] == "downloading"
    assert eps_105[50.0]["primary_qb_hash"] == h_s5_active
    assert [t["hash"] for t in eps_105[50.0]["qb_tasks"]] == [h_s5_active]
    # Foreign file and sibling files never leak into either subscription.
    assert foreign_file not in {f["name"] for f in items[101]["local"]["files"]}
    assert foreign_file not in {f["name"] for f in items[105]["local"]["files"]}


def test_shared_directory_ambiguous_rss_does_not_leak_and_replacement_history_wins(tmp_path: Path) -> None:
    import ab_bangumi_monitor as core

    h_ambiguous = "a" * 40
    h_replaced = "b" * 40
    f_ambiguous = "Show - 01.mkv"
    f_replaced = "Show - 02.mkv"

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["bangumi"] = [
        {"id": 1, "official_title": "Show A", "season": 1, "save_path": "/downloads/title"},
        {"id": 2, "official_title": "Show B", "season": 1, "save_path": "/downloads/title"},
    ]
    case["torrents"] = []
    case["files"] = [(f_ambiguous, 3_000_000), (f_replaced, 3_000_000)]
    case["qb_torrents"] = [
        {
            "hash": h_ambiguous,
            "name": f_ambiguous,
            "state": "uploading",
            "progress": 1.0,
            "size": 3_000_000,
            "completed": 3_000_000,
            "dlspeed": 0,
            "save_path": "/downloads/title",
            "content_path": f"/downloads/title/{f_ambiguous}",
        },
        {
            "hash": h_replaced,
            "name": f_replaced,
            "state": "uploading",
            "progress": 1.0,
            "size": 3_000_000,
            "completed": 3_000_000,
            "dlspeed": 0,
            "save_path": "/downloads/title",
            "content_path": f"/downloads/title/{f_replaced}",
        },
    ]
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)

    class SharedRss:
        # Both subscriptions advertise BOTH hashes in RSS.
        def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return [
                {"episode": 1.0, "hash": h_ambiguous, "name": f_ambiguous, "url": f"https://example/{h_ambiguous}.torrent"},
                {"episode": 2.0, "hash": h_replaced, "name": f_replaced, "url": f"https://example/{h_replaced}.torrent"},
            ]

        def collection_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return []

        def single_episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return []

    builder.rss = lambda: SharedRss()
    # Explicit replacement history on sub 1 breaks the tie for h_replaced only.
    builder.replacement_sources = lambda ab: (
        [{"episode": 2.0, "hash": h_replaced, "name": f_replaced, "source_type": "replacement_history"}]
        if int(ab["id"]) == 1
        else []
    )

    items = {item["id"]: item for item in builder.build()["items"]}

    # h_ambiguous is advertised by both and claimed explicitly by neither -> stays unassigned.
    # h_replaced is explicitly claimed by sub 1 -> owned exclusively by sub 1.
    assert items[1]["qb"]["related_count"] == 1
    assert [f["name"] for f in items[1]["local"]["files"]] == [f_replaced]
    assert items[2]["qb"]["related_count"] == 0
    assert items[2]["local"]["files"] == []


# ---------------------------------------------------------------------------
# 2. Durable subscription_torrent ownership recording on download submission
# ---------------------------------------------------------------------------


def test_retry_download_from_source_persists_durable_torrent_ownership_idempotently(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        graph = graph_for(runtime)
        bangumi_id = 3945
        info_hash = "c" * 40
        rss_url = "https://mikan.example/RSS/Bangumi?bangumiId=3945"
        graph.subscription_store.upsert_rss({"id": 2_000_000_010, "url": rss_url, "name": "Show S5"})
        graph.subscription_store.upsert_bangumi({
            "id": bangumi_id,
            "official_title": "Show S5",
            "title_raw": "Show S5",
            "season": 5,
            "rss_link": rss_url,
            "save_path": "/downloads/Show",
            "deleted": 0,
        })

        submitted_task = {
            "hash": info_hash,
            "name": "[Group] Show [50][1080p]",
            "state": "downloading",
            "progress": 0.1,
            "size": 440_000_000,
            "save_path": "/downloads/Show",
            "content_path": "/downloads/Show/[Group] Show [50][1080p].mp4",
        }

        class FakeQb:
            def torrents(self) -> list[dict[str, Any]]:
                return [submitted_task]

            def resume(self, torrent_hash: str) -> None:
                pass

            def reannounce(self, torrent_hash: str) -> None:
                pass

            def force_start(self, torrent_hash: str, enabled: bool = True) -> None:
                pass

        graph.clients = replace(graph.clients, qb=FakeQb())  # type: ignore[arg-type]
        source_row = {
            "episode": 50.0,
            "hash": info_hash,
            "name": submitted_task["name"],
            "url": f"https://mikan.example/Download/{info_hash}.torrent",
            "magnet": f"magnet:?xt=urn:btih:{info_hash}",
            "source_type": "rss",
        }
        graph.download_service.rss_source_context = lambda *_args, **_kwargs: (  # type: ignore[method-assign]
            source_row,
            graph.subscription_store.bangumi_by_id(bangumi_id)[0],
        )
        graph.download_service.start_background_refresh = lambda **_kwargs: None  # type: ignore[method-assign]

        # Dry run must not persist anything.
        dry = graph.download_service.retry_download_from_source(bangumi_id, 50, dry_run=True)
        assert dry["dry_run"] is True
        assert graph.subscription_store.torrent_items() == []

        # Real call (reusing existing qB task) records durable ownership row.
        res1 = graph.download_service.retry_download_from_source(bangumi_id, 50, dry_run=False)
        assert res1["ok"] is True
        rows_after_first = graph.subscription_store.torrent_items()
        assert len(rows_after_first) == 1
        assert rows_after_first[0]["bangumi_id"] == bangumi_id
        assert rows_after_first[0]["hash"] == info_hash
        assert rows_after_first[0]["rss_id"] == 2_000_000_010

        # Repeating does not duplicate rows.
        res2 = graph.download_service.retry_download_from_source(bangumi_id, 50, dry_run=False)
        assert res2["ok"] is True
        assert len(graph.subscription_store.torrent_items()) == 1
    finally:
        runtime.close()


def test_record_submitted_torrent_failure_does_not_abort_retry() -> None:
    calls: list[tuple[Any, ...]] = []

    def failing_recorder(*args: Any) -> None:
        calls.append(args)
        raise OSError("temporary sqlite busy")

    svc = DownloadExecutionService(
        qb=lambda: None,  # type: ignore[arg-type,return-value]
        rss=lambda: None,  # type: ignore[arg-type,return-value]
        read_model=None,  # type: ignore[arg-type]
        detail=lambda *_a, **_k: {},
        filters=list,
        history_sources=lambda _ab: [],
        record_history=lambda *_a: None,
        cached_status=lambda: None,
        refresh=lambda **_k: None,
        downloader_path=lambda: "/downloads",
        record_torrent=failing_recorder,
    )
    svc.record_submitted_torrent({"id": 7}, {"name": "ep1"}, 1, "a" * 40, "/downloads/Show")
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# 3. MediaCatalogProjection playability upgrade when merging local media
# ---------------------------------------------------------------------------


def test_media_projection_merge_marks_landed_episode_playable_and_blocks_live_downgrade(tmp_path: Path) -> None:
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(tmp_path / "media"), "")
    item = repository.upsert_item(
        root["id"],
        "Show/Season 5",
        {"title": "Show Season 5", "season": 5, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(item["id"]),
        {"title": "Show Season 5", "bangumi_subject_id": 533027, "season": 5, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    # Ep 50 has a real probed playable file; Ep 51 is an unprobed preallocation placeholder.
    repository.upsert_file(
        item["id"],
        "Show - 50.mkv",
        {
            "filename": "Show - 50.mkv",
            "episode": 50.0,
            "episode_kind": "tv",
            "fingerprint": "fp-50",
            "size": 700_000_000,
            "media_info": {"codec_name": "h264", "duration": 1467.0},
        },
    )
    repository.upsert_file(
        item["id"],
        "Show - 51.mp4",
        {
            "filename": "Show - 51.mp4",
            "episode": 51.0,
            "episode_kind": "tv",
            "fingerprint": "fp-51",
            "size": 600_000_000,
            "media_info": {"height": 1080},
        },
    )
    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")

    sub_item = {
        "id": 3945,
        "title": "Show Season 5",
        "season": 5,
        "installment_kind": "tv",
        "save_path": "/downloads/Show",
        "bangumi_tv": {"subject_id": 533027, "subject": {"id": 533027}},
        "local": {"path": str(tmp_path / "other"), "paths": [str(tmp_path / "other")], "files": []},
        "episode_statuses": [
            {
                "episode": 49.0,
                "display_episode": 1.0,
                "status": "complete",
                "status_code": "downloaded",
                "status_text": "已下载",
                "playable": True,
            },
            {
                "episode": 50.0,
                "display_episode": 2.0,
                "status": "missing",
                "status_code": "missing",
                "status_text": "缺失",
                "playable": False,
            },
            {
                "episode": 51.0,
                "display_episode": 3.0,
                "status": "complete",
                "status_code": "downloaded",
                "status_text": "已下载",
                "playable": True,
            },
        ],
        "special_episode_statuses": [],
        "summary": {"expected_count": 3, "landed_count": 0},
    }

    enriched = media.enrich_catalog({"items": [sub_item]})
    merged = next(row for row in enriched["items"] if row["id"] == 3945)
    by_ep = {float(row["episode"]): row for row in merged["episode_statuses"]}

    # Ep 50 upgraded from missing/playable=False -> complete/playable=True.
    assert by_ep[50.0]["status"] == "complete"
    assert by_ep[50.0]["playable"] is True
    assert by_ep[50.0]["status_code"] == "downloaded"
    assert by_ep[50.0]["status_text"] == "已下载"

    # Ep 51 unplayable placeholder must NOT downgrade already-playable subscription row.
    assert by_ep[51.0]["status"] == "complete"
    assert by_ep[51.0]["playable"] is True

    # Live status assembly must keep Ep 50 playable even if a stale incomplete qB task exists.
    stale_qb = {
        "hash": "d" * 40,
        "name": "[Group] Show [50][1080p].mp4",
        "state": "forcedDL",
        "progress": 0.0,
        "size": 440_000_000,
        "completed": 0,
        "dlspeed": 0,
    }
    assembled = assemble_status(by_ep[50.0], [stale_qb], aggregate_qb_progress, has_live=True)
    assert assembled["status"] == "complete"
    assert assembled["playable"] is True
    assert assembled["stage"] == "complete"


# ---------------------------------------------------------------------------
# 4. Live-aware & ownership-isolated prioritize_episode and episode-downloads
# ---------------------------------------------------------------------------


def test_prioritize_episode_resolves_unindexed_live_task_and_handles_sp_and_completed(tmp_path: Path) -> None:
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        graph = graph_for(app.state.runtime)
        root = tmp_path / "downloads"
        graph.settings.downloads_host = root
        target = root / "中文番剧"
        target.mkdir(parents=True, exist_ok=True)
        alias_root = root / ".qb-aliases"
        alias_root.mkdir(exist_ok=True)
        alias = alias_root / "path-live"
        alias.symlink_to(os.path.relpath(target, alias.parent), target_is_directory=True)

        h_tv = "a" * 40
        h_sp = "b" * 40
        h_done = "c" * 40
        graph.catalog_snapshot.status_snapshot = lambda **_kwargs: {
            "items": [
                {
                    "id": 17,
                    "save_path": "/downloads/中文番剧",
                    "episode_statuses": [
                        {"episode": 5, "status": "missing", "playable": False, "qb_tasks": [], "primary_qb_hash": None},
                        {"episode": 6, "status": "complete", "playable": False, "qb_tasks": [], "primary_qb_hash": h_done},
                    ],
                    "special_episode_statuses": [
                        {"episode": 2, "status": "missing", "playable": False, "qb_tasks": [], "primary_qb_hash": None},
                    ],
                }
            ]
        }
        graph.clients.qb.torrents = lambda: [
            {
                "hash": h_tv,
                "name": "[Group] Show - 05 [1080p].mp4",
                "save_path": "/downloads/.qb-aliases/path-live",
                "state": "pausedDL",
                "progress": 0.0,
                "size": 440_000_000,
                "completed": 0,
                "priority": 135,
            },
            {
                "hash": h_sp,
                "name": "[Group] Show SP02 [1080p].mkv",
                "save_path": "/downloads/.qb-aliases/path-live",
                "state": "forcedDL",
                "progress": 0.1,
                "size": 300_000_000,
                "completed": 30_000_000,
                "priority": 80,
            },
            {
                "hash": h_done,
                "name": "[Group] Show - 06 [1080p].mkv",
                "save_path": "/downloads/.qb-aliases/path-live",
                "state": "uploading",
                "progress": 1.0,
                "size": 300_000_000,
                "completed": 300_000_000,
                "priority": 0,
            },
        ]
        prioritized_calls: list[str] = []
        resumed_calls: list[str] = []
        graph.clients.qb.top_priority = prioritized_calls.append
        graph.clients.qb.resume = resumed_calls.append

        # TV ep 5: unindexed in snapshot, present live -> 200 OK, prioritized + resumed!
        resp_tv = client.post("/api/v1/library/17/episodes/5/prioritize")
        assert resp_tv.status_code == 200, resp_tv.text
        assert resp_tv.json()["prioritized"] == [h_tv]
        assert resp_tv.json()["resumed"] == [h_tv]

        # SP ep 2: prioritized via ?kind=sp without touching TV tasks.
        resp_sp = client.post("/api/v1/library/17/episodes/2/prioritize", params={"kind": "sp"})
        assert resp_sp.status_code == 200, resp_sp.text
        assert resp_sp.json()["prioritized"] == [h_sp]
        assert resp_sp.json()["resumed"] == []

        # Completed ep 6: returns 409 and does NOT call top_priority.
        resp_done = client.post("/api/v1/library/17/episodes/6/prioritize")
        assert resp_done.status_code == 409
        assert prioritized_calls == [h_tv, h_sp]
        assert resumed_calls == [h_tv]


def test_shared_directory_live_downloads_and_prioritize_isolate_sibling_subscriptions(tmp_path: Path) -> None:
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        graph = graph_for(app.state.runtime)
        h_s1 = "1" * 40
        h_s2 = "2" * 40
        h_unknown = "9" * 40
        graph.catalog_snapshot.status_snapshot = lambda **_kwargs: {
            "items": [
                {
                    "id": 1980,
                    "save_path": "/downloads/SharedAnime",
                    "episode_statuses": [
                        {
                            "episode": 1,
                            "status": "missing",
                            "playable": False,
                            "qb_tasks": [],
                            "primary_qb_hash": None,
                            "torrent_links": [{"hash": h_s1, "name": "[S1] SharedAnime - 01"}],
                        }
                    ],
                    "special_episode_statuses": [],
                },
                {
                    "id": 2624,
                    "save_path": "/downloads/SharedAnime",
                    "episode_statuses": [
                        {
                            "episode": 1,
                            "status": "missing",
                            "playable": False,
                            "qb_tasks": [],
                            "primary_qb_hash": None,
                            "torrent_links": [{"hash": h_s2, "name": "[S2] SharedAnime S2 - 01"}],
                        },
                        {
                            "episode": 2,
                            "status": "missing",
                            "playable": False,
                            "qb_tasks": [],
                            "primary_qb_hash": None,
                            "torrent_links": [],
                        },
                    ],
                    "special_episode_statuses": [],
                },
            ]
        }
        graph.clients.qb.torrents = lambda: [
            {
                "hash": h_s1,
                "name": "[GroupA] SharedAnime - 01 [1080p].mp4",
                "save_path": "/downloads/SharedAnime",
                "state": "forcedDL",
                "progress": 0.0,
                "size": 300_000_000,
                "completed": 0,
                "priority": 144,
            },
            {
                "hash": h_s2,
                "name": "[GroupB] SharedAnime S2 - 01 [1080p].mkv",
                "save_path": "/downloads/SharedAnime",
                "state": "forcedDL",
                "progress": 0.0,
                "size": 400_000_000,
                "completed": 0,
                "priority": 148,
            },
            {
                "hash": h_unknown,
                "name": "[Unknown] SharedAnime - 02 [1080p].mkv",
                "save_path": "/downloads/SharedAnime",
                "state": "forcedDL",
                "progress": 0.0,
                "size": 500_000_000,
                "completed": 0,
                "priority": 150,
            },
        ]
        prioritized_calls: list[str] = []
        graph.clients.qb.top_priority = prioritized_calls.append

        # GET live downloads isolates S1 vs S2 even when both have episode=1 in the same folder.
        s1_dl = client.get("/api/v1/library/1980/episode-downloads", params=[("selected", "tv:1")]).json()
        assert [t["hash"] for t in s1_dl["episodes"]["tv:1"]["qb_tasks"]] == [h_s1]

        s2_dl = client.get("/api/v1/library/2624/episode-downloads", params=[("selected", "tv:1"), ("selected", "tv:2")]).json()
        assert [t["hash"] for t in s2_dl["episodes"]["tv:1"]["qb_tasks"]] == [h_s2]
        assert s2_dl["episodes"]["tv:2"]["qb_tasks"] == []

        # POST prioritize isolates S1 vs S2 and rejects unowned h_unknown.
        assert client.post("/api/v1/library/1980/episodes/1/prioritize").json()["prioritized"] == [h_s1]
        assert client.post("/api/v1/library/2624/episodes/1/prioritize").json()["prioritized"] == [h_s2]
        assert client.post("/api/v1/library/2624/episodes/2/prioritize").status_code == 409
        assert prioritized_calls == [h_s1, h_s2]


# ---------------------------------------------------------------------------
# 5. Backfill scheduler respects media-library landed episodes
# ---------------------------------------------------------------------------


def test_episode_backfill_skips_episodes_landed_in_media_library_and_ignores_virtual_items() -> None:
    persisted = {
        "items": [
            {
                "id": 3945,
                "title": "Show Season 5",
                "season": 5,
                "save_path": "/downloads/Show",
                "episode_statuses": [
                    {"episode": 50.0, "status": "missing", "official_airdate": "2026-04-17"},
                    {"episode": 52.0, "status": "missing", "official_airdate": "2026-05-01"},
                ],
            }
        ]
    }
    enriched = {
        "items": [
            {
                "id": 3945,
                "title": "Show Season 5",
                "season": 5,
                "save_path": "/downloads/Show",
                "episode_statuses": [
                    {"episode": 50.0, "status": "complete", "playable": True, "official_airdate": "2026-04-17"},
                    {"episode": 52.0, "status": "missing", "playable": False, "official_airdate": "2026-05-01"},
                ],
            },
            {
                # Unsubscribed virtual media item appended by enrich_catalog must never be backfilled.
                "id": 1_000_000_058,
                "media_item_id": 58,
                "title": "Local Only Show",
                "season": 1,
                "episode_statuses": [
                    {"episode": 1.0, "status": "missing", "official_airdate": "2025-01-01"},
                ],
            },
        ]
    }
    repo = SimpleNamespace(load_status=lambda: (persisted, 100.0), media_revision=lambda: 7)
    media_library = SimpleNamespace(enrich_cached=lambda _payload, _rev: enriched)
    runtime = SimpleNamespace(repository=repo, media_library=media_library)

    scheduler = EpisodeBackfillScheduler(runtime)
    rows = scheduler._series_rows(set())

    assert [row["bangumi_id"] for row in rows] == [3945]
    assert rows[0]["eligible_numbers"] == [52.0]
    assert rows[0]["skip_numbers"] == [50.0]


# ---------------------------------------------------------------------------
# 6. Duplicate season deduplication across subscription + shared parent folder
# ---------------------------------------------------------------------------


def test_shared_parent_folder_virtual_item_does_not_create_duplicate_season_1_entry(tmp_path: Path) -> None:
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    root = repository.migrate_legacy_root(str(root_dir), "")
    # Parent folder scraped as Season 1 (subject 296076) holding mixed files across seasons.
    parent_media = repository.upsert_item(
        root["id"],
        "SharedSeries",
        {"title": "SharedSeries", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(parent_media["id"]),
        {"title": "SharedSeries", "bangumi_subject_id": 296076, "season": 1, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    for ep in (25.0, 26.0, 54.0, 55.0):
        repository.upsert_file(
            parent_media["id"],
            f"SharedSeries - {int(ep)}.mkv",
            {
                "filename": f"SharedSeries - {int(ep)}.mkv",
                "episode": ep,
                "episode_kind": "tv",
                "fingerprint": f"fp-{int(ep)}",
                "size": 400_000_000,
                "media_info": {"codec_name": "h264", "duration": 1440.0},
            },
        )
    # Distinct Season 2 subfolder (not subscribed) must still appear in series_entries.
    s2_media = repository.upsert_item(
        root["id"],
        "SharedSeries/Season 2",
        {"title": "SharedSeries Season 2", "season": 2, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(s2_media["id"]),
        {"title": "SharedSeries Season 2", "bangumi_subject_id": 315745, "season": 2, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    repository.upsert_file(
        s2_media["id"],
        "SharedSeries S02E01.mkv",
        {
            "filename": "SharedSeries S02E01.mkv",
            "episode": 1.0,
            "episode_kind": "tv",
            "fingerprint": "fp-s2-1",
            "size": 400_000_000,
            "media_info": {"codec_name": "h264", "duration": 1440.0},
        },
    )

    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")

    shared_host_path = str(root_dir / "SharedSeries")
    sub_s1 = {
        "id": 2252,
        "title": "SharedSeries",
        "series_key": "series-shared",
        "series_title": "SharedSeries",
        "season": 1,
        "installment_kind": "tv",
        "installment_label": "第 1 季",
        "save_path": "/downloads/SharedSeries",
        "bangumi_tv": {"subject_id": 296076, "subject": {"id": 296076}},
        "local": {"path": shared_host_path, "paths": [shared_host_path], "files": []},
        "episode_statuses": [{"episode": 1.0, "status": "complete", "playable": True}],
        "special_episode_statuses": [],
        "summary": {"expected_count": 12, "landed_count": 1},
    }
    sub_s3 = {
        "id": 3129,
        "title": "SharedSeries Season 3",
        "series_key": "series-shared",
        "series_title": "SharedSeries",
        "season": 3,
        "installment_kind": "tv",
        "installment_label": "第 3 季",
        "save_path": "/downloads/SharedSeries",
        "bangumi_tv": {"subject_id": 401783, "subject": {"id": 401783}},
        "local": {"path": shared_host_path, "paths": [shared_host_path], "files": []},
        "episode_statuses": [{"episode": 25.0, "status": "complete", "playable": True}],
        "special_episode_statuses": [],
        "summary": {"expected_count": 12, "landed_count": 1},
    }

    enriched = media.enrich_catalog({"items": [sub_s1, sub_s3]})
    by_id = {row["id"]: row for row in enriched["items"]}
    entries = by_id[2252]["series_entries"]
    season1_entries = [entry for entry in entries if entry["kind"] == "tv" and entry["season"] == 1]

    # Exactly ONE Season 1 entry (the subscription 2252), never the parent-folder virtual duplicate.
    assert [entry["id"] for entry in season1_entries] == [2252]
    assert [entry["id"] for entry in entries] == [2252, 1_000_000_000 + s2_media["id"], 3129]
    # Parent virtual item carries the same deduplicated series_entries whitelist.
    assert [entry["id"] for entry in by_id[1_000_000_000 + parent_media["id"]]["series_entries"]] == [
        2252,
        1_000_000_000 + s2_media["id"],
        3129,
    ]


def test_engine_subscription_is_not_misclassified_as_virtual_media_and_distinct_subjects_survive(
    tmp_path: Path,
) -> None:
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    root = repository.migrate_legacy_root(str(root_dir), "")
    dup_media = repository.upsert_item(
        root["id"],
        "EngineShow",
        {"title": "EngineShow", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(dup_media["id"]),
        {"title": "EngineShow", "bangumi_subject_id": 634708, "season": 1, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    other_subject_media = repository.upsert_item(
        root["id"],
        "EngineShow Remake",
        {"title": "EngineShow 2026", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(other_subject_media["id"]),
        {"title": "EngineShow 2026", "bangumi_subject_id": 999999, "season": 1, "installment_kind": "tv", "metadata": {}},
        state="matched",
        confidence=1,
    )
    for item_row, name in [(dup_media, "E01.mkv"), (other_subject_media, "R01.mkv")]:
        repository.upsert_file(
            item_row["id"],
            name,
            {
                "filename": name,
                "episode": 1.0,
                "episode_kind": "tv",
                "fingerprint": f"fp-{item_row['id']}",
                "size": 400_000_000,
                "media_info": {"codec_name": "h264", "duration": 1440.0},
            },
        )

    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")

    shared_host_path = str(root_dir / "EngineShow")
    # Engine subscription (id >= 2e9) + sibling subscription sharing the same folder.
    engine_s1 = {
        "id": 2_000_000_001,
        "title": "EngineShow",
        "series_key": "series-engine",
        "series_title": "EngineShow",
        "season": 1,
        "installment_kind": "tv",
        "installment_label": "第 1 季",
        "save_path": "/downloads/EngineShow",
        "bangumi_tv": {"subject_id": 634708, "subject": {"id": 634708}},
        "local": {"path": shared_host_path, "paths": [shared_host_path], "files": []},
        "episode_statuses": [{"episode": 1.0, "status": "complete", "playable": True}],
        "special_episode_statuses": [],
        "summary": {"expected_count": 12, "landed_count": 1},
    }
    engine_s2 = {
        "id": 2_000_000_002,
        "title": "EngineShow Season 2",
        "series_key": "series-engine",
        "series_title": "EngineShow",
        "season": 2,
        "installment_kind": "tv",
        "installment_label": "第 2 季",
        "save_path": "/downloads/EngineShow",
        "bangumi_tv": {"subject_id": 634709, "subject": {"id": 634709}},
        "local": {"path": shared_host_path, "paths": [shared_host_path], "files": []},
        "episode_statuses": [{"episode": 1.0, "status": "complete", "playable": True}],
        "special_episode_statuses": [],
        "summary": {"expected_count": 12, "landed_count": 1},
    }

    enriched = media.enrich_catalog({"items": [engine_s1, engine_s2]})
    by_id = {row["id"]: row for row in enriched["items"]}
    # Engine subscription 2_000_000_001 wins over virtual duplicate 1_000_000_001; distinct subject 999999 survives.
    entry_ids = [entry["id"] for entry in by_id[2_000_000_001]["series_entries"]]
    assert 2_000_000_001 in entry_ids
    assert 2_000_000_002 in entry_ids
    assert (1_000_000_000 + dup_media["id"]) not in entry_ids
    assert (1_000_000_000 + other_subject_media["id"]) in by_id


def test_episode_parser_generalized_variants_and_boundaries() -> None:
    from ab_monitor.rules.episodes import (
        extract_decimal_episode_label,
        extract_episode_number,
        extract_special_episode_number,
    )
    from ab_monitor.rules.folder_identity import parse_media_episode

    # Season 0 (S00Exx) is always special across both parsers, never TV.
    for filename, expected in (
        ("Show - S00E01.mkv", 1),
        ("Show - S00E02 - Bonus #02.mkv", 2),
        ("Show S00E12v2 [1080p].mkv", 12),
    ):
        assert parse_media_episode(filename, 1) == (float(expected), 1, "sp"), filename
        assert extract_special_episode_number(filename) == expected, filename
        assert extract_episode_number(filename) is None, filename

    # Explicit special markers (TVSP / SP / OVA / OAD / 特别篇 / 番外篇).
    assert parse_media_episode("Show TVSP S01E01.mp4", 1) == (1.0, 1, "sp")
    assert parse_media_episode("Show OVA第1话 [DVD].mkv", 1) == (1.0, 1, "sp")
    assert parse_media_episode("Show OVA第一话 [DVD].mkv", 1) == (1.0, 1, "sp")
    assert parse_media_episode("Show - OAD 03.mp4", 1) == (3.0, 1, "sp")
    assert parse_media_episode("Show 特别篇 2.mkv", 1) == (2.0, 1, "sp")
    assert parse_media_episode("Show SP 05.5.mkv", 1) == (5.5, 1, "sp")

    # False-positive SP numbers (resolutions, years, bit depths, ranges, credits) must be rejected.
    for bogus_sp in (
        "Show SP 1080p.mkv",
        "Show OVA 2012 [BDRip].mkv",
        "Show Special 10bit.mkv",
        "Show OVA 01-10 [1080p].mkv",
        "Show SP 24fps.mkv",
        "[Group][Show][NCOP1][SP][1080P].mkv",
    ):
        assert extract_special_episode_number(bogus_sp) is None, bogus_sp
        ep, _season, _kind = parse_media_episode(bogus_sp, 1)
        assert ep is None, (bogus_sp, ep)

    # Episode 0 is never treated as a 1..N mainline TV episode.
    for zero_name in (
        "Show S01E00.mp4",
        "Show - 00.mp4",
        "Show [00][1080p].mkv",
        "Show 第0话.mkv",
        "00.mp4",
    ):
        assert parse_media_episode(zero_name, 1) == (0.0, 1, "tv"), zero_name
        assert extract_episode_number(zero_name) is None, zero_name

    # Technical tokens, audio channels, ISO dates, ranges, and extras must not be parsed as episodes.
    for non_episode in (
        "Movie (Film.2010-02-06) [BD_X264_AAC].mkv",
        "Movie.2026.1080p.NF.WEB-DL.DUAL.DDP5.1.H.264-GRP.mkv",
        "[Group] Movie [Ma10p_2160p][x265_2flac_DTS5.1_ass].mkv",
        "[Group][Show][01-10全集][1080P][HEVC-10bit].mkv",
        "01-09.mp4",
        "[Group] Show [Menu04_02][1080p].mkv",
        "[Group] Show [PV][01][1080p].mkv",
        "[Group] Show [CM01][1080p].mkv",
        "OP.mp4",
        "ED.mp4",
    ):
        assert parse_media_episode(non_episode, 1)[0] is None, non_episode
        assert extract_episode_number(non_episode) is None, non_episode

    # Real episode numbers survive even when preceded by technical brackets, ranges, or audio tags.
    assert parse_media_episode("[Group][Show][OVA][01-10全集][1080P] S01E07.mkv", 1) == (7.0, 1, "tv")
    assert extract_episode_number("[Group][Show][OVA][01-10全集][1080P] S01E07.mkv") == 7
    assert parse_media_episode("[Group][Show][10bit][05][1080p].mkv", 1) == (5.0, 1, "tv")
    assert parse_media_episode("[Group][Show][5.1][02][1080p].mkv", 1) == (2.0, 1, "tv")
    assert extract_episode_number("[Group][Show][5.1][02][1080p].mkv") == 2
    assert parse_media_episode("Show 2 - 07 [1080p].mkv", 1) == (7.0, 1, "tv")
    assert extract_episode_number("Show 2 - 07 [1080p].mkv") == 7
    assert parse_media_episode("[搬运] 某番剧 05.5 [1080p][繁中].mp4", 1) == (5.5, 1, "tv")
    assert extract_episode_number("[搬运] 某番剧 05.5 [1080p][繁中].mp4") == 5.5
    assert extract_decimal_episode_label("[搬运] 某番剧 05.5 [1080p][繁中].mp4") == "05.5"
    assert parse_media_episode("01.mp4", 1) == (1.0, 1, "tv")
    assert parse_media_episode("26.mp4", 1) == (26.0, 1, "tv")
    assert parse_media_episode("05.5.mp4", 1) == (5.5, 1, "tv")
    assert parse_media_episode("[Group] Show [01(Staff Credit Ver.)][2160p].mkv", 1) == (1.0, 1, "tv")
    assert parse_media_episode("EDENS ZERO - 05.mkv", 1) == (5.0, 1, "tv")
    assert parse_media_episode("某番剧 第七话.mkv", 1) == (7.0, 1, "tv")


def test_wrong_sp_suppressed_at_scan_and_projection_while_real_sps_preserved(tmp_path: Path) -> None:
    from ab_monitor.rules.folder_identity import classify_scanned_media_episode

    # Scan-time: credit/extra tracks in movie/ova/sp folders never get stamped episode=1.0;
    # explicit TV episode numbers in movie-named folders are not overwritten to sp.
    assert classify_scanned_media_episode("[G] Show [NCED].mp4", "", "ova", 1) == (None, 1, "sp")
    assert classify_scanned_media_episode("[G] Show [Menu04_02].mkv", "", "sp", 1) == (None, 1, "sp")
    assert classify_scanned_media_episode("[G] Show [PV][01].mkv", "PV", "movie", 1) == (None, 1, "sp")
    assert classify_scanned_media_episode("Show Final Act 2024 S01E24.mp4", "", "movie", 1) == (24.0, 1, "tv")
    assert classify_scanned_media_episode("Show Movie [BDRip].mkv", "", "movie", 1) == (1.0, 1, "sp")
    assert classify_scanned_media_episode("03.mp4", "", "sp", 1) == (3.0, 1, "tv")

    # Projection-time: legacy DB rows stamped sp without SP evidence (S01E24 on 13-ep TV,
    # unnumbered Movie on 12-ep TV, merged sibling folder) must never generate bogus SP tabs
    # or inflate landed_count.
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    root = repository.migrate_legacy_root(str(root_dir), "")
    movie_dir_item = repository.upsert_item(
        root["id"],
        "DemoMovieDir/Season 1",
        {"title": "Demo Anime S2", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(movie_dir_item["id"]),
        {
            "title": "Demo Anime S2",
            "bangumi_subject_id": 443428,
            "season": 1,
            "installment_kind": "tv",
            "metadata": {"eps": 13, "episodes": [{"episode": float(n)} for n in range(1, 14)]},
        },
        state="matched",
        confidence=1,
    )
    repository.upsert_file(
        movie_dir_item["id"],
        "Demo Final Act 2024 S01E24.mp4",
        {
            "filename": "Demo Final Act 2024 S01E24.mp4",
            "episode": 24.0,
            "episode_kind": "sp",
            "fingerprint": "fp-movie-24",
            "size": 1_500_000_000,
            "media_info": {"codec_name": "h264", "duration": 7700.0},
        },
    )
    drama_dir_item = repository.upsert_item(
        root["id"],
        "DemoDramaDir/Season 1",
        {"title": "Demo Anime S2", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(drama_dir_item["id"]),
        {
            "title": "Demo Anime S2",
            "bangumi_subject_id": 443428,
            "season": 1,
            "installment_kind": "tv",
            "metadata": {"eps": 13, "episodes": [{"episode": float(n)} for n in range(1, 14)]},
        },
        state="matched",
        confidence=1,
    )
    for ep in range(1, 9):
        repository.upsert_file(
            drama_dir_item["id"],
            f"Demo S01E{ep:02d}.mkv",
            {
                "filename": f"Demo S01E{ep:02d}.mkv",
                "episode": float(ep),
                "episode_kind": "tv",
                "fingerprint": f"fp-tv-{ep}",
                "size": 500_000_000,
                "media_info": {"codec_name": "h264", "duration": 1440.0},
            },
        )
    # Also verify real SP files remain intact and do not inflate landed_count.
    for rel_path, filename, ep_num in (
        ("[G] Demo [SP01].mkv", "[G] Demo [SP01].mkv", 1.0),
        ("Demo - S00E02.mkv", "Demo - S00E02.mkv", 2.0),
        ("迷你动画/[G] Demo Mini [03].mkv", "[G] Demo Mini [03].mkv", 3.0),
    ):
        repository.upsert_file(
            drama_dir_item["id"],
            rel_path,
            {
                "filename": filename,
                "episode": ep_num,
                "episode_kind": "sp",
                "fingerprint": f"fp-sp-{int(ep_num)}",
                "size": 100_000_000,
                "media_info": {"codec_name": "h264", "duration": 180.0},
            },
        )

    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")
    enriched = media.enrich_catalog({"items": []})
    target = next(row for row in enriched["items"] if row["id"] == 1_000_000_000 + movie_dir_item["id"])
    # No bogus SP 24; only the 3 genuine SPs appear; landed_count is 8/13 (not 9/13 or 11/13).
    assert [row["episode"] for row in target["special_episode_statuses"]] == [1.0, 2.0, 3.0]
    assert target["summary"]["landed_count"] == 8
    assert target["summary"]["expected_count"] == 13


def test_landed_count_never_overflows_expected_on_extra_recap_or_zero_episodes(tmp_path: Path) -> None:
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    root = repository.migrate_legacy_root(str(root_dir), "")

    # 1) Standalone OVA with 10 files (S01E01..S01E10) vs Bangumi eps=9 -> 9/9 (never 10/9),
    # while episode 10 stays playable in episode_statuses.
    ova_item = repository.upsert_item(
        root["id"],
        "SeriesOAD/Season 1",
        {"title": "Series OAD", "season": 1, "installment_kind": "ova"},
    )
    repository.apply_item_metadata(
        int(ova_item["id"]),
        {
            "title": "Series OAD",
            "bangumi_subject_id": 45884,
            "season": 1,
            "installment_kind": "ova",
            "metadata": {"eps": 9, "episodes": [{"episode": float(n)} for n in range(1, 10)]},
        },
        state="matched",
        confidence=1,
    )
    for ep in range(1, 11):
        repository.upsert_file(
            ova_item["id"],
            f"[Group][Series][OVA][01-10全集] S01E{ep:02d}.mkv",
            {
                "filename": f"[Group][Series][OVA][01-10全集] S01E{ep:02d}.mkv",
                "episode": float(ep),
                "episode_kind": "sp",
                "fingerprint": f"fp-ova-{ep}",
                "size": 300_000_000,
                "media_info": {"codec_name": "h264", "duration": 1440.0 if ep <= 9 else 737.0},
            },
        )

    # 2) TV show with eps=12 plus S01E00, 05.5 recap, and bundled S01E13 -> 12/12 (never 15/12).
    tv_item = repository.upsert_item(
        root["id"],
        "SeriesTV/Season 1",
        {"title": "Series TV", "season": 1, "installment_kind": "tv"},
    )
    repository.apply_item_metadata(
        int(tv_item["id"]),
        {
            "title": "Series TV",
            "bangumi_subject_id": 99001,
            "season": 1,
            "installment_kind": "tv",
            "metadata": {"eps": 12, "episodes": [{"episode": float(n)} for n in range(1, 13)]},
        },
        state="matched",
        confidence=1,
    )
    for idx, (fname, ep_val) in enumerate(
        [("Series S01E00.mkv", 0.0)]
        + [(f"Series S01E{n:02d}.mkv", float(n)) for n in range(1, 13)]
        + [("Series S01E05.5.mkv", 5.5), ("Series S01E13.mkv", 13.0)],
        start=1,
    ):
        repository.upsert_file(
            tv_item["id"],
            fname,
            {
                "filename": fname,
                "episode": ep_val,
                "episode_kind": "tv",
                "fingerprint": f"fp-tv-ovf-{idx}",
                "size": 300_000_000,
                "media_info": {"codec_name": "h264", "duration": 1440.0},
            },
        )

    # 3) Standalone SP with bare filenames 01.mp4..04.mp4 stamped as 1.0 + extra Menu/NCED -> 4/4.
    sp_item = repository.upsert_item(
        root["id"],
        "SeriesMini",
        {"title": "Series Mini", "season": 1, "installment_kind": "sp"},
    )
    repository.apply_item_metadata(
        int(sp_item["id"]),
        {
            "title": "Series Mini",
            "bangumi_subject_id": 99002,
            "season": 1,
            "installment_kind": "sp",
            "metadata": {"eps": 4, "episodes": [{"episode": float(n)} for n in range(1, 5)]},
        },
        state="matched",
        confidence=1,
    )
    for n in range(1, 5):
        repository.upsert_file(
            sp_item["id"],
            f"{n:02d}.mp4",
            {
                "filename": f"{n:02d}.mp4",
                "episode": 1.0,
                "episode_kind": "sp",
                "fingerprint": f"fp-mini-{n}",
                "size": 50_000_000,
                "media_info": {"codec_name": "h264", "duration": 180.0},
            },
        )
    repository.upsert_file(
        sp_item["id"],
        "[G] SeriesMini [NCED].mp4",
        {
            "filename": "[G] SeriesMini [NCED].mp4",
            "episode": 1.0,
            "episode_kind": "sp",
            "fingerprint": "fp-mini-nced",
            "size": 20_000_000,
            "media_info": {"codec_name": "h264", "duration": 90.0},
        },
    )

    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")
    enriched = media.enrich_catalog({"items": []})
    by_id = {row["id"]: row for row in enriched["items"]}

    ova_view = by_id[1_000_000_000 + ova_item["id"]]
    assert ova_view["summary"]["landed_count"] == 9
    assert ova_view["summary"]["expected_count"] == 9
    assert ova_view["series_entries"][0]["landed_count"] == 9
    assert 10.0 in [row["episode"] for row in ova_view["episode_statuses"] if row["playable"]]

    tv_view = by_id[1_000_000_000 + tv_item["id"]]
    assert tv_view["summary"]["landed_count"] == 12
    assert tv_view["summary"]["expected_count"] == 12
    tv_playable = [row["episode"] for row in tv_view["episode_statuses"] if row["playable"]]
    assert 0.0 in tv_playable
    assert 5.5 in tv_playable
    assert 13.0 in tv_playable

    sp_view = by_id[1_000_000_000 + sp_item["id"]]
    assert sp_view["summary"]["landed_count"] == 4
    assert sp_view["summary"]["expected_count"] == 4
    assert [row["episode"] for row in sp_view["episode_statuses"] if row["playable"]] == [1.0, 2.0, 3.0, 4.0]


def test_series_installments_sorted_by_broadcast_airdate(tmp_path: Path) -> None:
    from ab_monitor.rules.installments import annotate_series_installments, installment_airdate_sort_value

    # Pure airdate normalization & fallback boundaries.
    assert installment_airdate_sort_value({"bangumi_tv": {"subject": {"date": "2008-04-03"}}}) == (0, "2008-04-03")
    assert installment_airdate_sort_value({"bangumi_tv": {"subject": {"date": "2010-10"}}}) == (0, "2010-10-99")
    assert installment_airdate_sort_value({"year": 2012}) == (0, "2012-99-99")
    assert installment_airdate_sort_value(
        {"episode_statuses": [{"episode": 2, "official_airdate": "2011-04-15"}, {"episode": 1, "official_airdate": "2011-04-08"}]}
    ) == (0, "2011-04-08")
    assert installment_airdate_sort_value({}) == (1, "")

    # 1) Subscription-layer annotate_series_installments orders chronologically with undated last.
    sub_items = [
        {"id": 10, "title": "Chrono Show 第二季", "season": 2, "bangumi_tv": {"subject": {"date": "2010-10-05"}}, "summary": {"landed_count": 12, "expected_count": 12}},
        {"id": 20, "title": "Chrono Show", "season": 1, "bangumi_tv": {"subject": {"date": "2008-04-03"}}, "summary": {"landed_count": 26, "expected_count": 26}},
        {"id": 5, "title": "Chrono Show OVA", "season": 1, "bangumi_tv": {"subject": {"date": "2009-04-03"}}, "summary": {"landed_count": 6, "expected_count": 6}},
        {"id": 3, "title": "Chrono Show 剧场版", "season": 1, "summary": {"landed_count": 1, "expected_count": 1}},
    ]
    annotate_series_installments(sub_items)
    assert [entry["id"] for entry in sub_items[0]["series_entries"]] == [20, 5, 10, 3]

    # 2) MediaCatalogProjection._merge_series_groups orders TV + OVA + undated by broadcast airdate,
    # even when newer installments have smaller numeric IDs or share season=1.
    media = new_media_test_service()
    media.repository = repository_for(tmp_path)
    media._series_review_synced_at = float("inf")
    rows = [
        {
            "id": 1_000_000_117,
            "media_item_id": 117,
            "title": "更多 出包",
            "series_key": "series-chrono",
            "series_title": "出包",
            "season": 1,
            "installment_kind": "tv",
            "installment_label": "第 1 季",
            "bangumi_tv": {"subject_id": 8546, "subject": {"id": 8546, "date": "2010-10-05"}},
            "summary": {"landed_count": 12, "expected_count": 12},
        },
        {
            "id": 1_000_000_119,
            "media_item_id": 119,
            "title": "出包",
            "series_key": "series-chrono",
            "series_title": "出包",
            "season": 1,
            "installment_kind": "tv",
            "installment_label": "第 1 季",
            "bangumi_tv": {"subject_id": 849, "subject": {"id": 849, "date": "2008-04-03"}},
            "summary": {"landed_count": 26, "expected_count": 26},
        },
        {
            "id": 1_000_000_120,
            "media_item_id": 120,
            "title": "出包 Darkness",
            "series_key": "series-chrono",
            "series_title": "出包",
            "season": 3,
            "installment_kind": "tv",
            "installment_label": "第 3 季",
            "bangumi_tv": {"subject_id": 37694, "subject": {"id": 37694, "date": "2012-10-05"}},
            "summary": {"landed_count": 12, "expected_count": 12},
        },
        {
            "id": 1_000_000_022,
            "media_item_id": 22,
            "title": "出包 OVA",
            "series_key": "series-chrono",
            "series_title": "出包",
            "season": 1,
            "installment_kind": "ova",
            "installment_label": "OVA",
            "bangumi_tv": {"subject_id": 3325, "subject": {"id": 3325, "date": "2009-04-03"}},
            "summary": {"landed_count": 6, "expected_count": 6},
        },
        {
            "id": 1_000_000_095,
            "media_item_id": 95,
            "title": "出包 Darkness OAD",
            "series_key": "series-chrono",
            "series_title": "出包",
            "season": 1,
            "installment_kind": "ova",
            "installment_label": "OVA",
            "bangumi_tv": {"subject_id": 45884, "subject": {"id": 45884, "date": "2012-08-17"}},
            "summary": {"landed_count": 9, "expected_count": 9},
        },
    ]
    merged = media._merge_series_groups(rows)
    assert [entry["id"] for entry in merged[0]["series_entries"]] == [
        1_000_000_119,  # 2008-04-03
        1_000_000_022,  # 2009-04-03
        1_000_000_117,  # 2010-10-05
        1_000_000_095,  # 2012-08-17
        1_000_000_120,  # 2012-10-05
    ]


def _ebml_vint(value: int) -> bytes:
    length = 1
    while value >= (1 << (7 * length)) - 1:
        length += 1
    return ((1 << (7 * length)) | value).to_bytes(length, "big")


def _build_matroska(doctype: bytes, declared_payload: int, actual_payload: int, *, unknown_size: bool = False) -> bytes:
    ebml_body = bytes.fromhex("4282") + _ebml_vint(len(doctype)) + doctype
    header = bytes.fromhex("1a45dfa3") + _ebml_vint(len(ebml_body)) + ebml_body
    seg_size = b"\xff" if unknown_size else _ebml_vint(declared_payload)
    return header + bytes.fromhex("18538067") + seg_size + (b"\x00" * actual_payload)


def _mp4_box(box_type: bytes, payload: bytes, *, declared_size: int | None = None) -> bytes:
    size = (8 + len(payload)) if declared_size is None else declared_size
    return size.to_bytes(4, "big") + box_type + payload


def test_container_truncation_detects_mkv_webm_and_mp4_variants(tmp_path: Path) -> None:
    from ab_monitor.matroska_text import path_container_is_truncated
    from ab_monitor.media_storage import MediaStorageGuard

    guard = MediaStorageGuard(probe_timeout=2.0)

    # 1) Matroska & real WebM (DocType=webm)
    trunc_mkv = tmp_path / "trunc.mkv"
    trunc_mkv.write_bytes(_build_matroska(b"matroska", 2048, 512))
    full_mkv = tmp_path / "full.mkv"
    full_mkv.write_bytes(_build_matroska(b"matroska", 512, 512))
    unknown_mkv = tmp_path / "unknown.mkv"
    unknown_mkv.write_bytes(_build_matroska(b"matroska", 0, 128, unknown_size=True))

    trunc_webm = tmp_path / "trunc.webm"
    trunc_webm.write_bytes(_build_matroska(b"webm", 4096, 128))
    full_webm = tmp_path / "full.webm"
    full_webm.write_bytes(_build_matroska(b"webm", 256, 256))

    # 2) ISO BMFF (MP4 / M4V): truncated mdat, missing moov after ftyp, intact, and non-box stub
    ftyp = _mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2")
    moov = _mp4_box(b"moov", b"\x00" * 32)
    trunc_mdat_mp4 = tmp_path / "trunc_mdat.mp4"
    trunc_mdat_mp4.write_bytes(ftyp + moov + _mp4_box(b"mdat", b"\x00" * 64, declared_size=8192))
    no_moov_mp4 = tmp_path / "no_moov.mp4"
    no_moov_mp4.write_bytes(ftyp + _mp4_box(b"mdat", b"\x00" * 128))
    full_mp4 = tmp_path / "full.mp4"
    full_mp4.write_bytes(ftyp + moov + _mp4_box(b"mdat", b"\x00" * 128))
    stub_mp4 = tmp_path / "stub.mp4"
    stub_mp4.write_bytes(b"plain-test-stub-bytes")

    for bad in (trunc_mkv, trunc_webm, trunc_mdat_mp4, no_moov_mp4):
        assert path_container_is_truncated(bad), bad.name
        with pytest.raises(ValueError, match="源文件不完整"):
            guard.probe_readable(bad, timeout=2.0, check_matroska=True)

    for good in (full_mkv, unknown_mkv, full_webm, full_mp4, stub_mp4):
        assert not path_container_is_truncated(good), good.name
        guard.probe_readable(good, timeout=2.0, check_matroska=True)


def test_netdisk_file_publish_rejects_truncated_container_even_without_content_length(tmp_path: Path) -> None:
    from ab_monitor.services.netdisk_files import NetdiskFile

    out_dir = tmp_path / "downloads" / "Show"
    out_dir.mkdir(parents=True)

    # Truncated MKV with unknown total (total=0, e.g. chunked WebDAV drop) must NOT be published.
    bad_target = out_dir / "Show [SP01].mkv"
    bad_transfer = NetdiskFile(bad_target, "quark-src", expected=0)
    with bad_transfer.open_part(0, {"ETag": '"etag-bad"'}) as fh:
        fh.write(_build_matroska(b"matroska", 8192, 256))
    with pytest.raises(OSError, match="容器校验失败"):
        bad_transfer.publish(total=0)
    assert not bad_target.exists()

    # Intact WebM publishes cleanly.
    good_target = out_dir / "Show [SP02].webm"
    good_transfer = NetdiskFile(good_target, "quark-src", expected=0)
    with good_transfer.open_part(0, {"ETag": '"etag-good"'}) as fh:
        fh.write(_build_matroska(b"webm", 256, 256))
    published = good_transfer.publish(total=0)
    assert published > 0
    assert good_target.exists()


def test_truncated_media_excluded_from_scan_catalog_and_playback_candidates(tmp_path: Path) -> None:
    from ab_monitor.catalog.scanning import scan_files
    from ab_monitor.playback.sources import PlaybackSourcesService

    # 1) Subscription folder scan marks truncated MKV as completed=False, truncated=True.
    sub_dir = tmp_path / "sub_show"
    sub_dir.mkdir()
    bad_sub_mkv = sub_dir / "Show - 01.mkv"
    bad_sub_mkv.write_bytes(_build_matroska(b"matroska", 4_000_000, 2_100_000))
    good_sub_mkv = sub_dir / "Show - 02.mkv"
    good_sub_mkv.write_bytes(_build_matroska(b"matroska", 2_100_000, 2_100_000))
    scanned = scan_files(sub_dir, {}, {})
    by_name = {row["name"]: row for row in scanned["files"]}
    assert by_name["Show - 01.mkv"]["completed"] is False
    assert by_name["Show - 01.mkv"].get("truncated") is True
    assert by_name["Show - 02.mkv"]["completed"] is True
    assert not by_name["Show - 02.mkv"].get("truncated")

    # 2) MediaLibrary projection treats media_info.truncated=True as unplayable (not in SP/TV complete),
    #    while intact siblings remain playable.
    repository = repository_for(tmp_path)
    root_dir = tmp_path / "media"
    show_dir = root_dir / "Show"
    show_dir.mkdir(parents=True)
    sp1_path = show_dir / "Show [SP01].mkv"
    sp1_path.write_bytes(_build_matroska(b"matroska", 4096, 256))
    sp2_path = show_dir / "Show [SP02].mkv"
    sp2_path.write_bytes(_build_matroska(b"matroska", 256, 256))

    root = repository.migrate_legacy_root(str(root_dir), "")
    item = repository.upsert_item(root["id"], "Show", {"title": "Show", "season": 1, "installment_kind": "tv"})
    repository.apply_item_metadata(
        int(item["id"]),
        {"title": "Show", "bangumi_subject_id": 2617, "season": 1, "installment_kind": "tv", "metadata": {"eps": 1}},
        state="matched",
        confidence=1,
    )
    repository.upsert_file(
        item["id"],
        "Show [SP01].mkv",
        {
            "filename": "Show [SP01].mkv",
            "episode": 1.0,
            "episode_kind": "sp",
            "fingerprint": "fp-sp1",
            "size": sp1_path.stat().st_size,
            "media_info": {"codec_name": "h264", "duration": 94.93, "truncated": True},
        },
    )
    repository.upsert_file(
        item["id"],
        "Show [SP02].mkv",
        {
            "filename": "Show [SP02].mkv",
            "episode": 2.0,
            "episode_kind": "sp",
            "fingerprint": "fp-sp2",
            "size": sp2_path.stat().st_size,
            "media_info": {"codec_name": "h264", "duration": 61.3},
        },
    )
    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")
    enriched = media.enrich_catalog({"items": []})
    view = next(row for row in enriched["items"] if row["id"] == 1_000_000_000 + item["id"])
    assert [row["episode"] for row in view["special_episode_statuses"]] == [2.0]

    # 3) PlaybackSourceService skips truncated candidate even if completed flag were stale True.
    stale_item = {
        **view,
        "local": {
            "paths": [str(show_dir)],
            "files": [
                {
                    "name": "Show [SP01].mkv",
                    "relative": "Show [SP01].mkv",
                    "path_relative": "Show [SP01].mkv",
                    "scan_path_index": 0,
                    "episode": 1.0,
                    "episode_kind": "sp",
                    "kind": "video",
                    "completed": True,
                    "media_info": {"codec_name": "h264", "duration": 94.93, "truncated": True},
                },
            ],
        },
    }
    sources = PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=root_dir, path_aliases={}),
        status=lambda _item_id: stale_item,
        refresh=lambda **_kwargs: None,
        validator=lambda _p: True,
    )
    assert sources.video_candidates_for_item(stale_item, 1.0, "sp") == []



