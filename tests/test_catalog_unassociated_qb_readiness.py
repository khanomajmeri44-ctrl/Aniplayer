from pathlib import Path

import pytest
from ab_monitor.catalog.library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
)
from capability_test_support import new_media_test_service
from catalog_build_parity_scenarios import cases, make_environment
from runtime_test_support import graph_for
from test_catalog_build_domain import make_builder
from test_catalog_item_startup import snapshot_for
from test_media_library import repository_for


@pytest.mark.parametrize(("layout", "qb_state", "progress", "file_list"), [
    ("direct", "downloading", 0.5, "valid"),
    ("direct", "downloading", 0.9995, "valid"),
    ("direct", "moving", 1.0, "valid"),
    ("flat", "pausedDL", 0.5, "valid"),
    ("flat", "pausedDL", 0.9995, "valid"),
    ("foldered", "pausedDL", 0.5, "valid"),
    ("foldered", "checkingUP", 1.0, "valid"),
    ("foldered", "moving", 1.0, "valid"),
    ("foldered", "moving", 1.0, "unavailable"),
    ("foldered", "pausedDL", 0.5, "invalid"),
])
def test_unassociated_qb_file_is_hidden_until_ready(tmp_path, layout, qb_state, progress, file_list):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for

    import ab_bangumi_monitor as core

    pending = "Show [01] pending.mkv"
    sibling = "Show [02] independent.mkv"
    bundled = "Show [03] finished.mkv"
    if layout == "foldered":
        pending = f"bundle/{pending}"
        bundled = f"bundle/{bundled}"
    case = next(row for row in cases() if row["name"] == "active-downloading")
    task = case["qb_torrents"][0]
    content_path = {
        "direct": f"/downloads/title/{pending}",
        "flat": "/downloads/title",
        "foldered": "/downloads/title/bundle",
    }[layout]
    task.update(content_path=content_path, progress=progress, state=qb_state)
    contents = [{"name": pending, "size": 3_000_000, "progress": progress, "index": 0, "priority": 1}]
    filenames = [pending, sibling]
    if layout == "foldered":
        filenames.append(bundled)
        contents.append({"name": bundled, "size": 3_000_000, "progress": 1.0, "index": 1, "priority": 1})
    case["qb_files"] = {
        "valid": contents,
        "unavailable": OSError("qB file list unavailable"),
        "invalid": [{**contents[0], "progress": float("nan")}, *contents[1:]],
    }[file_list]
    case.update(bangumi=[], torrents=[], files=[(name, 3_000_000) for name in filenames])
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(tmp_path / "media"), "/downloads")
    indexed = repository.upsert_item(root["id"], "title", {"title": "Show"})
    for episode, filename in enumerate(filenames, 1):
        repository.upsert_file(indexed["id"], filename, {
            "filename": Path(filename).name, "episode": episode, "fingerprint": filename,
            "size": 3_000_000, "media_info": {"codec_name": "h264", "duration": 100},
        })
    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")
    snapshot = snapshot_for(media)
    snapshot.latest_status = builder.build()
    assert snapshot.latest_status["items"] == []
    if file_list != "valid":
        assert snapshot.latest_status[BLOCKED_LIBRARY_DIRECTORY_KEYS]
    public = snapshot.status_snapshot()
    assert BLOCKED_LIBRARY_VIDEO_KEYS not in public and BLOCKED_LIBRARY_DIRECTORY_KEYS not in public
    virtual_id = 1_000_000_000 + indexed["id"]

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / "media"
        graph.playback_sources._status = snapshot.status_item_by_id
        graph.playback_sources._refresh = lambda **_: None
        route = f"/api/video?bangumi_id={virtual_id}&file=0"
        headers = {"Range": "bytes=0-3"}
        response = client.get(route + "&episode=1", headers=headers)
        assert response.status_code == 404
        assert client.get(route + "&episode=2", headers=headers).status_code == 206
        if layout == "foldered":
            child = client.get(route + "&episode=3", headers=headers)
            assert child.status_code == (206 if qb_state == "pausedDL" and file_list == "valid" else 404)
        if qb_state == "pausedDL" and file_list == "invalid":
            env.providers.case["qb_files"] = contents
            snapshot.latest_status = builder.build()
            snapshot.latest_status_ts += 1
            assert BLOCKED_LIBRARY_DIRECTORY_KEYS not in snapshot.latest_status
            assert client.get(route + "&episode=1", headers=headers).status_code == 404
            assert client.get(route + "&episode=3", headers=headers).status_code == 206

        task.update(progress=1.0, state="uploading")
        contents[0]["progress"] = 1.0
        env.providers.case["qb_files"] = contents
        snapshot.latest_status = builder.build()
        snapshot.latest_status_ts += 1
        ready = client.get(route + "&episode=1", headers=headers)
        assert (ready.status_code, ready.content) == (206, b"xxxx")
    assert len(repository.files_for_item(indexed["id"])) == len(filenames)
