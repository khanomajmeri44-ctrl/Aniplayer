import hashlib
import os
import shutil
import time

import pytest
from ab_monitor.catalog.library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
    BLOCKED_VIDEO_VERSIONS,
    library_root_paths,
    library_video_key,
)
from ab_monitor.catalog.root_scan import scan_file_stamp
from ab_monitor.main import create_app
from catalog_build_parity_scenarios import cases, make_environment
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_catalog_build_domain import make_builder
from test_metadata_callers import config_for


@pytest.mark.parametrize("catalog_kind", ["virtual", "subscription"])
@pytest.mark.parametrize("layout", ["direct", "foldered"])
def test_qb_state_applies_to_other_paths_to_the_same_video(tmp_path, monkeypatch, catalog_kind, layout):
    import ab_bangumi_monitor as core

    original = "Show [01] source.mkv"
    alias = "Show [02] hardlink.mkv"
    independent = "Show [03] separate.mkv"
    case = next(row for row in cases() if row["name"] == "active-downloading")
    task = case["qb_torrents"][0]
    if layout == "foldered":
        original = f"bundle/{original}"
        task.update(content_path="/downloads/title/bundle")
        case["qb_files"] = [{"name": original, "size": 3_000_000, "progress": 1.0, "priority": 1, "index": 0}]
    else:
        task.update(content_path=f"/downloads/title/{original}")
    task.update(state="checkingUP", progress=1.0)
    case["files"] = [(original, 3_000_000), (independent, 3_000_000)]
    if catalog_kind == "virtual":
        case["bangumi"] = []
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    media = tmp_path / "media"
    folder = media / "title"
    os.link(folder / original, folder / alias)
    # The independent file has equal content, length and mtime, but a different inode.
    assert (folder / alias).stat().st_ino != (folder / independent).stat().st_ino
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        for port in ("config", "seed", "qb", "fresh_qb", "metadata", "rss", "matching"):
            monkeypatch.setattr(graph.catalog_builder, port, getattr(builder, port))
        library = runtime.media_library.repository
        item_id = 1
        if catalog_kind == "virtual":
            # The library can index the same file under another media root.
            library_path = tmp_path / "other-root"
            library_path.mkdir()
            root = library.create_root({"name": "Secondary", "host_path": str(library_path)})
            item = library.upsert_item(root["id"], ".", {"title": "Show", "metadata": {"eps": 3}})
            item_id = 1_000_000_000 + item["id"]
            for episode, filename in enumerate((alias, independent), 2):
                path = library_path / filename
                os.link(folder / filename, path)
                observed = path.stat()
                fingerprint = hashlib.sha1(scan_file_stamp(filename, observed).encode("utf-8")).hexdigest()
                library.upsert_file(item["id"], filename, {
                    "filename": filename, "episode": episode, "fingerprint": fingerprint,
                    "size": observed.st_size, "mtime_ns": observed.st_mtime_ns,
                    "media_info": {"codec_name": "h264", "duration": 100},
                })

        generated_at = time.time()

        def publish():
            nonlocal generated_at
            generated_at += 1
            graph.repository.save_status(graph.catalog_builder.build(), generated_at)
            assert snapshot.try_adopt_persisted_status()

        def stream(episode):
            result = client.get(
                f"/api/video?bangumi_id={item_id}&episode={episode}&file=0",
                headers={"Range": "bytes=0-3"},
            )
            assert result.status_code in (206, 404), result.text[:200]
            return result

        publish()
        stored, _ = graph.repository.load_status()
        assert stored[BLOCKED_VIDEO_VERSIONS]
        assert BLOCKED_VIDEO_VERSIONS not in snapshot.status_snapshot()
        assert BLOCKED_VIDEO_VERSIONS not in snapshot.status_snapshot()
        assert stream(3).status_code == 206
        assert stream(2).status_code == 404
        public_item = snapshot.status_item_by_id(item_id)
        assert not any(row["episode"] == 2 and row["completed"] for row in public_item["local"]["files"])

        task.update(state="uploading")
        publish()
        ready = stream(2)
        assert (ready.status_code, ready.content) == (206, b"xxxx")

        # Keep the indexed row unchanged while qB starts writing the linked
        # object again. Its new version no longer matches the old fingerprint.
        with (folder / original).open("r+b") as output:
            output.write(b"next")
        task.update(state="moving")
        publish()
        assert stream(2).status_code == 404
        assert stream(3).status_code == 206
        if layout == "foldered":
            # A checked inventory can explicitly skip a file. That task no
            # longer writes this object, so it must not disable an alias.
            task.update(state="downloading", progress=0.25)
            env.providers.case["qb_files"][0].update(progress=0.0, priority=0)
            publish()
            assert stream(2).status_code == 206


