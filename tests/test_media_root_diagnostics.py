"""The directory diagnostics endpoint checks the backing mount and remains read-only."""

import os
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from test_modern_architecture import config_for


@pytest.fixture
def management_client(tmp_path, monkeypatch):
    media = (tmp_path / "media").resolve()
    media.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        yield client


@pytest.mark.parametrize("mount_state", ["matching", "wrong-share", "detached"])
def test_smb_validation_uses_the_live_share(management_client, tmp_path, monkeypatch, mount_state):
    repo = management_client.app.state.runtime.media_library.repository
    directory = (tmp_path / "mount").resolve()
    directory.mkdir()
    video = directory / "Keep.mkv"
    video.write_bytes(b"untouched")
    root = repo.create_root({
        "name": "SMB", "host_path": str(directory), "mount_type": "smb",
        "smb_server": "fixture.test", "smb_share": "Media/Anime",
    })
    source = "//fixture.test/Media" if mount_state == "matching" else "//fixture.test/Wrong"
    read_text = Path.read_text

    def mount_state_for_path(path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            mount = f"43 40 0:84 /Anime {directory} rw - cifs {source} rw\n"
            return f"40 0 0:83 / / rw - ext4 /dev/fixture rw\n{mount if mount_state != 'detached' else ''}"
        if path.parent == Path("/proc/self/fdinfo"):
            return "pos:\t0\nmnt_id:\t43\n"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mount_state_for_path)
    checked = management_client.post(f"/api/v1/media-roots/{root['id']}/validate", json={})
    correct = mount_state == "matching"
    assert checked.is_success, checked.text
    payload = checked.json()
    assert payload["ok"] is correct
    assert payload["readable"] is correct
    assert payload["smb_mount_verified"] is correct
    assert all(isinstance(value, bool) for value in payload.values())
    assert repo.get_root(root["id"]) == root
    assert list(directory.iterdir()) == [video]
    assert video.read_bytes() == b"untouched"


def test_missing_directory_returns_diagnostic_result_without_mutation(management_client, tmp_path):
    repo = management_client.app.state.runtime.media_library.repository
    [primary] = repo.list_roots()
    Path(primary["host_path"]).rename(tmp_path / "disconnected")
    response = management_client.post(f"/api/v1/media-roots/{primary['id']}/validate", json={})
    assert response.is_success, response.text
    assert response.json()["ok"] is False
    assert response.json()["readable"] is False
    assert repo.get_root(primary["id"]) == primary


def test_primary_mapping_must_be_a_real_container_path(management_client):
    repo = management_client.app.state.runtime.media_library.repository
    [primary] = repo.list_roots()
    repo.patch_root(primary["id"], {"downloader_path": "/../wrong"})
    response = management_client.post(f"/api/v1/media-roots/{primary['id']}/validate", json={})
    assert response.is_success, response.text
    assert response.json()["ok"] is False
    assert response.json()["readable"] is True
    assert response.json()["downloader_mapping"] is False


def test_primary_read_only_directory_reports_access_separately(management_client, monkeypatch):
    repo = management_client.app.state.runtime.media_library.repository
    [primary] = repo.list_roots()
    access = os.access

    def read_only(path, mode, *args, **kwargs):
        if os.fspath(path) == primary["host_path"] and mode & os.W_OK:
            return False
        return access(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", read_only)
    response = management_client.post(f"/api/v1/media-roots/{primary['id']}/validate", json={})
    assert response.is_success, response.text
    result = response.json()
    assert result["ok"] is False and result["readable"] is True and result["writable"] is False


def test_paused_root_reports_that_scanning_is_disabled(management_client, tmp_path):
    repo = management_client.app.state.runtime.media_library.repository
    archive = tmp_path / "paused"
    archive.mkdir()
    root = repo.create_root({"name": "Paused", "host_path": str(archive), "enabled": False})
    response = management_client.post(f"/api/v1/media-roots/{root['id']}/validate", json={})
    assert response.is_success, response.text
    assert response.json()["enabled"] is False
    assert response.json()["ok"] is False
