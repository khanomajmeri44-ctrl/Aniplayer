"""Managed SMB status must identify the actual share and isolate slow roots."""

import os
import threading
import time
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from test_modern_architecture import config_for


@pytest.fixture
def status_client(tmp_path, monkeypatch):
    primary = tmp_path / "primary"
    primary.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(primary))
    with TestClient(create_app(config_for(tmp_path / "app")), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        yield client


def _smb_root(client, directory: Path, name: str):
    directory.mkdir()
    return client.app.state.runtime.media_library.repository.create_root({
        "name": name, "host_path": str(directory), "mount_type": "smb",
        "smb_server": "fixture.test", "smb_share": name,
    })


def install_smb_mountinfo(monkeypatch, records, *, opened_mount_id=None):
    read_text = Path.read_text
    descriptor_ids = {}
    open_path = os.open
    reads = []

    def read_mounts(path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            reads.append(path)
            lines = []
            for directory, (mount_id, kind, source) in records.items():
                escaped = str(directory).replace(" ", r"\040")
                lines.append(f"{mount_id} 40 0:84 / {escaped} rw - {kind} {source} rw\n")
            return "".join(lines)
        if path.parent == Path("/proc/self/fdinfo") and path.name in descriptor_ids:
            return f"mnt_id:\t{descriptor_ids[path.name]}\n"
        return read_text(path, *args, **kwargs)

    def observe_open(path, flags, *args, **kwargs):
        descriptor = open_path(path, flags, *args, **kwargs)
        directory = Path(os.fsdecode(path))
        if directory in records:
            descriptor_ids[str(descriptor)] = opened_mount_id or records[directory][0]
        return descriptor

    monkeypatch.setattr(Path, "read_text", read_mounts)
    monkeypatch.setattr(os, "open", observe_open)
    return reads


@pytest.mark.parametrize("kind,source", [("cifs", "//fixture.test/Other"), ("ext4", "/dev/fixture")])
def test_status_rejects_a_mounted_path_with_the_wrong_source(status_client, tmp_path, monkeypatch, kind, source):
    endpoint = (tmp_path / "mounted archive").resolve()
    root = _smb_root(status_client, endpoint, "Archive")
    install_smb_mountinfo(monkeypatch, {endpoint: ("43", kind, source)})
    monkeypatch.setattr(os.path, "ismount", lambda _path: True)
    single = status_client.get(f"/api/v1/media-roots/{root['id']}/smb/status")
    listing = status_client.get("/api/v1/media-roots")
    assert single.is_success and listing.is_success
    result = single.json()["status"]
    assert result["mounted"] is False
    assert result["mount_state"] == "mismatch"
    assert result["writable"] is False
    assert next(row for row in listing.json()["items"] if row["id"] == root["id"])["smb_status"] == result


def test_one_hung_share_does_not_hide_the_other_shares(status_client, tmp_path, monkeypatch):
    stalled = (tmp_path / "stalled").resolve()
    healthy = (tmp_path / "healthy").resolve()
    first = _smb_root(status_client, stalled, "Stalled")
    second = _smb_root(status_client, healthy, "Healthy")
    reads = install_smb_mountinfo(monkeypatch, {
        stalled: ("43", "cifs", "//fixture.test/Stalled"),
        healthy: ("44", "cifs", "//fixture.test/Healthy"),
    })
    released = threading.Event()
    begun = threading.Event()
    open_path = os.open

    def wait_for_fixture(path):
        if Path(path) == stalled:
            begun.set()
            released.wait(3)

    def stall_open(path, flags, *args, **kwargs):
        wait_for_fixture(path)
        return open_path(path, flags, *args, **kwargs)

    def stall_ismount(path):
        wait_for_fixture(path)
        return True

    monkeypatch.setattr(os, "open", stall_open)
    monkeypatch.setattr(os.path, "ismount", stall_ismount)
    try:
        start = time.monotonic()
        response = status_client.get("/api/v1/media-roots")
        elapsed = time.monotonic() - start
        assert response.is_success and begun.is_set()
        assert elapsed < 1.8
        statuses = {row["id"]: row.get("smb_status") for row in response.json()["items"]}
        assert statuses[first["id"]]["mount_state"] == "unknown"
        assert statuses[second["id"]]["mount_state"] == "mounted"
        assert statuses[second["id"]]["writable"] is True
        assert len(reads) == 1
    finally:
        released.set()


def test_overmounted_share_is_never_probed_for_writes(status_client, tmp_path, monkeypatch):
    endpoint = (tmp_path / "overmounted").resolve()
    root = _smb_root(status_client, endpoint, "Archive")
    install_smb_mountinfo(monkeypatch, {
        endpoint: ("43", "cifs", "//fixture.test/Archive"),
    }, opened_mount_id="44")
    open_path = os.open

    def no_file_creation(path, flags, *args, **kwargs):
        assert not os.fsdecode(path).startswith(".aniplayer-write-probe-")
        return open_path(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", no_file_creation)
    result = status_client.app.state.smb.status(root, probe_writable=True)
    assert result["mount_state"] == "unknown"
    assert result["writable"] is False
    assert not list(endpoint.iterdir())
