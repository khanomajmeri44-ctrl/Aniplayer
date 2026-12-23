import hashlib
import time
from types import SimpleNamespace

import pytest
from ab_monitor.catalog.root_scan import scan_file_stamp
from ab_monitor.main import create_app
from catalog_build_parity_scenarios import cases, make_environment
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_catalog_build_domain import make_builder
from test_metadata_callers import config_for


@pytest.mark.parametrize("ready_layout", ["file", "folder"])
@pytest.mark.parametrize("ready_first", [False, True])
@pytest.mark.parametrize("moving_root_alias", [False, True])
def test_subscription_waits_when_another_task_has_an_unchecked_claim(tmp_path, ready_layout, ready_first, moving_root_alias):
    import ab_bangumi_monitor as core

    case = next(row for row in cases() if row["name"] == "active-downloading")
    affected = "bundle/Show [01] shared.mkv"
    separate = "Show [02] independent.mkv"
    case["files"] = [(name, 3_000_000) for name in (affected, separate)]
    ready = case["qb_torrents"][0]
    ready.update(
        progress=1.0, state="uploading",
        content_path="/downloads/title/" + (affected if ready_layout == "file" else "bundle"),
    )
    moving = {**ready, "hash": "b" * 40, "state": "moving", "content_path": "/downloads/title/bundle"}
    case["qb_torrents"] = [ready, moving] if ready_first else [moving, ready]
    case["qb_files"] = OSError("controlled missing file list")
    env = make_environment(core, case, tmp_path)
    env.core = core
    if moving_root_alias:
        alias = tmp_path / "download alias"
        alias.symlink_to(tmp_path / "media", target_is_directory=True)
        env.monitor.settings.path_aliases = {"/alternate": str(alias)}
        moving.update(save_path="/alternate/title", content_path="/alternate/title/bundle")
    builder = make_builder(env)
    payload = builder.build()
    [item] = payload["items"]

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / "media"
        current_item = item
        graph.playback_sources._status = lambda _: current_item
        graph.playback_sources._refresh = lambda **_: None
        headers = {"Range": "bytes=0-3"}
        route = "/api/video?bangumi_id=1&file=0"
        assert client.get(route + "&episode=2", headers=headers).status_code == 206
        assert client.get(route + "&episode=1", headers=headers).status_code == 404
        assert item["summary"]["local_completed_video_count"] == 1
        assert item["episode_statuses"][0]["playable"] is False

        moving.update(state="pausedDL", progress=0.5)
        env.providers.case["qb_files"] = [
            {"name": separate, "size": 3_000_000, "progress": 0.5, "index": 0},
        ]
        [current_item] = builder.build()["items"]
        assert client.get(route + "&episode=1", headers=headers).status_code == 404
        assert client.get(route + "&episode=2", headers=headers).status_code == 206

        env.providers.case["qb_files"] = [
            {"name": "bundle/Show [03] different.mkv", "size": 3_000_000, "progress": 0.5, "index": 0},
        ]
        [current_item] = builder.build()["items"]
        response = client.get(route + "&episode=1", headers=headers)
        assert (response.status_code, response.content) == (206, b"xxxx")


@pytest.mark.parametrize("shared_root_alias", [False, True])
def test_verified_bundle_paths_do_not_claim_another_subscriptions_video(tmp_path, shared_root_alias):
    import ab_bangumi_monitor as core

    case = next(row for row in cases() if row["name"] == "active-downloading")
    first = "bundle/Show [01] first.mkv"
    second = "bundle/Show [01] second.mkv"
    case["files"] = [(name, 3_000_000) for name in (first, second)]
    task = case["qb_torrents"][0]
    task.update(progress=1.0, state="uploading", content_path="/downloads/title/bundle")
    other = {**task, "hash": "b" * 40}
    case["qb_torrents"].append(other)
    case["torrents"].append({**case["torrents"][0], "id": 2, "bangumi_id": 2, "qb_hash": other["hash"]})
    case["bangumi"] = [
        {"id": 1, "official_title": "First", "season": 1, "save_path": "/downloads/title"},
        {"id": 2, "official_title": "Second", "season": 1, "save_path": "/downloads/title"},
    ]
    manifests = {task["hash"]: first, other["hash"]: second}
    env = make_environment(core, case, tmp_path)
    env.core = core
    if shared_root_alias:
        alias = tmp_path / "downloads alias"
        alias.symlink_to(tmp_path / "media", target_is_directory=True)
        env.monitor.settings.path_aliases = {"/other": str(alias)}
        case["bangumi"][1]["save_path"] = "/other/title"
        other.update(save_path="/other/title", content_path="/other/title/bundle")
    builder = make_builder(env)
    builder.fresh_qb = lambda: SimpleNamespace(torrent_files=lambda digest: [
        {"name": manifests[digest], "size": 3_000_000, "progress": 1.0, "index": 0},
    ])
    items = {item["id"]: item for item in builder.build()["items"]}
    for identifier, filename in ((1, first), (2, second)):
        rows = items[identifier]["local"]["files"]
        assert [row["path_relative"] for row in rows if row["completed"]] == [filename]


