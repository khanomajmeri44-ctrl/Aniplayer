"""Playback admission tests with a persisted SMB index and synthetic kernel rows."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from ab_monitor.catalog.root_scan import scan_file_fingerprint, scan_mount_key
from ab_monitor.file_identity import media_file_version
from ab_monitor.main import create_app
from ab_monitor.playback.transcode_mounts import HLS_MOUNT_SOURCE
from ab_monitor.services.media_library import MEDIA_ID_OFFSET
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_modern_architecture import config_for


@pytest.mark.parametrize("root_kind", ["archive", "primary", "legacy"])
def test_original_range_checks_live_smb_source_even_for_a_matching_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root_kind: str,
) -> None:
    monkeypatch.setenv("AB_MONITOR_QB_URL", "")
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).is_success
        runtime = client.app.state.runtime
        library = runtime.media_library
        repository = library.repository
        directory = (tmp_path / "smb" / "Indexed Show").resolve()
        directory.mkdir(parents=True)
        root_values = {
            "name": "SMB", "host_path": str(directory.parent), "mount_type": "smb",
            "smb_server": "nas.test", "smb_share": "Media/TV",
        }
        if root_kind == "legacy":
            root_values.update(smb_server="", smb_share="")
        if root_kind == "primary":
            root = repository.patch_root(repository.list_roots()[0]["id"], root_values)
            library.apply_primary_to_runtime(sync_external=False)
        else:
            root = repository.create_root(root_values)
        item = repository.upsert_item(root["id"], directory.name, {"folder_name": directory.name, "title": directory.name})
        for label, body in (("A", b"original-a"), ("B", b"original-b")):
            video = directory / f"Indexed Show S01E01 {label}.mp4"
            video.write_bytes(body)
            observed = video.stat()
            repository.upsert_file(item["id"], video.name, {
                "filename": video.name, "size": observed.st_size, "mtime_ns": observed.st_mtime_ns,
                "fingerprint": scan_file_fingerprint(video.name, observed), "episode": 1,
                "season": 1, "episode_kind": "tv", "media_info": {"codec_name": "h264", "duration": 60.0},
            })
        runtime.repository.save_status({"items": []}, time.time())
        runtime.catalog_snapshot.latest_status = {"items": []}
        mounted = {"path": str(directory.parent), "filesystem": "cifs", "source": "//nas.test/Media", "mount_root": "/TV"}
        if root_kind == "legacy":
            repository.mark_missing_after_scan(
                root["id"], [item["id"]], [row["id"] for row in repository.files_for_item(item["id"])],
                scope=root, mount_key=scan_mount_key(mounted),
            )
        system_read = Path.read_text
        system_resolve = Path.resolve
        unrelated_mount = Path("/mnt/unrelated-smb")

        def synthetic_mount_data(path: Path, *args, **kwargs) -> str:
            if path == Path("/proc/self/mountinfo"):
                endpoint = str(directory.parent).replace(" ", r"\040")
                return (
                    f"43 40 0:84 {mounted['mount_root']} {endpoint} rw - cifs {mounted['source']} rw\n"
                    f"44 40 0:85 / {unrelated_mount} rw - cifs //elsewhere/media rw\n"
                )
            if path.parent == Path("/proc/self/fdinfo"):
                return "pos:\t0\nmnt_id:\t43\n"
            return system_read(path, *args, **kwargs)

        def resolve_path(path: Path, *args, **kwargs) -> Path:
            assert path != unrelated_mount, "Playback inspected an unrelated mount"
            return system_resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", synthetic_mount_data)
        monkeypatch.setattr(Path, "resolve", resolve_path)

        bangumi_id = MEDIA_ID_OFFSET + item["id"]
        route = f"/api/video?bangumi_id={bangumi_id}&episode=1"
        headers = {"Range": "bytes=0-9"}
        first = client.get(f"{route}&file=0", headers=headers)
        second = client.get(f"{route}&file=1", headers=headers)
        assert first.status_code == second.status_code == 206
        assert {first.content, second.content} == {b"original-a", b"original-b"}
        version = second.headers["ETag"].strip('"')
        bound_route = f"{route}&file=1&source_version={version}"

        # The bad mount serves the exact file and fingerprint admitted by a
        # historical scan. A file-version comparison alone accepts its bytes.
        wrong_field, wrong = ("source", "//nas.test/Other") if root_kind == "legacy" else ("mount_root", "/Different")
        correct = mounted[wrong_field]
        mounted[wrong_field] = wrong
        unbound = client.get(f"{route}&file=0", headers=headers)
        assert unbound.status_code == 404, unbound.content
        bound = client.get(bound_route, headers=headers)
        assert bound.status_code == 409, bound.content
        assert bound.headers["X-AB-Error"] == "source-changed"
        transcode = client.post("/api/transcode/start", json={
            "bangumi_id": bangumi_id, "episode": 1, "file": 1, "source_version": version,
        })
        assert transcode.status_code == 409, transcode.content

        mounted[wrong_field] = correct
        recovered = client.get(bound_route, headers=headers)
        assert recovered.status_code == 206
        assert recovered.content == second.content


@pytest.mark.parametrize("session_kind", ["legacy-active", "legacy-ready", "recorded-ready"])
def test_historical_hls_never_releases_unverified_smb_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_kind: str,
) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).is_success
        runtime = client.app.state.runtime
        library = runtime.media_library
        endpoint = (tmp_path / "smb").resolve()
        endpoint.mkdir()
        root = library.repository.create_root({
            "name": "SMB", "host_path": str(endpoint), "mount_type": "smb",
            "smb_server": "nas.test", "smb_share": "Media",
        })
        indexed = endpoint / "Historical Show"
        indexed.mkdir()
        source = indexed / "Historical Show E01.mp4"
        source.write_bytes(b"previously indexed bytes")
        mount = {"path": str(endpoint), "filesystem": "cifs", "source": "//nas.test/Media", "mount_root": "/"}
        monkeypatch.setattr("ab_monitor.services.media_library._safe_mount_paths", lambda **kwargs: [mount])
        key, generation = "a" * 64, "b" * 32
        sessions = graph_for(runtime).transcode_sessions
        directory, playlist, status, _ = sessions.transcode_paths(key)
        directory.mkdir(parents=True)
        playlist.write_bytes(b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2,\nseg_0.m4s\n#EXT-X-ENDLIST\n')
        (directory / "init.mp4").write_bytes(b"cached HLS initialization bytes")
        segment = directory / "seg_0.m4s"
        segment.write_bytes(b"cached HLS bytes")
        saved = {"status": "running" if session_kind == "legacy-active" else "ready", "_hls_generation": generation}
        if session_kind == "legacy-active":
            saved["_input_source"] = {"path": str(source), "version": media_file_version(source.stat())}
        elif session_kind == "recorded-ready":
            saved[HLS_MOUNT_SOURCE] = sessions.mounts.capture(source)
        status.write_text(json.dumps(saved), encoding="utf-8")
        route = f"/api/transcode/hls/{key}"
        playlist_url = f"{route}/index.m3u8?generation={generation}"
        segment_url = f"{route}/seg_0.m4s?generation={generation}"
        init_url = f"{route}/init.mp4?generation={generation}"
        status_url = f"/api/transcode/status?key={key}"

        headers = {}
        if session_kind != "legacy-ready":
            good = client.get(segment_url)
            assert good.status_code == 200 and good.content == b"cached HLS bytes"
            assert client.get(init_url).content == b"cached HLS initialization bytes"
            assert HLS_MOUNT_SOURCE not in client.get(status_url).json()
            headers["If-None-Match"] = good.headers["ETag"]
        if session_kind == "recorded-ready":
            indexed.rename(tmp_path / "moved-after-transcode")
            assert client.get(segment_url).content == b"cached HLS bytes"
        mount["source"] = "//nas.test/Other"
        if session_kind == "recorded-ready":
            # The new configured share is valid, but it did not publish this cache.
            library.repository.patch_root(root["id"], {"smb_share": "Other"})
            assert library.smb_playback_mount_key(root["id"], endpoint)

        for method, url, request_headers in (
            ("GET", playlist_url, {}), ("GET", segment_url, {}),
            ("HEAD", segment_url, {}), ("GET", segment_url, headers), ("GET", init_url, {}),
        ):
            rejected = client.request(method, url, headers=request_headers)
            assert rejected.status_code == 409, rejected.content
            assert rejected.headers["X-AB-Error"] == "source-changed"
            assert b"cached HLS bytes" not in rejected.content
        poll = client.get(status_url).json()
        assert poll["ready"] is False
        assert poll["error_code"] == "source_changed"
        assert HLS_MOUNT_SOURCE not in poll
        assert segment.read_bytes() == b"cached HLS bytes"


@pytest.mark.parametrize("has_smb_root", [False, True])
def test_hls_local_cache_remains_playable_with_applicable_provenance(tmp_path: Path, has_smb_root: bool) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).is_success
        runtime = client.app.state.runtime
        saved = {"status": "ready"}
        if has_smb_root:
            runtime.media_library.repository.create_root({
                "name": "SMB", "host_path": str(tmp_path / "smb"), "mount_type": "smb",
                "smb_server": "nas.test", "smb_share": "Media",
            })
            saved[HLS_MOUNT_SOURCE] = None
        key = "e" * 64
        directory, _, status, _ = graph_for(runtime).transcode_sessions.transcode_paths(key)
        directory.mkdir(parents=True)
        (directory / "seg_0.ts").write_bytes(b"local cached segment")
        status.write_text(json.dumps(saved), encoding="utf-8")
        response = client.get(f"/api/transcode/hls/{key}/seg_0.ts")
        assert response.status_code == 200
        assert response.content == b"local cached segment"
