import pytest
from catalog_build_parity_scenarios import cases, make_environment
from runtime_test_support import graph_for
from test_catalog_build_domain import make_builder


@pytest.mark.parametrize("failed_details", [[], OSError("qB temporarily unavailable"), [None]])
def test_uncertain_flat_torrent_contents_keep_previous_catalog(tmp_path, failed_details):
    from catalog_snapshot_parity_scenarios import SnapshotStore
    from test_catalog_snapshot_domain import make_service

    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    filename = "Show [01] Flat.mkv"
    case["files"] = [(filename, 3_000_000)]
    task = case["qb_torrents"][0]
    task.update(content_path=task["save_path"], state="pausedDL", progress=0.5)
    contents = [{"index": 0, "name": filename, "size": 3_000_000, "progress": 0.5, "priority": 1}]
    case["qb_files"] = contents
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    store = SnapshotStore()
    previous = {"items": [{"id": 1, "local": {"files": [{"name": filename, "completed": False}]}}]}
    store.save(previous, 1)
    snapshot = make_service(store, builder=builder.build)
    env.providers.case["qb_files"] = failed_details

    snapshot._refresh_worker(False)
    assert snapshot.latest_status == previous
    assert store.load()[0] == previous
    assert "文件列表" in (snapshot.last_refresh_error or "")

    env.providers.case["qb_files"] = contents
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error is None
    assert snapshot.latest_status["items"][0]["local"]["files"][0]["completed"] is False


def test_runtime_refuses_malformed_qb_inventory_instead_of_publishing_empty(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.configuration.patch_services({"qb_url": "http://queue.example.test"})
        runtime.refresh_proxy()
        graph = graph_for(runtime)
        builder = runtime.catalog_builder
        monkeypatch.setattr(builder.seed, "load_ab", lambda: ([], [], []))
        monkeypatch.setattr(builder.seed, "overrides", lambda: {})
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda _path: {"error": "temporary gateway response"})
        with pytest.raises(RuntimeError, match="invalid torrent inventory"):
            builder.build()
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [] if path.endswith("/info") else {})
        assert builder.build()["totals"]["qb_total"] == 0
    finally:
        runtime.close()


def test_unrelated_flat_torrent_does_not_block_catalog_refresh(tmp_path):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["qb_torrents"][0].update(
        save_path="/unrelated", content_path="/unrelated", state="pausedDL", progress=0.5,
    )
    case["qb_files"] = OSError("unrelated qB file read")
    env = make_environment(core, case, tmp_path)
    env.core = core
    result = make_builder(env).build()
    assert len(result["items"]) == 1
    assert env.providers.counts.get("qb_files", 0) == 0


def test_runtime_uses_enabled_secondary_root_to_check_qb_subdirectories(tmp_path, monkeypatch):
    from ab_monitor.catalog.library_file_visibility import blocked_library_videos
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.configuration.patch_services({"qb_url": "http://queue.example.test"})
        runtime.refresh_proxy()
        graph = graph_for(runtime)
        builder = runtime.catalog_builder
        root = tmp_path / "another-mount"
        root.mkdir()
        runtime.media_library.repository.create_root({
            "name": "Secondary", "host_path": str(root), "downloader_path": "/extra-downloads",
        })
        pending = root / "Season" / "Episode 1.mkv"
        monkeypatch.setattr(builder.seed, "load_ab", lambda: ([], [], []))
        monkeypatch.setattr(builder.seed, "overrides", lambda: {})
        task = {
            "hash": "a" * 40, "state": "pausedDL", "progress": 0.75, "size": 3_000_000,
            "save_path": "/extra-downloads", "content_path": "/extra-downloads/Season",
        }
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [task] if path.endswith("/info") else {})

        class QbFiles:
            def torrent_files(self, info_hash):
                assert info_hash == task["hash"]
                return [
                    {"name": "Season/Episode 1.mkv", "size": 3_000_000, "progress": 0.75, "index": 0},
                    {"name": "Season/Episode 2.mkv", "size": 3_000_000, "progress": 1.0, "index": 1},
                ]

        monkeypatch.setattr(builder, "fresh_qb", QbFiles)
        visibility = blocked_library_videos(builder.build())
        assert visibility.blocks(pending)
        assert not visibility.blocks(pending.with_name("Episode 2.mkv"))

        task.update(state="metaDL", progress=0.0, size=0)
        assert not blocked_library_videos(builder.build()).blocks(pending)
    finally:
        runtime.close()
