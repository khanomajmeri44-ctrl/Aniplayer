"""A primary-root switch must preserve ownership of existing qB downloads."""
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from ab_monitor.rules.paths import host_path_from_container, qb_file_entries
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_catalog_qb_cold_index import index_file
from test_metadata_callers import config_for


@pytest.mark.parametrize("writer", ["old-downloads", "nested-new"])
def test_qb_writer_keeps_its_registered_root_after_primary_switch(tmp_path: Path, monkeypatch, writer: str) -> None:
    old = (tmp_path / "old").resolve()
    new = (tmp_path / "new").resolve()
    old.mkdir()
    new.mkdir()
    old_prefix, new_prefix = ("/downloads", "/archive") if writer == "old-downloads" else ("/media", "/media/new")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(old))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", old_prefix)
    monkeypatch.setenv("AB_MONITOR_QB_URL", "http://127.0.0.1:9")

    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).is_success
        graph = graph_for(client.app.state.runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        monkeypatch.setattr(snapshot, "process_queue", lambda _limit: {})
        monkeypatch.setattr(snapshot, "notify", lambda _payload: None)
        monkeypatch.setattr(graph.catalog_builder.seed, "load_ab", lambda: ([], [], []))
        monkeypatch.setattr(graph.catalog_builder.seed, "overrides", lambda: {})
        repository = client.app.state.runtime.media_library.repository
        [primary] = repository.list_roots()
        secondary = repository.create_root({"name": "Next root", "host_path": str(new), "downloader_path": new_prefix})
        filename = "Show S01E01.mp4"
        items = []
        for root, directory, content in ((primary, old, b"original-root"), (secondary, new, b"new-root-video")):
            item = repository.upsert_item(root["id"], ".", {"title": root["name"]})
            index_file(repository, item["id"], directory / filename, 1, content)
            items.append(item)

        switched = client.patch(f"/api/v1/media-roots/{secondary['id']}", json={"is_primary": True})
        assert switched.is_success, switched.text
        assert repository.get_root(primary["id"])["downloader_path"] == old_prefix
        assert graph.settings.downloads_host == new

        writing = old_prefix if writer == "old-downloads" else new_prefix
        torrent = {
            "hash": "a" * 40, "state": "pausedDL", "progress": 0.75,
            "content_path": f"{writing}/{filename}", "save_path": writing,
        }
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [torrent] if path.endswith("/info") else {})
        snapshot._refresh_worker(False)
        assert snapshot.last_refresh_error is None

        def stream(item: dict):
            return client.get(
                f"/api/video?bangumi_id={1_000_000_000 + item['id']}&episode=1&file=0",
                headers={"Range": "bytes=0-2"},
            )

        former, current = map(stream, items)
        if writer == "old-downloads":
            assert (former.status_code, current.status_code) == (404, 206)
            assert current.content == b"new"
        else:
            assert (former.status_code, current.status_code) == (206, 404)
            assert former.content == b"ori"

        # Live qB operations must read the same mounts as the catalog build.
        assert host_path_from_container(graph.settings, f"{old_prefix}/{filename}") == old / filename
        assert host_path_from_container(graph.settings, f"{new_prefix}/{filename}") == new / filename
        expected = old if writer == "old-downloads" else new
        lookup = graph.settings.media_download_mounts_provider
        lookups = []

        def capture_mounts():
            lookups.append(True)
            return lookup()

        monkeypatch.setattr(graph.settings, "media_download_mounts_provider", capture_mounts)
        files = [
            {"name": filename, "size": 100, "progress": 0.75},
            {"name": "Other E02.mp4", "size": 100, "progress": 0.75},
        ]
        assert [Path(entry["_host_path"]) for entry in qb_file_entries(graph.settings, torrent, files)] == [
            expected / row["name"] for row in files
        ]
        assert len(lookups) == 1

        if writer == "old-downloads":
            alias = old / ".qb-aliases"
            alias.mkdir()
            (alias / "existing").symlink_to(old, target_is_directory=True)
            repository.patch_root(primary["id"], {"enabled": False})
            assert host_path_from_container(graph.settings, f"/downloads/.qb-aliases/existing/{filename}") == old / filename
            snapshot._refresh_worker(False)
            assert not stream(items[0]).is_success
            assert stream(items[1]).content == b"new"


def test_catalog_refresh_does_not_publish_after_registered_download_mount_changes(tmp_path: Path, monkeypatch) -> None:
    library_path = (tmp_path / "primary").resolve()
    archive = (tmp_path / "archive").resolve()
    library_path.mkdir()
    archive.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(library_path))
    monkeypatch.setenv("AB_MONITOR_QB_URL", "http://127.0.0.1:9")

    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        monkeypatch.setattr(snapshot, "process_queue", lambda _limit: {})
        monkeypatch.setattr(snapshot, "notify", lambda _payload: None)
        monkeypatch.setattr(graph.catalog_builder.seed, "load_ab", lambda: ([], [], []))
        monkeypatch.setattr(graph.catalog_builder.seed, "overrides", lambda: {})
        repository = runtime.media_library.repository
        root = repository.create_root({"name": "Archive", "host_path": str(archive), "downloader_path": "/previous"})
        monkeypatch.setattr(graph.clients.qb, "get_json", lambda path: [] if path.endswith("/info") else {})
        snapshot._refresh_worker(False)
        previous = runtime.repository.load_status()
        assert previous and snapshot.last_refresh_error is None

        def change_mapping(path):
            if path.endswith("/info"):
                repository.patch_root(root["id"], {"downloader_path": "/changed"})
                return []
            return {}

        monkeypatch.setattr(graph.clients.qb, "get_json", change_mapping)
        snapshot._refresh_worker(False)
        assert "媒体目录映射已变化" in snapshot.last_refresh_error
        assert runtime.repository.load_status() == previous