@pytest.mark.parametrize("priority", [0, 1])
@pytest.mark.parametrize("ready_first", [False, True])
def test_exact_overlap_distinguishes_skipped_files_from_incomplete_downloads(tmp_path, priority, ready_first):
    import ab_bangumi_monitor as core

    case = next(row for row in cases() if row["name"] == "active-downloading")
    affected = "bundle/Shared [01].mkv"
    case["files"] = [(affected, 3_000_000)]
    ready = case["qb_torrents"][0]
    ready.update(progress=1.0, state="uploading", content_path=f"/downloads/title/{affected}")
    bundle = {
        **ready, "hash": "b" * 40, "progress": 0.5, "state": "pausedDL",
        "content_path": "/downloads/title/bundle",
    }
    case["qb_torrents"] = [ready, bundle] if ready_first else [bundle, ready]
    case["qb_files"] = [{"name": affected, "size": 3_000_000, "progress": 0.2, "index": 0, "priority": priority}]
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    payload = builder.build()
    [file] = payload["items"][0]["local"]["files"]
    assert file["completed"] is (priority == 0)

    # A skipped row alone must not authorize a preallocated file.
    env.providers.case["qb_torrents"] = [bundle]
    [file] = builder.build()["items"][0]["local"]["files"]
    assert not file["completed"]


@pytest.mark.parametrize("state, priority, expected", [("stalledDL", 0, 206), ("stalledDL", 1, 404), ("moving", 0, 404)])
@pytest.mark.parametrize("ready_first", [False, True])
def test_qb_claims_for_one_file_follow_a_configured_root_alias(tmp_path, monkeypatch, state, priority, expected, ready_first):
    import ab_bangumi_monitor as core

    case = next(row for row in cases() if row["name"] == "active-downloading")
    affected = "bundle/Shared [01].mkv"
    independent = "Independent [02].mkv"
    case["files"] = [(name, 3_000_000) for name in (affected, independent)]
    ready = case["qb_torrents"][0]
    ready.update(progress=1.0, state="uploading", content_path=f"/downloads/title/{affected}")
    bundle = {
        **ready, "hash": "b" * 40, "added_on": 10, "progress": 0.5, "state": state,
        "save_path": "/alternate/title", "content_path": "/alternate/title/bundle",
    }
    case["qb_torrents"] = [ready, bundle] if ready_first else [bundle, ready]
    case["qb_files"] = [{"name": affected, "size": 3_000_000, "progress": 0.2, "index": 0, "priority": priority}]
    env = make_environment(core, case, tmp_path)
    env.core = core
    media = tmp_path / "media"
    alias = tmp_path / "downloads alias"
    alias.symlink_to(media, target_is_directory=True)
    env.monitor.settings.path_aliases = {"/alternate": str(alias)}
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    builder = make_builder(env)

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        for port in ("config", "seed", "matching", "mapping", "qb", "fresh_qb", "metadata", "rss"):
            monkeypatch.setattr(graph.catalog_builder, port, getattr(builder, port))
        library = runtime.media_library.repository
        [root] = library.list_roots()
        item = library.upsert_item(root["id"], "title", {"title": "Show", "metadata": {"eps": 2}})
        virtual_id = 1_000_000_000 + item["id"]
        for episode, file in enumerate((affected, independent), 1):
            actual = media / "title" / file
            stat = actual.stat()
            library.upsert_file(item["id"], file, {
                "filename": actual.name, "episode": episode,
                "fingerprint": hashlib.sha1(scan_file_stamp(file, stat).encode()).hexdigest(),
                "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                "media_info": {"codec_name": "h264", "duration": 100},
            })

        def publish():
            payload = graph.catalog_builder.build()
            assert not payload["errors"], payload["errors"]
            graph.repository.save_status(payload, time.time())
            assert snapshot.try_adopt_persisted_status()

        def stream(identifier, episode):
            return client.get(f"/api/video?bangumi_id={identifier}&episode={episode}&file=0", headers={"Range": "bytes=0-3"})

        publish()
        for identifier in (1, virtual_id):
            response = stream(identifier, 1)
            assert response.status_code == expected, (identifier, response.text)
            other = stream(identifier, 2)
            assert other.status_code == 206, (identifier, other.text)

        # The skipped claim cannot authorize the file once the ready task is gone.
        if expected == 206:
            env.providers.case["qb_torrents"] = [bundle]
            publish()
            for identifier in (1, virtual_id):
                assert stream(identifier, 1).status_code == 404
                assert stream(identifier, 2).status_code == 206