@pytest.mark.parametrize(("gap", "released_by"), [
    ("same-path", "complete"),
    ("new-path", "complete"),
    ("folder-list", "skip"),
    ("no-path", "removed"),
    ("looped-path", "complete"),
    ("destination-copy", "complete"),
    ("same-path", "recreated"),
    ("same-path", "changed-downloader"),
])
def test_rebuild_carries_known_qb_file_identity_through_move_gaps(tmp_path, monkeypatch, gap, released_by):
    import ab_bangumi_monitor as core

    name = "Show [01].mkv"
    original = f"bundle/{name}" if gap in {"folder-list", "looped-path"} else name
    alias = "Show [02] hardlink.mkv"
    fixture = next(case for case in cases() if case["name"] == "active-downloading")
    fixture["files"] = [(original, 3_000_000), ("Show [03] independent.mkv", 3_000_000)]
    task = fixture["qb_torrents"][0]
    task.update(
        state="checkingUP", progress=1, added_on=1_751_760_000,
        content_path=f"/downloads/title/{'bundle' if gap == 'folder-list' else original}",
    )
    if gap == "folder-list":
        fixture["qb_files"] = [{"name": original, "size": 3_000_000, "progress": 1, "priority": 1, "index": 0}]
    env = make_environment(core, fixture, tmp_path)
    env.core = core
    backend = make_builder(env)
    folder = tmp_path / "media" / "title"
    os.link(folder / original, folder / alias)
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(folder.parent))
    monkeypatch.setenv("AB_MONITOR_QB_URL", "http://127.0.0.1:9")

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        monkeypatch.setattr(snapshot, "process_queue", lambda _limit: {})
        monkeypatch.setattr(snapshot, "notify", lambda _payload: None)
        for port in ("seed", "qb", "fresh_qb", "rss", "metadata", "matching"):
            monkeypatch.setattr(graph.catalog_builder, port, getattr(backend, port))

        def publish():
            snapshot._refresh_worker(False)
            assert snapshot.last_refresh_error is None

        def stream(episode):
            return client.get(
                f"/api/video?bangumi_id=1&episode={episode}&file=0",
                headers={"Range": "bytes=0-3"},
            )

        publish()
        assert stream(2).status_code == 404
        assert stream(3).status_code == 206

        # Simulate qB moving across roots. The directory entry reported at
        # the last poll is gone, while the library link to that inode remains.
        (folder / original).rename(tmp_path / "moving-file")
        task.update(state="moving")
        if gap in {"new-path", "destination-copy"}:
            task.update(save_path="/downloads/new-library", content_path=f"/downloads/new-library/{name}")
            if gap == "destination-copy":
                destination = folder.parent / "new-library" / name
                destination.parent.mkdir()
                shutil.copy2(tmp_path / "moving-file", destination)
        elif gap == "folder-list":
            env.providers.case["qb_files"] = OSError("controlled qB manifest outage")
        elif gap == "looped-path":
            bundle = folder / "bundle"
            bundle.rmdir()
            bundle.symlink_to("bundle", target_is_directory=True)
        elif gap == "no-path":
            task.update(save_path="", content_path="")

        # A newly started process can recover the evidence from the last
        # successful publication, independently of in-memory build state.
        snapshot.latest_status = None
        snapshot.latest_status_ts = 0
        publish()
        assert stream(2).status_code == 404
        assert stream(3).status_code == 206

        if gap == "same-path" and released_by == "complete":
            publish()
            assert stream(2).status_code == 404

        if released_by == "skip":
            task.update(state="downloading", progress=0.25)
            env.providers.case["qb_files"] = [
                {"name": original, "size": 3_000_000, "progress": 0.0, "priority": 0, "index": 0},
            ]
        elif released_by == "removed":
            env.providers.case["qb_torrents"] = []
        elif released_by == "recreated":
            task["added_on"] += 1
        elif released_by == "changed-downloader":
            graph.settings.qb_url = "http://127.0.0.1:19"
        else:
            task.update(state="uploading")
        publish()
        assert (ready := stream(2)).status_code == 206
        assert ready.content == b"xxxx"


