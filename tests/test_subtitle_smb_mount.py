"""Subtitle writes must remain on the configured media share."""

from pathlib import Path

import pytest
from ab_monitor.main import create_app
from ab_monitor.playback.subtitle_mutations import subtitle_file_version, subtitle_version_id
from ab_monitor.playback.subtitle_rules import generated_subtitle_names
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_metadata_callers import config_for

SUBTITLE = b"1\n00:00:01,000 --> 00:00:02,000\nnew content\n"


@pytest.mark.parametrize("mounted", ["detached", "wrong-share", "redirected"])
@pytest.mark.parametrize("action", ["upload", "online", "generated", "delete"])
def test_subtitle_mutations_reject_unverified_media_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mounted: str, action: str,
) -> None:
    root = tmp_path.resolve() / "media"
    root.mkdir()
    original = root
    if mounted == "redirected":
        original = root.rename(root.with_name("original"))
        fallback = tmp_path.resolve() / "fallback"
        fallback.mkdir()
        root.symlink_to(fallback, target_is_directory=True)
    source = root / "01.mkv"
    current = source.with_name("01.srt")
    generated = source.with_name(generated_subtitle_names(source)[1])
    source.write_bytes(b"existing video")
    current.write_bytes(b"existing subtitle")
    generated.write_bytes(b"existing generated subtitle")
    expected_paths = set(root.iterdir())
    read_text = Path.read_text

    def mountinfo(path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            wrong = f"43 40 0:84 / {root} rw - cifs //fixture.test/Wrong rw\n"
            return wrong if mounted == "wrong-share" else ""
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mountinfo)
    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        graph.settings.downloads_host = root
        repository = runtime.media_library.repository
        primary = repository.list_roots()[0]
        repository.patch_root(primary["id"], {
            "host_path": str(root), "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Expected",
        })
        item = {"id": 7, "local": {"paths": [str(root)], "files": [
            {"name": source.name, "kind": "video", "episode": 1, "completed": True},
        ]}}
        monkeypatch.setattr(graph.playback_sources, "_status", lambda _: item)
        subtitles = runtime.subtitles
        subtitles.embedded_streams = lambda _: []
        assert graph.playback_sources.video_payload(7, 1)["file"]["path"] == source.resolve()
        params = {"bangumi_id": 7, "episode": 1, "file": 0}
        if action == "upload":
            response = client.post("/api/subtitles/upload", params={**params, "filename": "new.srt"}, content=SUBTITLE)
            assert response.status_code == 400 and "SMB" in response.text, response.text
        elif action == "online":
            with pytest.raises(ValueError, match="SMB"):
                subtitles.store_external_subtitle(7, 1, 0, "new.srt", SUBTITLE, "opensubtitles")
        elif action == "generated":
            with pytest.raises(ValueError, match="SMB"):
                subtitles.store_generated_subtitle(7, 1, 0, generated.name, SUBTITLE)
        else:
            identifier = subtitle_version_id(current.resolve(), subtitle_file_version(current.stat()))
            response = client.post("/api/subtitles/delete", json={**params, "subtitle": identifier})
            assert response.status_code == 400 and "SMB" in response.text, response.text
    assert set(root.iterdir()) == expected_paths
    assert source.read_bytes() == b"existing video"
    assert current.read_bytes() == b"existing subtitle"
    assert generated.read_bytes() == b"existing generated subtitle"
    if mounted == "redirected":
        assert not list(original.iterdir())


def test_subtitles_on_registered_local_archive_can_write_while_primary_smb_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path.resolve() / "archive"
    archive.mkdir()
    source = archive / "01.mkv"
    source.write_bytes(b"existing video")
    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        primary = tmp_path.resolve() / "detached"
        graph.settings.downloads_host = primary
        repository = runtime.media_library.repository
        repository.patch_root(repository.list_roots()[0]["id"], {
            "host_path": str(primary), "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Expected",
        })
        repository.create_root({"name": "Archive", "host_path": str(archive)})
        item = {"id": 7, "local": {"paths": [str(archive)], "files": [
            {"name": source.name, "kind": "video", "episode": 1, "completed": True},
        ]}}
        monkeypatch.setattr(graph.playback_sources, "_status", lambda _: item)
        runtime.subtitles.embedded_streams = lambda _: []
        response = client.post("/api/subtitles/upload", params={
            "bangumi_id": 7, "episode": 1, "file": 0, "filename": "new.srt",
        }, content=SUBTITLE)
        assert response.is_success, response.text
        assert (archive / response.json()["subtitle"]["name"]).read_bytes() == SUBTITLE
    assert source.read_bytes() == b"existing video" and not primary.exists()
