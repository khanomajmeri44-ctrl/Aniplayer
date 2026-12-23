"""Tests for app-managed SMB media roots."""

from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import MediaLibraryService
from ab_monitor.services.smb_mounts import (
    SmbMountError,
    SmbMountManager,
)
from test_smb_status_budget import install_smb_mountinfo


def _repo(tmp_path: Path) -> MediaRepository:
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    return MediaRepository(state)


def test_media_roots_gain_smb_columns_on_migration(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    local = repo.create_root({"name": "本地目录", "host_path": "/data/media"})
    assert local["mount_type"] == "local"
    smb = repo.create_root({
        "name": "SMB 目录",
        "mount_type": "smb",
        "host_path": "/mnt/aniplayer-smb/9",
        "smb_server": "10.220.110.35",
        "smb_share": "media",
        "smb_vers": "3.0",
    })
    assert smb["mount_type"] == "smb"
    assert smb["smb_server"] == "10.220.110.35"
    patched = repo.patch_root(smb["id"], {"smb_vers": "3.1.1"})
    assert patched["smb_vers"] == "3.1.1"


def test_validate_root_values_smb_branch_skips_filesystem_checks(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    # An existing primary keeps the SMB root non-primary: its branch must not
    # demand a qB container path or a locally browsable directory.
    repo.create_root({"name": "本地目录", "host_path": "/data/media", "is_primary": True})

    def unexpected_storage_check(*_args):
        raise AssertionError("A new secondary SMB root has no mount to inspect")

    stub = SimpleNamespace(
        repository=repo, canonical_directory=unexpected_storage_check, _managed_smb_mount_key=unexpected_storage_check,
    )
    checked = MediaLibraryService.validate_root_values(stub, {
        "name": "SMB",
        "mount_type": "smb",
        "host_path": "",
        "smb_server": "10.220.110.35",
        "smb_share": "/media share",
        "downloader_path": "",
        "is_primary": False,
    })
    assert checked["smb_server"] == "10.220.110.35"
    assert checked["smb_share"] == "media share"
    assert checked["mount_type"] == "smb"


def test_smb_mount_manager_helpers_and_credential_roundtrip(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    written: dict[str, bytes] = {}

    class FakeSettings:
        def __init__(self) -> None:
            self.services: dict = {}

        def private_payload(self) -> dict:
            return {"services": dict(self.services)}

        def patch_services(self, values: dict) -> None:
            self.services.update(values)

    class FakeMonitor:
        app_settings = FakeSettings()

    class Runtime:
        configuration = FakeMonitor.app_settings
        repository = object()

    manager = SmbMountManager(Runtime())

    def fake_run(args: list[str], *, stdin: bytes | None = None, timeout: int = 60):
        calls.append(args)
        if args[0] == "write-cred":
            written[args[1]] = stdin or b""
        return None

    manager._run = fake_run  # type: ignore[method-assign]

    manager.save_credentials(7, "agent", "secret", "WORKGROUP")
    assert calls[0][0] == "write-cred"
    assert b"username=agent" in written[manager.cred_path(7)]
    assert b"domain=WORKGROUP" in written[manager.cred_path(7)]
    stored = manager._credentials(7)
    assert stored == {"username": "agent", "domain": "WORKGROUP"}

    manager.delete_credentials(7)
    assert manager._credentials(7) == {}

    assert manager.endpoint(9) == "/mnt/aniplayer-smb/9"
    assert manager.unit_name(9) == "mnt-aniplayer\\x2dsmb-9"
    assert manager.source("10.220.110.35", "/media share/") == "//10.220.110.35/media share"


def test_mount_accepts_username_only_services_entry(tmp_path: Path) -> None:
    """Regression: services store intentionally holds username/domain without
    the password (password lives only in the root-only cred file); requiring
    "password" in the store made every mount fail with 缺少凭据 right after
    saving. Username presence proves save_credentials ran."""
    calls: list[list[str]] = []

    class FakeSettings:
        def __init__(self) -> None:
            self.services: dict = {"media_smb_credentials": {"3": {"username": "mediauser", "domain": ""}}}

        def private_payload(self) -> dict:
            return {"services": dict(self.services)}

        def patch_services(self, values: dict) -> None:
            self.services.update(values)

    class FakeMonitor:
        app_settings = FakeSettings()

    class Runtime:
        configuration = FakeMonitor.app_settings
        repository = object()

    manager = SmbMountManager(Runtime())
    manager._run = lambda args, *, stdin=None, timeout=60: calls.append(args)  # type: ignore[method-assign]

    root = {"id": 3, "host_path": manager.endpoint(3), "smb_server": "10.220.110.35",
            "smb_share": "Bangumi", "smb_vers": "auto"}
    status = manager.mount(root, persist=False)
    assert status["mounted"] is False or status is not None
    assert calls and calls[0][0] == "mount"
    assert calls[0][2] == "//10.220.110.35/Bangumi"


def test_mount_requires_saved_credentials() -> None:
    class FakeSettings:
        def private_payload(self) -> dict:
            return {"services": {}}

        def patch_services(self, values: dict) -> None:
            raise AssertionError("not expected")

    class FakeMonitor:
        app_settings = FakeSettings()

    class Runtime:
        configuration = FakeMonitor.app_settings
        repository = object()

    manager = SmbMountManager(Runtime())
    try:
        manager.mount({"id": 3, "host_path": manager.endpoint(3), "smb_server": "h", "smb_share": "s"})
    except SmbMountError as exc:
        assert "凭据" in str(exc)
    else:
        raise AssertionError("expected SmbMountError")


def test_real_settings_store_roundtrip_keeps_smb_credentials(tmp_path: Path) -> None:
    """Production bug: AppSettingsStore.merge() keeps only services keys that
    exist in default_data(). media_smb_credentials was not declared there, so
    patch_services() persisted it to SQLite but every private_payload() read
    dropped it again - mount() then always failed with 缺少 SMB 凭据 even
    though the user had just saved correct credentials."""
    from legacy_test_support import load_legacy_module, sqlite_settings_store

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    store = sqlite_settings_store(legacy, repository, tmp_path / "settings.json")

    class Runtime:
        configuration = store
        repository = object()

    manager = SmbMountManager(Runtime())
    calls: list[list[str]] = []
    manager._run = lambda args, *, stdin=None, timeout=60: calls.append(args)  # type: ignore[method-assign]

    manager.save_credentials(5, "mediauser", "secret", "")

    # The store's public payload must not leak usernames either.
    public = store.public_payload()["services"]
    assert "media_smb_credentials" not in public
    assert public["media_smb_credentials_root_ids"] == ["5"]

    # mount() must get past the credentials gate: with the merge bug this
    # raised 缺少 SMB 凭据 before any mount subcommand was issued.
    root = {"id": 5, "host_path": manager.endpoint(5), "smb_server": "10.220.110.35",
            "smb_share": "Bangumi", "smb_vers": "auto"}
    # The faked _run "succeeds"; only the credential gate matters here.
    with suppress(SmbMountError):
        manager.mount(root, persist=False)
    assert any(args[0] == "mount" for args in calls), "mount() aborted before invoking the helper"

    manager.delete_credentials(5)
    assert manager._credentials(5) == {}
    assert any(args[0] == "rm-cred" and args[1] == manager.cred_path(5) for args in calls)
    repository.engine.dispose()


def test_list_shares_classifies_smbclient_stdout_errors(monkeypatch) -> None:
    """smbclient prints auth failures to stdout with empty stderr (verified
    against Samba 4.23); classification must not depend on stderr alone."""
    from ab_monitor.services import smb_mounts

    def fake_run(argv, **kwargs):
        assert argv[0] == "smbclient"
        return subprocess.CompletedProcess(
            argv, 1, stdout="session setup failed: NT_STATUS_LOGON_FAILURE\n", stderr=""
        )

    monkeypatch.setattr(smb_mounts.subprocess, "run", fake_run)
    try:
        smb_mounts.list_shares("10.220.110.35", "user", "wrong")
    except SmbMountError as exc:
        assert "账号或密码被拒绝" in str(exc)
    else:
        raise AssertionError("expected SmbMountError")

    def negotiate_fail(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 1, stdout="protocol negotiation failed: NT_STATUS_INVALID_NETWORK_RESPONSE\n", stderr=""
        )

    monkeypatch.setattr(smb_mounts.subprocess, "run", negotiate_fail)
    try:
        smb_mounts.list_shares("10.220.110.35", "user", "pass")
    except SmbMountError as exc:
        assert "协议协商失败" in str(exc)
    else:
        raise AssertionError("expected SmbMountError")


def test_list_shares_parses_disk_shares(monkeypatch) -> None:
    from ab_monitor.services import smb_mounts

    stdout = "Domain=[WORKGROUP] OS=[Unix] Server=[Samba]\nDisk|media|main library\nDisk|media$|hidden\nIPC|IPC$|ipc\n"
    monkeypatch.setattr(
        smb_mounts.subprocess, "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=""),
    )
    shares = smb_mounts.list_shares("10.220.110.35", "user", "pass")
    assert shares == [{"name": "media", "comment": "main library"}]


def test_list_shares_rejects_control_chars_in_password() -> None:
    from ab_monitor.services import smb_mounts

    for bad in ("pass\nword", "pass\rword"):
        try:
            smb_mounts.list_shares("10.220.110.35", "user", bad)
        except SmbMountError as exc:
            assert "控制字符" in str(exc)
        else:
            raise AssertionError("expected SmbMountError")


def test_run_as_root_executes_helper_directly(monkeypatch) -> None:
    from ab_monitor.services import smb_mounts

    captured: dict = {}
    monkeypatch.setattr(smb_mounts.os, "geteuid", lambda: 0)

    def fake_run(command, **kwargs):
        captured["argv"] = command
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(smb_mounts.subprocess, "run", fake_run)
    manager = SmbMountManager(SimpleNamespace(configuration=None, repository=object()))
    manager._run(["umount", "/mnt/aniplayer-smb/1"])
    assert captured["argv"][0] == smb_mounts.HELPER_PATH
    assert captured["argv"][1:] == ["umount", "/mnt/aniplayer-smb/1"]


def test_unmount_remove_units_receives_credfile() -> None:
    calls: list[list[str]] = []

    class FakeSettings:
        def private_payload(self) -> dict:
            return {"services": {}}

        def patch_services(self, values: dict) -> None:
            return None

    manager = SmbMountManager(
        SimpleNamespace(configuration=FakeSettings(), repository=object())
    )
    manager._run = lambda args, *, stdin=None, timeout=60: calls.append(args)  # type: ignore[method-assign]

    root = {"id": 4, "host_path": manager.endpoint(4), "smb_server": "10.220.110.35", "smb_share": "media"}
    manager.unmount(root, remove_units=True)
    remove = next(args for args in calls if args[0] == "remove-units")
    assert remove[1] == manager.unit_name(4)
    assert remove[3] == manager.cred_path(4)

def test_systemd_path_unit_matches_systemd_escape() -> None:
    """mount 单元名必须等于 systemd-escape --path 的输出, 否则 systemd 以
    bad unit file setting 拒绝(生产实锤: mnt-aniplayer-smb-2.automount)。"""
    from ab_monitor.services.smb_mounts import systemd_path_unit

    # 以下向量与生产 systemd 259 的 systemd-escape --path 逐例比对。
    assert systemd_path_unit("/mnt/aniplayer-smb/2") == "mnt-aniplayer\\x2dsmb-2"
    assert systemd_path_unit("/mnt/data") == "mnt-data"
    assert systemd_path_unit("/mnt/data.01") == "mnt-data.01"
    assert systemd_path_unit("/mnt/foo bar") == "mnt-foo\\x20bar"
    assert systemd_path_unit("/") == "-"
    assert systemd_path_unit("mnt/aniplayer-smb/2/") == "mnt-aniplayer\\x2dsmb-2"
    # 与本机 systemd-escape 二进制交叉验证(仅在可用时, 如服务器/CI Linux)。
    escape = "/usr/bin/systemd-escape"
    if Path(escape).exists():
        for path in ("/mnt/aniplayer-smb/2", "/mnt/aniplayer.smb.2", "/data/番剧 01", "/"):
            expected = subprocess.run(
                [escape, "--path", path], capture_output=True, text=True, check=True,
            ).stdout.strip()
            assert systemd_path_unit(path) == expected


def test_smb_unit_name_derives_from_escaped_endpoint() -> None:
    assert SmbMountManager.unit_name(2) == "mnt-aniplayer\\x2dsmb-2"
    assert SmbMountManager.unit_name(17) == "mnt-aniplayer\\x2dsmb-17"

def test_persistent_mount_installs_units_without_plain_mount(tmp_path: Path) -> None:
    """持久挂载禁止先打普通挂载: automount 要求挂载点未被占用
    ("Path is already a mount point, refusing start", 生产实锤)。
    persist=True 只应走 install-units(内部由 systemd 清场并拉起 .mount)。"""
    calls: list[list[str]] = []

    class FakeSettings:
        def __init__(self) -> None:
            self.services: dict = {"media_smb_credentials": {"2": {"username": "mediauser", "domain": ""}}}

        def private_payload(self) -> dict:
            return {"services": dict(self.services)}

        def patch_services(self, values: dict) -> None:
            self.services.update(values)

    class FakeMonitor:
        app_settings = FakeSettings()

    class Runtime:
        configuration = FakeMonitor.app_settings
        repository = object()

    manager = SmbMountManager(Runtime())
    manager._run = lambda args, *, stdin=None, timeout=60: calls.append(args)  # type: ignore[method-assign]
    root = {"id": 2, "host_path": manager.endpoint(2), "smb_server": "10.220.110.35",
            "smb_share": "Bangumi", "smb_vers": "auto"}
    manager.mount(root, persist=True)
    assert [args[0] for args in calls] == ["disable-unit", "install-units"]
    assert calls[1][1] == "mnt-aniplayer\\x2dsmb-2"
    assert not any(args[0] == "mount" for args in calls)


def test_mount_writability_probe_preserves_existing_files(tmp_path: Path, monkeypatch) -> None:
    probe_name = tmp_path / ".aniplayer-write-probe"
    probe_name.write_bytes(b"user file")
    directory = tmp_path.resolve()
    install_smb_mountinfo(monkeypatch, {directory: ("42", "cifs", "//fixture.test/Media")})
    open_path = os.open
    probed = []

    def record_probe(path, flags, *args, **kwargs):
        if os.fsdecode(path).startswith(".aniplayer-write-probe-"):
            probed.append(os.fstat(kwargs["dir_fd"]).st_ino)
        return open_path(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", record_probe)
    manager = SmbMountManager(SimpleNamespace(configuration=None, repository=object()))
    monkeypatch.setattr(manager, "_credentials", lambda root_id: {"username": "fixture"})
    monkeypatch.setattr(manager, "install_units", lambda root: None)
    result = manager.mount({
        "id": 4, "mount_type": "smb", "host_path": str(directory),
        "smb_server": "fixture.test", "smb_share": "Media",
    })
    assert result["mounted"] is True and result["writable"] is True
    assert probed == [directory.stat().st_ino]
    assert probe_name.read_bytes() == b"user file"
    assert list(tmp_path.iterdir()) == [probe_name]


def test_reading_smb_status_does_not_write_to_share(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    endpoint = (tmp_path / "mounted").resolve()
    endpoint.mkdir()
    origin = {"Origin": "http://testserver"}
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        repo = client.app.state.runtime.media_library.repository
        root = repo.create_root({
            "name": "Fixture", "host_path": str(endpoint), "mount_type": "smb",
            "smb_server": "fixture.test", "smb_share": "Archive", "downloader_path": "/archive",
        })
        install_smb_mountinfo(monkeypatch, {endpoint: ("42", "cifs", "//fixture.test/Archive")})
        open_path = os.open

        def forbid_write_probe(path, flags, *args, **kwargs):
            assert not os.fsdecode(path).startswith(".aniplayer-write-probe-")
            return open_path(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", forbid_write_probe)
        detail = client.get(f"/api/v1/media-roots/{root['id']}/smb/status")
        assert detail.is_success
        assert detail.json()["status"]["mounted"] and detail.json()["status"]["writable"]
        listing = client.get("/api/v1/media-roots")
        assert listing.is_success
        [registered] = [row for row in listing.json()["items"] if row["id"] == root["id"]]
        assert registered["smb_status"] == detail.json()["status"]


def test_remove_smb_root_keeps_configuration_until_detach_and_credentials_succeed(tmp_path, monkeypatch):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    app = create_app(config_for(tmp_path))
    origin = {"Origin": "http://testserver"}
    calls = []
    failure = "umount"

    def execute(args, **kwargs):
        calls.append(args)
        if args[0] == failure:
            raise SmbMountError("fixture operation failed")

    with TestClient(app, base_url="http://testserver") as client:
        response = client.post("/api/auth/setup", headers=origin, json={"username": "owner", "password": "fixture-password-123"})
        assert response.status_code == 200
        runtime = client.app.state.runtime
        manager = client.app.state.smb
        repository = runtime.media_library.repository
        root = repository.create_root({
            "name": "fixture SMB", "mount_type": "smb", "host_path": manager.endpoint(1),
            "smb_server": "nas.test", "smb_share": "cartoons", "is_primary": False,
        })
        root_id = root["id"]
        monkeypatch.setattr(manager, "_run", execute)
        manager.save_credentials(root_id, "sample-user", "fixture-password")
        calls.clear()
        endpoint = f"/api/v1/media-roots/{root_id}"

        refused = client.delete(endpoint, headers=origin)
        assert not refused.is_success
        assert [args[0] for args in calls] == ["umount"]
        assert repository.get_root(root_id) is not None
        assert manager._credentials(root_id)["username"] == "sample-user"

        failure = "rm-cred"
        calls.clear()
        refused = client.delete(endpoint, headers=origin)
        assert not refused.is_success
        assert [args[0] for args in calls] == ["umount", "remove-units", "rm-cred"]
        assert calls[1][-1] == ""  # helper detaches without touching credentials
        assert repository.get_root(root_id) is not None
        assert manager._credentials(root_id)["username"] == "sample-user"

        failure = ""
        removed = client.delete(endpoint, headers=origin)
        assert removed.is_success, removed.text
        assert repository.get_root(root_id) is None
        assert manager._credentials(root_id) == {}


def test_partial_smb_creation_preserves_managed_root_if_rollback_cannot_detach(tmp_path, monkeypatch):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    app = create_app(config_for(tmp_path))
    origin = {"Origin": "http://testserver"}
    calls = []

    def execute(args, **kwargs):
        calls.append(args)
        if args[0] in {"install-units", "umount"}:
            raise SmbMountError("fixture operation failed")

    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        runtime = client.app.state.runtime
        manager = client.app.state.smb
        repo = runtime.media_library.repository
        if not repo.list_roots():
            repo.create_root({"name": "fixture Local", "host_path": str(tmp_path), "is_primary": True})
        monkeypatch.setattr(manager, "_run", execute)
        response = client.post("/api/v1/media-roots/smb", headers=origin, json={
            "name": "fixture SMB", "server": "nas.test", "share": "cartoons",
            "username": "sample-user", "password": "fixture-password",
        })
        assert not response.is_success
        roots = [root for root in repo.list_roots() if root["mount_type"] == "smb"]
        assert len(roots) == 1
        root = roots[0]
        assert root["host_path"] == manager.endpoint(root["id"])
        assert manager._credentials(root["id"])["username"] == "sample-user"
        assert "install-units" in [args[0] for args in calls]
        assert "rm-cred" not in [args[0] for args in calls]


@pytest.mark.parametrize("smb", [False, True])
def test_create_paused_media_root_and_run_first_scan_only_after_reenable(tmp_path, monkeypatch, smb):
    from ab_monitor.main import create_app
    from ab_monitor.worker import Worker
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    origin = {"Origin": "http://testserver"}
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "Archive E01.mp4").write_bytes(b"fixture video")
    payload = {"name": "Paused archive", "enabled": False, "auto_scan_on_change": False}
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        runtime = client.app.state.runtime
        library = runtime.media_library
        manager = client.app.state.smb
        repo = library.repository
        if not repo.list_roots():
            repo.create_root({"name": "Fixture Primary", "host_path": str(tmp_path / "default"),
                              "downloader_path": "/downloads"})
        endpoint = "/api/v1/media-roots"
        mount = {"path": str(archive.resolve()), "filesystem": "cifs", "source": "//fixture.test/archive"}
        monkeypatch.setattr(library, "scrape_item", lambda *args, **kwargs: None)
        if smb:
            endpoint += "/smb"
            payload.update(server="fixture.test", share="archive", username="reader", password="fixture-password")
            monkeypatch.setattr(manager, "endpoint", lambda root_id: str(archive))
            monkeypatch.setattr(manager, "save_credentials", lambda *args: None)
            monkeypatch.setattr(manager, "mount", lambda root, *, persist: {"mounted": True})
            monkeypatch.setattr(manager, "status", lambda root: {"mounted": True})
            monkeypatch.setattr("ab_monitor.services.media_library._safe_mount_paths", lambda **kwargs: [mount])
        else:
            payload["host_path"] = str(archive)

        response = client.post(endpoint, headers=origin, json=payload)
        assert response.is_success, response.text
        root = response.json()["item"]
        root_id = root["id"]
        assert not root["enabled"] and response.json()["job"] is None
        assert repo.get_root(root_id)["enabled"] is False
        assert not library.jobs.queries.find(lambda row: root_id in row.get("root_ids", []))

        endpoint = f"/api/v1/media-roots/{root_id}"
        updated = client.patch(endpoint, headers=origin, json={"enabled": True, "scan_interval_seconds": 0})
        assert updated.is_success and updated.json()["item"]["enabled"]
        assert root_id not in repo.due_root_ids()
        assert client.patch(endpoint, headers=origin, json={"enabled": False}).is_success

        reopened = StateRepository(runtime.repository.path)
        reopened.initialize()
        library.repository = MediaRepository(reopened)
        worker = Worker.__new__(Worker)
        worker.runtime = SimpleNamespace(repository=reopened, media_library=library, jobs=runtime.jobs)
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        assert not library.jobs.queries.find(lambda row: root_id in row.get("root_ids", []))

        assert client.patch(endpoint, headers=origin, json={"enabled": True}).is_success
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        [queued] = library.jobs.queries.find(lambda row: root_id in row.get("root_ids", []))
        assert queued["status"] == "queued"
        disconnected = tmp_path / "disconnected"
        archive.rename(disconnected)
        assert not library.run_scan_job(queued["id"])
        assert library.jobs.queries.get(queued["id"])["status"] == "failed"
        disconnected.rename(archive)
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        [retried] = library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        assert retried["id"] != queued["id"]
        assert library.run_scan_job(retried["id"])
        assert library.jobs.queries.get(retried["id"])["status"] == "succeeded"
        [indexed] = [row for row in repo.list_items() if row["root_id"] == root_id]
        [file] = repo.files_for_item(indexed["id"])
        assert file["filename"] == "Archive E01.mp4"

        assert client.patch(endpoint, headers=origin, json={"enabled": True}).is_success
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        assert not library.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))

        archive.rename(disconnected)
        stopped = client.patch(endpoint, headers=origin, json={"enabled": False})
        assert stopped.is_success, stopped.text
        assert not stopped.json()["item"]["enabled"]
        changed = client.patch(endpoint, headers=origin, json={"host_path": str(tmp_path / "does-not-exist")})
        assert not changed.is_success
        assert repo.get_root(root_id)["host_path"] == str(archive.resolve())


def test_disabling_a_new_primary_is_rejected_before_any_root_change(tmp_path):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    origin = {"Origin": "http://testserver"}
    archive = tmp_path / "archive"
    archive.mkdir()
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        library = client.app.state.runtime.media_library
        repo = library.repository
        if not repo.list_roots():
            repo.create_root({"name": "Fixture Primary", "host_path": str(tmp_path / "default"),
                              "downloader_path": "/downloads"})
        baseline = repo.list_roots()
        response = client.post("/api/v1/media-roots", headers=origin, json={
            "name": "Invalid primary", "host_path": str(archive), "downloader_path": "/replacement",
            "enabled": False, "is_primary": True,
        })
        assert response.status_code == 400 and response.json()["message"] == "主目录必须启用扫描"
        assert repo.list_roots() == baseline


def test_smb_creation_rejects_overlapping_share_before_making_another_mount(tmp_path, monkeypatch):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    origin = {"Origin": "http://testserver"}
    calls = []
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        runtime = client.app.state.runtime
        manager = client.app.state.smb
        repo = runtime.media_library.repository
        monkeypatch.setattr(manager, "save_credentials", lambda root_id, *args: calls.append(("credentials", root_id)))
        monkeypatch.setattr(manager, "mount", lambda root, **options: calls.append(("mount", root["id"])) or {"mounted": True})

        def add(server: str, share: str, version: str = "auto"):
            return client.post("/api/v1/media-roots/smb", headers=origin, json={
                "name": share, "server": server, "share": share, "vers": version,
                "username": "sample-user", "password": "fixture-password",
            })

        first = add("NAS.Test", "Anime/TV")
        assert first.is_success, first.text
        first_id = first.json()["item"]["id"]
        assert calls == [("credentials", first_id), ("mount", first_id)]
        for server, share in [("nas.test.", "/anime/TV/"), ("nas.test", "ANIME"), ("nas.test", "Anime/TV/Season1")]:
            rejected = add(server, share, "3.0")
            assert rejected.status_code == 409, rejected.text
            assert "SMB" in rejected.json()["detail"]
        assert calls == [("credentials", first_id), ("mount", first_id)]
        assert [row["id"] for row in repo.list_roots() if row["mount_type"] == "smb"] == [first_id]

        assert add("nas.test", "Anime/TVArchive").is_success
        assert add("other.test", "Anime/TV").is_success


def test_smb_repository_serializes_overlapping_share_claims(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    barrier = Barrier(2)

    def register(index: int):
        other = MediaRepository(StateRepository(repo.state.path))
        barrier.wait(5)
        try:
            row = other.create_root({
                "name": f"Fixture {index}", "mount_type": "smb", "host_path": f"/fixture/{index}",
                "downloader_path": f"/qb/{index}",
                "smb_server": ("[2001:0db8::1]", "2001:db8:0:0::1")[index],
                "smb_share": ("Video", "video/Anime")[index],
            })
        except ValueError as exc:
            assert "SMB" in str(exc)
            return None
        return row["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        registered = list(pool.map(register, range(2)))
    assert sum(value is not None for value in registered) == 1
    assert len(repo.list_roots()) == 1


def test_smb_repository_blocks_rebinding_to_an_existing_share(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    first = repo.create_root({
        "name": "Archive", "mount_type": "smb", "host_path": "/fixture/one",
        "smb_server": "nas.test", "smb_share": "Anime", "downloader_path": "/qb",
    })
    second = repo.create_root({
        "name": "Anime extras", "mount_type": "smb", "host_path": "/fixture/two",
        "smb_server": "nas.test", "smb_share": "Other", "enabled": False,
    })
    with pytest.raises(ValueError, match="SMB"):
        repo.patch_root(second["id"], {"smb_share": "ANIME/TV"})
    assert repo.get_root(second["id"])["smb_share"] == "Other"
    assert repo.patch_root(first["id"], {"smb_vers": "3.1.1"})["smb_vers"] == "3.1.1"
    with pytest.raises(ValueError, match="SMB"):
        repo.create_root({
            "name": "Other subdirectory", "mount_type": "smb", "host_path": "/fixture/subdirectory",
            "smb_server": "NAS.test.", "smb_share": "other/Season1",
        })

    # Existing duplicate roots can be edited or repaired without moving their data or IDs.
    from sqlalchemy import text

    with repo.state.engine.begin() as db:
        db.execute(text("UPDATE media_roots SET smb_share = 'Anime/TV' WHERE id = :id"), {"id": second["id"]})
    assert repo.patch_root(second["id"], {"name": "Legacy duplicate"})["id"] == second["id"]