@pytest.mark.parametrize("manifest_available", [True, False])
@pytest.mark.parametrize("mapping", ["downloads", "explicit"])
def test_qb_readiness_follows_configured_download_root_alias(tmp_path, monkeypatch, manifest_available, mapping):
    import ab_bangumi_monitor as core

    skipped = "bundle/Show EP09 TV.mkv"
    selected = "bundle/Show EP09 Uncut.mkv"
    independent = "Show EP10 independent.mkv"
    case = next(row for row in cases() if row["name"] == "active-downloading")
    task = case["qb_torrents"][0]
    task.update(save_path="/downloads/title", content_path="/downloads/title/bundle",
                state="stalledDL", progress=0.5, added_on=100)
    case.update(bangumi=[], files=[(name, 3_000_000) for name in (skipped, selected, independent)])
    case["qb_files"] = [
        {"name": skipped, "size": 3_000_000, "progress": 0, "priority": 0, "index": 0},
        {"name": selected, "size": 3_000_000, "progress": 1, "priority": 1, "index": 1},
    ] if manifest_available else OSError("controlled file list outage")
    env = make_environment(core, case, tmp_path)
    env.core = core
    media = tmp_path / "media"
    alias = tmp_path / "download-alias"
    alias.symlink_to(media, target_is_directory=True)
    if mapping == "explicit":
        task.update(save_path="/managed/title", content_path="/managed/title/bundle")
        env.monitor.settings.path_aliases = {"/managed": str(alias)}
    else:
        env.monitor.settings.downloads_host = alias
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(alias))
    builder = make_builder(env)
    title = media / "title"
    with (title / selected).open("r+b") as output:
        output.write(b"uncu")
    unrelated_link = "Show EP11 independent link.mkv"
    os.link(title / skipped, title / unrelated_link)

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        snapshot = graph.catalog_snapshot
        monkeypatch.setattr(snapshot, "start_background_refresh", lambda *_args: False)
        for port in ("config", "seed", "qb", "fresh_qb", "metadata", "rss", "matching"):
            monkeypatch.setattr(graph.catalog_builder, port, getattr(builder, port))
        library = runtime.media_library.repository
        [root] = library.list_roots()
        assert root["host_path"] == str(media)
        item = library.upsert_item(root["id"], "title", {"title": "Show", "metadata": {"eps": 12}})
        item_id = 1_000_000_000 + item["id"]
        for episode, relative in ((9, skipped), (9, selected), (10, independent), (11, unrelated_link)):
            path = title / relative
            observed = path.stat()
            library.upsert_file(item["id"], relative, {
                "filename": path.name, "episode": episode,
                "fingerprint": hashlib.sha1(scan_file_stamp(relative, observed).encode("utf-8")).hexdigest(),
                "size": observed.st_size, "mtime_ns": observed.st_mtime_ns,
                "media_info": {"codec_name": "h264", "duration": 100},
            })

        graph.repository.save_status(graph.catalog_builder.build(), time.time())
        assert snapshot.try_adopt_persisted_status()
        public = snapshot.status_snapshot()
        assert BLOCKED_LIBRARY_VIDEO_KEYS not in public and BLOCKED_LIBRARY_DIRECTORY_KEYS not in public
        query = f"bangumi_id={item_id}&episode=9"
        meta = client.get(f"/api/video/meta?{query}&file=0")
        stream = client.get(f"/api/video?{query}&file=0", headers={"Range": "bytes=0-3"})
        if manifest_available:
            assert meta.status_code == 200, meta.text
            assert [file["name"] for file in meta.json()["files"]] == [selected.split("/")[-1]]
            assert (stream.status_code, stream.content) == (206, b"uncu")
            assert client.get(f"/api/video?{query}&file=1", headers={"Range": "bytes=0-3"}).status_code == 400
            # Skipping one pathname does not block an independent hardlink.
            assert client.get(f"/api/video?bangumi_id={item_id}&episode=11&file=0",
                              headers={"Range": "bytes=0-3"}).status_code == 206
        else:
            assert (meta.status_code, stream.status_code) == (404, 404)
        assert client.get(f"/api/video?bangumi_id={item_id}&episode=10&file=0",
                          headers={"Range": "bytes=0-3"}).status_code == 206


def test_directory_alias_restrictions_are_limited_to_managed_roots(tmp_path):
    physical = tmp_path / "disk"
    approved = physical / "library"
    other = physical / "independent"
    approved.mkdir(parents=True)
    other.mkdir()
    alias = tmp_path / "qB path"
    alias.symlink_to(physical, target_is_directory=True)
    unmanaged_alias = tmp_path / "other qB path"
    unmanaged_alias.symlink_to(other, target_is_directory=True)

    root_paths = library_root_paths([approved], [alias, unmanaged_alias])

    assert set(root_paths.roots) == {approved, alias / "library"}
    assert root_paths.keys(alias) == {library_video_key(alias), library_video_key(approved)}
    assert root_paths.keys(alias / "library" / "EP1.mkv") == {
        library_video_key(alias / "library" / "EP1.mkv"),
        library_video_key(approved / "EP1.mkv"),
    }
    assert root_paths.keys(unmanaged_alias) == {library_video_key(unmanaged_alias)}


def test_subscription_scan_rejects_a_retargeted_root_alias(tmp_path):
    from ab_monitor.catalog.scanning import scan_files

    approved = tmp_path / "approved"
    other = tmp_path / "other"
    for directory in (approved, other):
        title = directory / "title"
        title.mkdir(parents=True)
        (title / "Show EP1.mkv").write_bytes(b"x" * 3_000_000)
    alias = tmp_path / "configured root"
    alias.symlink_to(approved, target_is_directory=True)
    paths = library_root_paths([alias])
    assert paths.scan_alias_target(alias / "title") == approved / "title"
    assert scan_files(alias / "title", {}, resolve_scan_alias=paths.scan_alias_target)["completed_video_count"] == 1
    alias.unlink()
    alias.symlink_to(other, target_is_directory=True)
    assert scan_files(alias / "title", {}, resolve_scan_alias=paths.scan_alias_target)["files"] == []
