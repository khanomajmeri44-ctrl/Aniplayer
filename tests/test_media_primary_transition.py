"""Primary root transitions validate the directory before changing download targets."""

import os
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_modern_architecture import config_for


@pytest.fixture
def media_client(tmp_path, monkeypatch):
    primary = (tmp_path / "primary").resolve()
    primary.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(primary))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        yield client


def _make_read_only(monkeypatch, directory: Path) -> None:
    access = os.access

    def fixture_access(path, mode, *args, **kwargs):
        if os.fspath(path) == str(directory) and mode & os.W_OK:
            return False
        return access(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "access", fixture_access)


@pytest.mark.parametrize("operation", ["patch", "delete"])
def test_read_only_path_cannot_become_the_active_download_target(media_client, tmp_path, monkeypatch, operation):
    runtime = media_client.app.state.runtime
    repo = runtime.media_library.repository
    [primary] = repo.list_roots()
    library = (tmp_path / "read-only").resolve()
    library.mkdir()
    _make_read_only(monkeypatch, library)
    if operation == "delete":
        replacement = repo.create_root({
            "name": "Read-only archive", "host_path": str(library), "downloader_path": "/archive",
        })
    before = repo.list_roots()
    endpoint = f"/api/v1/media-roots/{primary['id']}"
    if operation == "patch":
        response = media_client.patch(endpoint, json={"is_primary": False, "host_path": str(library)})
    else:
        response = media_client.delete(endpoint, params={"replacement_primary_id": replacement["id"]})

    assert response.status_code in {400, 409}, response.text
    assert "主媒体目录不可写入" in response.text
    assert repo.list_roots() == before
    assert graph_for(runtime).settings.downloads_host == Path(primary["host_path"])


def test_available_replacement_can_take_over_when_the_old_root_is_offline(media_client, tmp_path):
    runtime = media_client.app.state.runtime
    repo = runtime.media_library.repository
    [primary] = repo.list_roots()
    new = (tmp_path / "ready").resolve()
    new.mkdir()
    replacement = repo.create_root({
        "name": "Recovery", "host_path": str(new), "downloader_path": "/ready",
    })
    Path(primary["host_path"]).rename(tmp_path / "offline")
    response = media_client.patch(f"/api/v1/media-roots/{replacement['id']}", json={"is_primary": True})

    assert response.is_success, response.text
    assert repo.get_root(replacement["id"])["is_primary"] is True
    assert repo.get_root(primary["id"])["is_primary"] is False
    graph = graph_for(runtime)
    assert (graph.settings.downloads_host, graph.settings.downloader_path) == (new, "/ready")


@pytest.mark.parametrize("operation", ["patch", "delete"])
def test_unmounted_smb_cannot_become_primary(media_client, tmp_path, operation):
    runtime = media_client.app.state.runtime
    repo = runtime.media_library.repository
    [primary] = repo.list_roots()
    endpoint = (tmp_path / "unmounted").resolve()
    endpoint.mkdir()
    replacement = repo.create_root({
        "name": "Detached SMB", "host_path": str(endpoint), "downloader_path": "/smb",
        "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Archive",
    })
    before = repo.list_roots()
    if operation == "patch":
        response = media_client.patch(f"/api/v1/media-roots/{replacement['id']}", json={"is_primary": True})
    else:
        response = media_client.delete(f"/api/v1/media-roots/{primary['id']}", params={
            "replacement_primary_id": replacement["id"],
        })

    assert response.status_code in {400, 409}, response.text
    assert "SMB 挂载" in response.text
    assert repo.list_roots() == before
    assert graph_for(runtime).settings.downloads_host == Path(primary["host_path"])


def test_new_read_only_smb_requested_as_primary_is_rolled_back(media_client, tmp_path, monkeypatch):
    runtime = media_client.app.state.runtime
    manager = media_client.app.state.smb
    repo = runtime.media_library.repository
    before = repo.list_roots()
    archive = tmp_path / "archive"
    archive.mkdir()
    detached = []
    monkeypatch.setattr(manager, "endpoint", lambda _root_id: str(archive))
    monkeypatch.setattr(manager, "save_credentials", lambda *_args: None)
    monkeypatch.setattr(manager, "mount", lambda _root, *, persist: {"mounted": True, "writable": False})
    monkeypatch.setattr(manager, "detach_managed_root", lambda root: detached.append(root["id"]))

    result = media_client.post("/api/v1/media-roots/smb", json={
        "name": "Read-only share", "server": "fixture.test", "share": "Archive",
        "downloader_path": "/smb", "username": "reader", "password": "fixture-password", "make_primary": True,
    })

    assert result.status_code in {400, 409}, result.text
    assert "不可写入" in result.text
    assert repo.list_roots() == before
    assert len(detached) == 1


@pytest.mark.parametrize("storage", ["writable", "read-only", "server-read-only", "wrong-share"])
def test_replacement_uses_its_live_smb_share_and_permissions(media_client, tmp_path, monkeypatch, storage):
    runtime = media_client.app.state.runtime
    repo = runtime.media_library.repository
    [primary] = repo.list_roots()
    archive = (tmp_path / "archive").resolve()
    archive.mkdir()
    root = repo.create_root({
        "name": "Archive", "host_path": str(archive), "downloader_path": "/smb", "enabled": False,
        "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Archive",
    })
    mount_source = "//fixture.test/Other" if storage == "wrong-share" else "//fixture.test/Archive"
    read_text = Path.read_text

    def live_mount(path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            return f"43 40 0:84 / {archive} rw - cifs {mount_source} rw\n"
        if path.parent == Path("/proc/self/fdinfo"):
            return "pos:\t0\nmnt_id:\t43\n"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", live_mount)
    if storage == "read-only":
        _make_read_only(monkeypatch, archive)
    probes = []

    def status(row, *, probe_writable=False):
        probes.append((row["id"], probe_writable))
        return {"mounted": True, "writable": storage != "server-read-only"}

    monkeypatch.setattr(media_client.app.state.smb, "status", status)
    response = media_client.patch(f"/api/v1/media-roots/{root['id']}", json={"enabled": True, "is_primary": True})
    if storage == "writable":
        assert response.is_success, response.text
        assert repo.get_root(root["id"])["is_primary"] is True
        assert graph_for(runtime).settings.downloads_host == archive
    else:
        expected = "无法确认主媒体目录的 SMB 挂载" if storage == "wrong-share" else "不可写入"
        assert response.status_code == 400 and expected in response.text
        assert repo.get_root(root["id"])["enabled"] is False
        assert repo.get_root(primary["id"])["is_primary"] is True
    assert probes == ([(root["id"], True)] if storage in {"writable", "server-read-only"} else [])


def test_removing_primary_with_a_valid_replacement_preserves_its_media(media_client, tmp_path):
    runtime = media_client.app.state.runtime
    repo = runtime.media_library.repository
    [primary] = repo.list_roots()
    original = Path(primary["host_path"]) / "keep.mkv"
    original.write_bytes(b"retired media")
    archive = (tmp_path / "archive").resolve()
    archive.mkdir()
    new = repo.create_root({"name": "Archive", "host_path": str(archive), "downloader_path": "/archive"})
    response = media_client.delete(f"/api/v1/media-roots/{primary['id']}", params={"replacement_primary_id": new["id"]})

    assert response.is_success, response.text
    assert repo.get_root(primary["id"]) is None
    assert repo.get_root(new["id"])["is_primary"] is True
    assert graph_for(runtime).settings.downloads_host == archive
    assert original.read_bytes() == b"retired media"
