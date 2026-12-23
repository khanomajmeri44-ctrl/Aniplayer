import hashlib
import os
import subprocess
from types import SimpleNamespace

import pytest
from ab_monitor.main import create_app
from ab_monitor.playback.files import media_file_version
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.playback.subtitles import SubtitleService
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_metadata_callers import config_for


@pytest.mark.parametrize("change", ["earlier-source", "old-index-disappears", "same-size-replacement", "removed"])
def test_original_requests_follow_the_version_authorized_by_metadata(tmp_path, monkeypatch, change):
    media = tmp_path / "media"
    media.mkdir()
    chosen = media / "Show [01] Zulu.mp4"
    alternate = media / "Show [01] Alpha.mp4"
    chosen.write_bytes(b"first-version")
    alternate.write_bytes(b"other-version")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setattr(MediaProbeService, "video_metadata", lambda _self, _path: {"duration": 60})

    def row(path):
        return {"name": path.name, "kind": "video", "episode": 1, "completed": True, "relative": path.name}

    files = [row(chosen)]
    if change == "old-index-disappears":
        files.append(row(alternate))
    index = 1 if change == "old-index-disappears" else 0
    item = {"id": 17, "local": {"paths": [str(media)], "files": files}}
    selection = f"bangumi_id=17&episode=1&file={index}"
    version = hashlib.sha256(repr(media_file_version(chosen.stat())).encode("ascii")).hexdigest()
    with TestClient(create_app(config_for(tmp_path / "app"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        monkeypatch.setattr(graph.playback_sources, "_status", lambda _item: item)
        monkeypatch.setattr(graph.playback_sources, "_refresh", lambda **_options: None)
        metadata = client.get(f"/api/video/meta?{selection}")
        assert metadata.status_code == 200
        assert metadata.json()["file"]["name"] == chosen.name

        if change == "earlier-source":
            files.append(row(alternate))
        elif change == "old-index-disappears":
            files.remove(row(alternate))
        elif change == "same-size-replacement":
            before = chosen.stat()
            os.utime(alternate, ns=(before.st_atime_ns, before.st_mtime_ns))
            alternate.replace(chosen)
        else:
            files.clear()

        request = f"/api/video?{selection}&source_version={version}"
        ranged = client.get(request, headers={"Range": "bytes=0-4"})
        head = client.head(request, headers={"Range": "bytes=0-4"})
        if change in {"earlier-source", "old-index-disappears"}:
            assert (ranged.status_code, ranged.content) == (206, b"first")
            assert head.status_code == 206
            assert head.headers["etag"] == f'"{version}"'
        else:
            assert ranged.status_code == head.status_code == 409
            assert ranged.headers["x-ab-error"] == head.headers["x-ab-error"] == "source-changed"
            assert b"other" not in ranged.content
        assert metadata.json()["file"]["source_version"] == version

        if change == "earlier-source":
            legacy = client.get(f"/api/video?{selection}", headers={"Range": "bytes=0-4"})
            assert (legacy.status_code, legacy.content) == (206, b"other")
            invalid = client.get(f"/api/video?{selection}&source_version=INVALID")
            assert invalid.status_code == 400
            wrong_episode = client.get(
                f"/api/video?bangumi_id=17&episode=2&file=0&source_version={version}",
                headers={"Range": "bytes=0-4"},
            )
            assert wrong_episode.status_code == 409


@pytest.mark.parametrize("change", ["reorder", "remove", "replace-during-prepare", "burn-subtitle", "invalid", "legacy"])
def test_compatibility_start_uses_the_same_version_as_metadata(tmp_path, monkeypatch, change):
    from ab_monitor.playback.subtitles import SubtitleService
    from ab_monitor.playback.transcoding import MEDIA_STORAGE_GUARD

    root = tmp_path / "media"
    root.mkdir()
    original = root / "Show [01] Zulu.mp4"
    other = root / "Show [01] Alpha.mp4"
    original.write_bytes(b"first-version")
    other.write_bytes(b"other-version")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(root))
    monkeypatch.setattr(MediaProbeService, "video_metadata", lambda _self, _path: {"duration": 60})

    def entry(path):
        return {"name": path.name, "kind": "video", "episode": 1, "completed": True, "relative": path.name}

    item = {"id": 17, "local": {"paths": [str(root)], "files": [entry(original)]}}
    observed = []
    subtitle_sources = []

    def probe(path, **_options):
        observed.append(path)
        if change == "replace-during-prepare":
            other.replace(original)
        elif change != "burn-subtitle":
            raise ValueError("fixture stops before encoder startup")

    def subtitle_streams(_self, path):
        subtitle_sources.append(path)
        raise ValueError("fixture stops after selecting the subtitle source")

    with TestClient(create_app(config_for(tmp_path / "app"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        monkeypatch.setattr(graph.playback_sources, "_status", lambda _item: item)
        monkeypatch.setattr(graph.playback_sources, "_refresh", lambda **_options: None)
        metadata = client.get("/api/video/meta?bangumi_id=17&episode=1&file=0")
        assert metadata.status_code == 200
        version = metadata.json()["file"]["source_version"]
        if change in {"reorder", "burn-subtitle", "legacy"}:
            item["local"]["files"].append(entry(other))
        elif change == "remove":
            item["local"]["files"][:] = [entry(other)]
        monkeypatch.setattr(MEDIA_STORAGE_GUARD, "probe_readable", probe)
        request = {"bangumi_id": 17, "episode": 1, "file": 0, "client_id": "version-bound-client"}
        if change != "legacy":
            request["source_version"] = "INVALID" if change == "invalid" else version
        if change == "burn-subtitle":
            monkeypatch.setattr(SubtitleService, "_streams", subtitle_streams)
            request["subtitle_id"] = "a" * 24
        response = client.post("/api/transcode/start", json=request)

        if change in {"remove", "replace-during-prepare"}:
            assert response.status_code == 409
            assert "片源已变化" in response.json()["error"]
        else:
            assert response.status_code == 400
        assert observed == {
            "reorder": [original],
            "remove": [],
            "replace-during-prepare": [original],
            "burn-subtitle": [original],
            "invalid": [],
            "legacy": [other],
        }[change]
        assert subtitle_sources == ([original] if change == "burn-subtitle" else [])
        assert not graph.transcode_service.active_keys()


def test_selected_source_metadata_and_startup_subtitles_survive_reordering(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    chosen = root / "Show [01] Zulu.mp4"
    alternate = root / "Show [01] Alpha.mp4"
    chosen.write_bytes(b"first-version")
    alternate.write_bytes(b"other-version")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(root))
    monkeypatch.setattr(MediaProbeService, "video_metadata", lambda _self, _path: {"duration": 60})

    def entry(path):
        return {"name": path.name, "kind": "video", "episode": 1, "completed": True, "relative": path.name}

    item = {"id": 17, "local": {"paths": [str(root)], "files": [entry(chosen)]}}
    with TestClient(create_app(config_for(tmp_path / "app"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        monkeypatch.setattr(graph.playback_sources, "_status", lambda _item: item)
        monkeypatch.setattr(graph.playback_sources, "_refresh", lambda **_options: None)
        selection = "bangumi_id=17&episode=1&file=0"
        initial = client.get(f"/api/video/meta?{selection}").json()
        version = initial["file"]["source_version"]
        assert initial["files"][0]["source_version"] == version

        item["local"]["files"].append(entry(alternate))
        query = f"{selection}&source_version={version}"
        response = client.get(f"/api/video/meta?{query}")
        assert response.status_code == 200
        assert response.json()["file"]["name"] == chosen.name
        assert response.json()["file"]["index"] == 1
        assert response.json()["file"]["source_version"] == version
        subtitles = client.get(f"/api/subtitles?{query}")
        assert subtitles.status_code == 200
        assert subtitles.json()["video_name"] == chosen.name
        assert subtitles.json()["file"] == 1
        subtitle = "a" * 24
        monkeypatch.setattr(
            SubtitleService, "_streams",
            lambda _self, path: [{"id": subtitle, "stream_index": 1, "codec": "srt"}] if path == chosen else [],
        )
        def extract(path, **options):
            assert path == chosen
            assert options["index"] == 1
            if "version" in options:
                assert options["version"] == media_file_version(chosen.stat())
            return subprocess.CompletedProcess([], 0, f"1\n00:00:00,000 --> 00:00:02,000\n{path.name}\n".encode(), b"")

        monkeypatch.setattr(client.app.state.runtime.subtitles, "commands", SimpleNamespace(run_subtitle=extract))
        track = client.get(f"/api/subtitles/vtt?{query}&subtitle={subtitle}")
        assert track.status_code == 200
        assert chosen.name in track.text
        legacy = client.get(f"/api/video/meta?{selection}").json()
        assert legacy["file"]["name"] == alternate.name

        for endpoint in ("video/meta", "subtitles"):
            assert client.get(f"/api/{endpoint}?{selection}&source_version=").status_code == 400
            assert client.get(f"/api/{endpoint}?{selection}&source_version={version}&source_version={version}").status_code == 400
            assert client.get(f"/api/{endpoint}?{query}&kind=sp").status_code == 409
        item["local"]["files"].remove(entry(chosen))
        assert client.get(f"/api/video/meta?{query}").status_code == 409
        assert client.get(f"/api/subtitles?{query}").status_code == 409
        assert client.get(f"/api/subtitles/vtt?{query}&subtitle={subtitle}").status_code == 409
