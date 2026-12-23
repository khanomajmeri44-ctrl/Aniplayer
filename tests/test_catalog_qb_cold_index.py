import hashlib
import time
from dataclasses import replace

import pytest
from ab_monitor.catalog.library_file_visibility import QB_INDEX_EVIDENCE
from ab_monitor.catalog.root_scan import scan_file_stamp
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_metadata_callers import config_for


@pytest.mark.parametrize("configured", ["none", "env-url", "env-credentials"])
def test_first_local_scan_distinguishes_default_qb_suggestion_from_a_configured_client(
    tmp_path, monkeypatch, configured,
):
    default_url = "http://127.0.0.1:8080"
    for name in ("AB_MONITOR_QB_URL", "AB_MONITOR_QB_USERNAME", "AB_MONITOR_QB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    if configured == "env-url":
        monkeypatch.setenv("AB_MONITOR_QB_URL", default_url)
    if configured == "env-credentials":
        monkeypatch.setenv("AB_MONITOR_QB_USERNAME", "fixture-owner")
        monkeypatch.setenv("AB_MONITOR_QB_PASSWORD", "fixture-only")
    directory = tmp_path / "media" / "Local Show"
    directory.mkdir(parents=True)
    (directory / "Local Show S01E01.mp4").write_bytes(b"local indexed bytes")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(directory.parent))

    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).is_success
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        monkeypatch.setattr(runtime, "media_catalog", replace(
            runtime.media_catalog, video_metadata=lambda _path: {"codec_name": "h264", "duration": 100},
        ))
        library = runtime.media_library
        monkeypatch.setattr(library, "scrape_item", lambda *_args, **_kwargs: None)
        [root] = library.repository.list_roots()
        assert library.scan_root(root["id"])["files"] == 1
        [item] = library.repository.list_items()
        identifier = 1_000_000_000 + item["id"]
        route = f"/api/video?bangumi_id={identifier}&episode=1&file=0"
        headers = {"Range": "bytes=0-4"}
        first = client.get(route, headers=headers)
        if configured != "none":
            assert first.status_code == 404
            return
        assert first.status_code == 206, first.text
        assert first.content == b"local"
        catalog = client.get("/api/v1/catalog")
        assert catalog.is_success, catalog.text
        assert any(row["id"] == identifier for row in catalog.json()["items"])
        episodes = client.get(f"/api/v1/library/{identifier}/episodes")
        assert episodes.is_success and episodes.json()["items"][0]["playable"] is True

        # The effective displayed address stays the same while the saved
        # connection changes whether this library must wait for qB evidence.
        configured_response = client.post("/api/settings", json={"services": {"qb_url": default_url}})
        assert configured_response.is_success, configured_response.text
        assert configured_response.json()["services"]["effective_qb_url"] == default_url
        assert client.get(route, headers=headers).status_code == 404
        cleared = client.post("/api/settings", json={"services": {"qb_url": ""}})
        assert cleared.is_success, cleared.text
        assert cleared.json()["services"]["effective_qb_url"] == default_url
        recovered = client.get(route, headers=headers)
        assert recovered.status_code == 206 and recovered.content == b"local"


def index_file(repository, item_id, path, episode, content=b"xxxx"):
    path.write_bytes(content)
    observed = path.stat()
    fingerprint = hashlib.sha1(scan_file_stamp(path.name, observed).encode("utf-8")).hexdigest()
    repository.upsert_file(item_id, path.name, {
        "episode": episode, "filename": path.name, "size": observed.st_size,
        "mtime_ns": observed.st_mtime_ns, "fingerprint": fingerprint,
        "media_info": {"codec_name": "h264", "duration": 100},
    })


@pytest.mark.parametrize("legacy_snapshot", [False, True])
def test_qb_cold_index_waits_for_inventory_and_keeps_last_confirmed_versions(tmp_path, monkeypatch, legacy_snapshot):
    managed = tmp_path / "managed"
    local_only = tmp_path / "local"
    managed.mkdir()
    local_only.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(managed))
    monkeypatch.setenv("AB_MONITOR_QB_URL", "http://127.0.0.1:9")

    with TestClient(create_app(config_for(tmp_path / "app"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        monkeypatch.setattr(snapshot, "process_queue", lambda _limit: {})
        monkeypatch.setattr(snapshot, "notify", lambda _payload: None)
        monkeypatch.setattr(graph.catalog_builder.seed, "load_ab", lambda: ([], [], []))
        monkeypatch.setattr(graph.catalog_builder.seed, "overrides", lambda: {})
        library = runtime.media_library
        repository = library.repository
        main_root = next(row for row in repository.list_roots() if row["is_primary"])
        local_root = repository.create_root({"name": "Local", "host_path": str(local_only)})
        main_item = repository.upsert_item(main_root["id"], ".", {"title": "Managed"})
        local_item = repository.upsert_item(local_root["id"], ".", {"title": "Local"})
        known = managed / "Show E01.mkv"
        index_file(repository, main_item["id"], known, 1)
        index_file(repository, local_item["id"], local_only / "Show E01.mkv", 1)

        def stream(item, episode=1):
            return client.get(
                f"/api/video?bangumi_id={1_000_000_000 + item['id']}&episode={episode}&file=0",
                headers={"Range": "bytes=0-3"},
            )

        if legacy_snapshot:
            runtime.repository.save_status({"ok": True, "items": []}, time.time())
            assert snapshot.try_adopt_persisted_status()
        else:
            assert not snapshot.latest_status

        def unavailable(_path):
            raise OSError("controlled qB disconnect")

        monkeypatch.setattr(graph.clients.qb, "get_json", unavailable)
        snapshot._refresh_worker(False)
        assert "controlled qB disconnect" in snapshot.last_refresh_error
        assert stream(main_item).status_code == 404
        assert stream(local_item).status_code == 206

        configured_qb = graph.settings.qb_url
        graph.settings.qb_url = ""
        assert stream(main_item).status_code == 206
        graph.settings.qb_url = configured_qb
        assert stream(main_item).status_code == 404

        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [] if path.endswith("/info") else {})
        snapshot._refresh_worker(False)
        assert snapshot.last_refresh_error is None
        assert runtime.repository.load_status()[0][QB_INDEX_EVIDENCE]["versions"]
        assert QB_INDEX_EVIDENCE not in snapshot.status_snapshot()
        assert stream(main_item).content == b"xxxx"
        index_file(repository, main_item["id"], managed / "Show E02.mkv", 2)
        monkeypatch.setattr(graph.clients.qb, "get_json", unavailable)
        snapshot._refresh_worker(False)
        assert stream(main_item).status_code == 206
        assert stream(main_item, 2).status_code == 404
        known.write_bytes(b"yyyy")
        assert stream(main_item).status_code == 404
        assert stream(local_item).status_code == 206

        index_file(repository, main_item["id"], known, 1, b"yyyy")
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [] if path.endswith("/info") else {})
        snapshot._refresh_worker(False)
        assert stream(main_item).content == b"yyyy"
        assert stream(main_item, 2).status_code == 206

        task = {
            "hash": "a" * 40, "state": "pausedDL", "progress": 0.75,
            "content_path": "/downloads/Show E02.mkv", "save_path": "/downloads",
        }
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [task] if path.endswith("/info") else {})
        snapshot._refresh_worker(False)
        assert stream(main_item).status_code == 206
        assert stream(main_item, 2).status_code == 404

        graph.settings.qb_url = "http://127.0.0.1:19"
        assert stream(main_item).status_code == 404
        assert stream(local_item).status_code == 206
        graph.settings.qb_url = ""
        assert stream(main_item, 2).status_code == 404
