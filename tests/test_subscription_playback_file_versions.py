import os
import time

import pytest
from ab_monitor.main import create_app
from catalog_build_parity_scenarios import cases, make_environment
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_catalog_build_domain import make_builder
from test_metadata_callers import config_for


@pytest.mark.parametrize("change", ["rewrite", "replace", "legacy"])
@pytest.mark.parametrize("tracked", [False, True])
def test_subscription_playback_admits_only_the_scanned_file_version(tmp_path, monkeypatch, change, tracked):
    import ab_bangumi_monitor as core

    original = "Show [01] original.mkv"
    untouched = "Show [02] untouched.mkv"
    case = next(row for row in cases() if row["name"] == "active-downloading") if tracked else {}
    case["files"] = [(original, 3_000_000), (untouched, 3_000_000)]
    task = case["qb_torrents"][0] if tracked else None
    if task:
        task.update(state="uploading", progress=1.0, content_path=f"/downloads/title/{original}")
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    media = tmp_path / "media"
    source = media / "title" / original
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        snapshot = graph.catalog_snapshot
        refresh_requests = []

        def request_refresh(force=False):
            refresh_requests.append(force)
            return False

        monkeypatch.setattr(snapshot, "start_background_refresh", request_refresh)
        generated_at = time.time()

        def publish(payload):
            nonlocal generated_at
            generated_at += 1
            graph.repository.save_status(payload, generated_at)
            assert snapshot.try_adopt_persisted_status()

        def stream(episode):
            return client.get(
                f"/api/video?bangumi_id=1&episode={episode}&file=0",
                headers={"Range": "bytes=0-3"},
            )

        payload = builder.build()
        if change == "legacy":
            for row in payload["items"][0]["local"]["files"]:
                row.pop("_scanned_fingerprint", None)
        publish(payload)
        if change != "legacy":
            assert (initial := stream(1)).status_code == 206
            assert initial.content == b"xxxx"
            before = source.stat()
            destination = source if change == "rewrite" else source.with_suffix(".tmp")
            destination.write_bytes(b"y" * before.st_size)
            os.utime(destination, ns=(before.st_atime_ns, before.st_mtime_ns))
            if change == "replace":
                destination.replace(source)
            assert (source.stat().st_size, source.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)
            assert stream(2).status_code == 206

        assert stream(1).status_code == 404
        assert refresh_requests
        if task:
            task.update(state="checkingUP")
            publish(builder.build())
            assert stream(1).status_code == 404
            task.update(state="uploading")
        publish(builder.build())
        assert (refreshed := stream(1)).status_code == 206
        assert refreshed.content == (b"xxxx" if change == "legacy" else b"yyyy")
        assert stream(2).status_code == 206
