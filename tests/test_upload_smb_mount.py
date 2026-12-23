"""Uploads must never use a managed SMB endpoint's local fallback."""

from pathlib import Path

import pytest
from ab_monitor.main import create_app
from ab_monitor.uploads.mount_writes import UploadDirectories, UploadStorageUnavailable
from fastapi.testclient import TestClient
from test_metadata_callers import config_for
from test_upload_execution_domain import HASH, prepare_runtime_media


@pytest.mark.parametrize("mode", ["direct", "resumable"])
@pytest.mark.parametrize("mounted", ["detached", "wrong-share", "redirected"])
def test_upload_rejects_wrong_smb_storage_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, mounted: str,
) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={
            "username": "owner", "password": "fixture-password",
        }).is_success
        runtime, root, target, effects = prepare_runtime_media(tmp_path, client.app.state.runtime)
        repository = runtime.media_library.repository
        [primary] = repository.list_roots()
        repository.patch_root(primary["id"], {
            "host_path": str(root), "mount_type": "smb", "smb_server": "fixture.test", "smb_share": "Expected",
        })
        expected = b"old-original"
        if mounted == "redirected":
            original = root.rename(root.with_name("former-media"))
            local = tmp_path / "local-fallback"
            (local / "Show").mkdir(parents=True)
            expected = b"fallback file"
            (local / "Show" / target.name).write_bytes(expected)
            root.symlink_to(local, target_is_directory=True)
        read_text = Path.read_text

        def mountinfo(path, *args, **kwargs):
            if path == Path("/proc/self/mountinfo"):
                default = "40 39 0:83 / / rw - ext4 /dev/fixture rw\n"
                wrong = f"43 40 0:84 / {root} rw - cifs //fixture.test/Wrong rw\n"
                return default + (wrong if mounted == "wrong-share" else "")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", mountinfo)
        if mode == "direct":
            response = client.post("/api/upload", params={"hash": HASH, "filename": "01.mkv"}, content=b"0123456789")
        else:
            created = client.post("/api/v1/uploads", json={"filename": "01.mkv", "total_size": 10})
            assert created.is_success, created.text
            upload_id = created.json()["upload"]["id"]
            endpoint = f"/api/v1/uploads/{upload_id}"
            assert client.put(f"{endpoint}/chunks?index=0", content=b"0123456789").is_success
            response = client.post(f"{endpoint}/complete", json={"metadata": {"mode": "hash", "hash": HASH}})

        assert response.status_code in {400, 409}, response.text
        assert "SMB" in response.text
        assert target.read_bytes() == expected
        if mounted == "redirected":
            assert (original / "Show" / target.name).read_bytes() == b"old-original"
        assert set(root.iterdir()) == {target.parent}
        assert set(target.parent.iterdir()) == {target}
        assert not any(effect[0] in {"pause", "resume", "add"} for effect in effects)
        if mode == "resumable":
            owner = client.get("/api/v1/auth/state").json()["user"]["id"]
            row = runtime.repository.get_upload(upload_id, owner)
            assert row["state"] == "uploading"
            assert Path(row["temp_path"]).read_bytes() == b"0123456789"


def test_removed_managed_root_does_not_allow_redirected_writes(tmp_path: Path):
    namespace = tmp_path / "managed-smb"
    directories = UploadDirectories(list, lambda: namespace / "42", namespace)
    redirected = tmp_path / "redirected"
    with pytest.raises(UploadStorageUnavailable), directories.directory(redirected, True, 0o755):
        pytest.fail("A stale managed root must not create a local directory")
    assert not redirected.exists()
