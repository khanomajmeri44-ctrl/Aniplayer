"""Real scan entry points with temporary files/SQLite and external probes replaced."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.capabilities.metadata import TmdbCapabilities
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import MEDIA_ID_OFFSET, MediaLibraryService
from job_domain_test_support import register_job_store

ACTOR = JobActor("scan-owner")


def fixture(tmp_path: Path, *, worker_lease: bool = False) -> tuple[MediaLibraryService, BackgroundJobService, str, int]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    cache = SqliteCacheAdapter(repository)
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs = register_job_store(BackgroundJobService(
        store, lease_alive=(lambda identifier: repository.lease_active(f"media-scan:{identifier}")) if worker_lease else None,
    ), store)
    root = tmp_path / "library"
    show = root / "测试作品 第二季"
    show.mkdir(parents=True)
    for i in range(1, 3):
        (show / f"EP{i:02d}.mp4").write_bytes(b"synthetic")
    configuration = SimpleNamespace(private_payload=lambda: {"ai": {}})
    ports = SimpleNamespace(
        roots=SimpleNamespace(host_path=lambda: root, downloader_path=lambda: "/downloads", ab_sync_ready=lambda: True),
        cache=cache, configuration=configuration, model=lambda: SimpleNamespace(available=lambda: False),
        bangumi=SimpleNamespace(search_subject=lambda query, force_refresh=False: {"data": []}),
        video_metadata=lambda path: {"duration": 10}, ffmpeg_path=lambda: "ffmpeg",
        static_dir=lambda: tmp_path / "static", provider_identity=lambda row: {},
    )
    runtime = SimpleNamespace(repository=repository, jobs=jobs.capabilities(), media_catalog=ports,
                              tmdb=TmdbCapabilities(configuration, cache, object()))
    service = MediaLibraryService(runtime)
    root_id = service.repository.list_roots()[0]["id"]
    job = jobs.submit(JobSubmission("media_scan", "scan", ACTOR, extra={"root_ids": [root_id]})).job
    return service, jobs, job["id"], root_id


@pytest.mark.parametrize(("source", "mount_root"), [
    ("//different.test/Anime/TV", "/TV"),
    ("//nas.test/Other/TV", "/TV"),
    ("//nas.test/Anime", "/Other"),
    ("//nas.test/Anime/TV", "/Other"),
    ("//nas.test/Anime/TV/Other", "/"),
    ("none", "/"),
])
def test_managed_smb_first_scan_refuses_mismatched_share_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, mount_root: str,
) -> None:
    service, jobs, initial, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    service.repository.patch_root(root_id, {"mount_type": "smb", "smb_server": "NAS.Test.", "smb_share": "Anime/TV"})
    mount = {"path": str(root), "filesystem": "cifs", "source": source, "mount_root": mount_root}
    monkeypatch.setattr(service, "scan_mounts", lambda: [mount])

    service.run_scan_job(initial)

    result = jobs.get(initial)
    assert result["status"] == "failed"
    assert result["result"]["failed_root_ids"] == [root_id]
    assert not service.repository.list_items()
    assert not service.repository.root_scan_mount_key(root_id)
    saved = service.repository.get_root(root_id)
    assert saved is not None and saved["status"] == "offline"
    assert "SMB 挂载来源与配置不一致" in saved["last_error"]
    assert "//" not in saved["last_error"]

    mount.update(source="//nas.test/anime/TV", mount_root="/TV")
    retry = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
    assert service.run_scan_job(retry["id"])
    assert jobs.get(retry["id"])["status"] == "succeeded"
    [item] = service.repository.list_items()
    assert {row["filename"] for row in service.repository.files_for_item(item["id"])} == {"EP01.mp4", "EP02.mp4"}


@pytest.mark.parametrize(("source", "mount_root"), [
    (r"//[2001:db8::1]/Media\040Library/TV\040Shows", "/"),
    (r"//[2001:db8::1]/Media\040Library/TV\040Shows", r"/TV\040Shows"),
    (r"//[2001:db8::1]/Media\040Library", r"/TV\040Shows"),
])
def test_managed_smb_scan_accepts_cifs_source_and_filesystem_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, mount_root: str,
) -> None:
    service, jobs, job, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    service.repository.patch_root(root_id, {
        "mount_type": "smb", "smb_server": "2001:0DB8:0:0::1", "smb_share": "MEDIA Library/TV Shows",
    })
    system_read = Path.read_text

    def mountinfo(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == Path("/proc/self/mountinfo"):
            return f"21 10 0:72 {mount_root} {root} rw - cifs {source} rw\n"
        if path.parent == Path("/proc/self/fdinfo"):
            return "pos:\t0\nmnt_id:\t21\n"
        return system_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mountinfo)
    assert service.run_scan_job(job)
    assert jobs.get(job)["status"] == "succeeded"
    assert service.repository.root_scan_mount_key(root_id)


def test_managed_smb_scan_refuses_mount_hidden_below_overmounted_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, jobs, job, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    service.repository.patch_root(root_id, {"mount_type": "smb", "smb_server": "nas", "smb_share": "media"})
    system_read = Path.read_text

    def mountinfo(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == Path("/proc/self/mountinfo"):
            return (
                f"20 10 0:71 / {root.parent} rw - tmpfs lower-layer rw\n"
                f"21 20 0:72 / {root} rw - cifs //nas/media rw\n"
                f"22 20 0:73 / {root.parent} rw - tmpfs upper-layer rw\n"
            )
        if path.parent == Path("/proc/self/fdinfo"):
            return "pos:\t0\nmnt_id:\t22\n"
        return system_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", mountinfo)

    assert not service.run_scan_job(job)
    assert jobs.get(job)["result"]["failed_root_ids"] == [root_id]
    assert not service.repository.list_items()


def test_managed_smb_recovers_after_a_legacy_scan_recorded_wrong_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ab_monitor.catalog.root_scan import scan_mount_key

    service, jobs, job, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    scope = service.repository.patch_root(root_id, {"mount_type": "smb", "smb_server": "nas", "smb_share": "media"})
    mount = {"path": str(root), "filesystem": "cifs", "source": "//nas/media", "mount_root": "/"}
    wrong_key = scan_mount_key({**mount, "source": "//nas/other"})
    service.repository.mark_missing_after_scan(root_id, [], [], scope=scope, mount_key=wrong_key)
    assert service.repository.root_scan_mount_key(root_id) == wrong_key
    monkeypatch.setattr(service, "scan_mounts", lambda: [mount])

    assert service.run_scan_job(job)
    assert jobs.get(job)["status"] == "succeeded"
    assert service.repository.root_scan_mount_key(root_id) == scan_mount_key(mount)
    assert service.repository.list_items()


def test_managed_smb_directory_change_after_discovery_preserves_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ab_monitor.services.media_library import discover_videos

    service, jobs, first, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    service.repository.patch_root(root_id, {"mount_type": "smb", "smb_server": "nas", "smb_share": "media/TV"})
    mount = {"path": str(root), "filesystem": "cifs", "source": "//nas/media", "mount_root": "/TV"}
    monkeypatch.setattr(service, "scan_mounts", lambda: [mount])
    assert service.run_scan_job(first)
    [item] = service.repository.list_items()
    indexed = service.repository.files_for_item(item["id"])
    (root / item["relative_path"] / "EP03.mp4").write_bytes(b"other content")

    def discover_and_change_directory(*args: Any, **kwargs: Any) -> list[Path]:
        found = discover_videos(*args, **kwargs)
        mount["mount_root"] = "/Other"
        return found

    monkeypatch.setattr("ab_monitor.services.media_library.discover_videos", discover_and_change_directory)
    retry = service.enqueue_scan([root_id], full=True, owner=None, system_task=True)

    assert not service.run_scan_job(retry["id"])
    assert jobs.get(retry["id"])["result"]["failed_root_ids"] == [root_id]
    assert service.repository.files_for_item(item["id"]) == indexed


@pytest.mark.parametrize("disconnect", ["unmounted", "replaced", "bind-replaced", "unreadable"])
def test_nested_mount_outage_preserves_its_index_and_scans_siblings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disconnect: str,
) -> None:
    from ab_monitor.repositories.media import MediaRepository

    service, jobs, initial, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    share = next(root.iterdir())
    top = {"path": str(root), "filesystem": "ext4", "source": "fixture-root"}
    child = {"path": str(share), "filesystem": "cifs", "source": "//fixture/media", "mount_root": "/catalog"}
    mounts = [top, child]
    monkeypatch.setattr(service, "scan_mounts", lambda: mounts.copy())
    service.run_scan_job(initial)
    assert jobs.get(initial)["status"] == "succeeded"
    [item] = service.repository.list_items()
    indexed = service.repository.files_for_item(item["id"])

    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    service.repository = MediaRepository(state)
    local = root / "Local Show"
    local.mkdir()
    (local / "Local Show E01.mp4").write_bytes(b"new local media")
    detached = tmp_path / "detached-share"
    scanning = os.scandir
    if disconnect == "unreadable":
        def scandir(path):
            if Path(path) == share:
                raise PermissionError("share unavailable")
            return scanning(path)

        monkeypatch.setattr(os, "scandir", scandir)
    else:
        share.rename(detached)
        share.mkdir()
        (share / "EP01.mp4").write_bytes(b"fallback must not replace the known file")
        if disconnect == "unmounted":
            mounts.remove(child)
        elif disconnect == "bind-replaced":
            mounts[1] = {**child, "mount_root": "/other-catalog"}
        else:
            mounts[1] = {**child, "source": "//another/media"}

    for _ in range(2):
        job = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
        assert service.run_scan_job(job["id"])  # Sibling updates still refresh the catalog.
    saved = service.repository.files_for_item(item["id"])
    assert [(row["fingerprint"], row["missing_scans"]) for row in saved] == [
        (row["fingerprint"], 0) for row in indexed
    ]
    assert service.repository.get_item(item["id"])["missing_scans"] == 0
    assert service.repository.get_root(root_id)["last_error"]
    assert any(row["relative_path"] == local.name for row in service.repository.list_items())
    last_job = jobs.get(job["id"])
    assert last_job["status"] == "failed" and last_job["result"]["failed_root_ids"] == [root_id]
    assert not last_job["result"]["roots"]

    if disconnect == "unreadable":
        monkeypatch.setattr(os, "scandir", scanning)
    else:
        share.rename(tmp_path / "fallback")
        detached.rename(share)
        mounts[:] = [top, child]

    (share / "EP01.mp4").unlink()
    for _ in range(2):
        job = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
        assert service.run_scan_job(job["id"])
        assert jobs.get(job["id"])["status"] == "succeeded"
    assert not service.repository.get_root(root_id)["last_error"]
    assert [row["filename"] for row in service.repository.files_for_item(item["id"])] == ["EP02.mp4"]


def test_nested_mount_database_upgrade_and_mixed_item_reconciliation(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.repositories.media import MediaRepository
    from sqlalchemy import text

    service, jobs, initial, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path().resolve()
    show = next(root.iterdir())
    share = show / "Storage"
    share.mkdir()
    (show / "EP02.mp4").rename(share / "EP02.mp4")
    nested = {"path": str(share), "filesystem": "nfs", "source": "fixture:/share"}
    mounts = [{"path": str(root), "filesystem": "ext4", "source": "fixture-root"}, nested]
    monkeypatch.setattr(service, "scan_mounts", lambda: mounts.copy())

    with service.repository.state.engine.begin() as connection:
        connection.execute(text("ALTER TABLE media_roots DROP COLUMN scan_submounts_json"))
    reopened = StateRepository(tmp_path / "state.db")
    reopened.initialize()
    reopened.initialize()
    service.repository = MediaRepository(reopened)
    assert service.repository.root_scan_submounts(root_id) == ({}, "")
    service.run_scan_job(initial)
    assert jobs.get(initial)["status"] == "succeeded"
    assert set(service.repository.root_scan_submounts(root_id)[0]) == {share.relative_to(root).as_posix()}

    [item] = service.repository.list_items()
    (show / "EP01.mp4").unlink()
    (share / "EP02.mp4").rename(tmp_path / "detached-video")
    mounts.remove(nested)
    for _ in range(2):
        service.scan_root(root_id)
    rows = service.repository.files_for_item(item["id"], available_only=False)
    assert {row["filename"]: (row["available"], row["missing_scans"]) for row in rows} == {
        "EP01.mp4": (False, 2),
        "EP02.mp4": (True, 0),
    }
    assert service.repository.get_item(item["id"])["available"]


@pytest.mark.parametrize("preexisting_index", [False, True])
def test_auto_layout_keeps_existing_file_ownership_as_flat_videos_arrive(
    tmp_path: Path, preexisting_index: bool,
) -> None:
    from ab_monitor.repositories.media import MediaRepository
    from sqlalchemy import text

    service, jobs, initial, root_id = fixture(tmp_path)
    service.run_scan_job(initial)
    assert jobs.get(initial)["status"] == "succeeded"
    root = service.capabilities.roots.host_path()
    [item] = service.repository.list_items()
    original = service.repository.files_for_item(item["id"])
    assert item["relative_path"] != "."
    identifier = MEDIA_ID_OFFSET + item["id"]
    before = service.lookup_virtual_item(identifier)
    assert before["id"] == identifier
    progress_key = f"{identifier}:1:0"
    service.repository.state.update_watch_progress("viewer", progress_key, {
        "bangumi_id": identifier, "episode": 1, "file": 0, "position": 4.25, "duration": 10,
    })
    if preexisting_index:
        with service.repository.state.engine.begin() as connection:
            connection.execute(text("UPDATE media_roots SET scan_submounts_json = '{}'"))

    for index in range(3):
        (root / f"Flat E0{index + 1}.mp4").write_bytes(b"another video")
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    service.repository = MediaRepository(state)
    for _ in range(2):
        job = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
        assert service.run_scan_job(job["id"])
        assert jobs.get(job["id"])["status"] == "succeeded"

    saved = service.repository.get_item(item["id"])
    assert saved["available"] and saved["library_key"] == item["library_key"]
    assert [(row["id"], row["missing_scans"]) for row in service.repository.files_for_item(item["id"])] == [
        (row["id"], 0) for row in original
    ]
    assert service.lookup_virtual_item(identifier)["id"] == before["id"]
    assert state.get_preferences("viewer")["watch_progress"][progress_key]["position"] == 4.25
    items = {row["relative_path"]: row for row in service.repository.list_items()}
    assert len(service.repository.files_for_item(items["."]["id"])) == 3


def test_auto_layout_keeps_single_work_group_when_flat_files_disappear(tmp_path: Path) -> None:
    service, _, initial, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path()
    top_level = [root / "EP03.mp4", root / "EP04.mp4"]
    for path in top_level:
        path.write_bytes(b"flat media")
    service.run_scan_job(initial)
    [item] = service.repository.list_items()
    assert item["relative_path"] == "."
    nested_paths = {
        row["id"] for row in service.repository.files_for_item(item["id"]) if "/" in row["relative_path"]
    }
    assert len(nested_paths) == 2

    for path in top_level:
        path.unlink()
    for _ in range(2):
        service.scan_root(root_id)
    assert {row["id"] for row in service.repository.files_for_item(item["id"])} == nested_paths
    assert [row["id"] for row in service.repository.list_items()] == [item["id"]]


def test_auto_layout_waits_for_distinguishing_paths_and_honors_explicit_layout_changes(tmp_path: Path) -> None:
    service, jobs, initial, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path()
    show = next(root.iterdir())
    videos = sorted(show.iterdir())
    videos[0].rename(root / "Flat E01.mp4")
    videos[1].rename(tmp_path / "EP02.mp4")
    service.run_scan_job(initial)
    assert jobs.get(initial)["status"] == "succeeded"
    [flat] = service.repository.list_items()
    assert flat["relative_path"] == "."
    assert not service.repository.root_scan_submounts(root_id)[1]

    for index in range(1, 5):
        (show / f"EP0{index}.mp4").write_bytes(b"standalone show")
    service.scan_root(root_id)
    assert service.repository.root_scan_submounts(root_id)[1] == "library"
    assert len(service.repository.files_for_item(flat["id"])) == 1
    assert any(row["relative_path"] == show.name for row in service.repository.list_items())

    service.repository.patch_root(root_id, {"layout_mode": "single"})
    service.scan_root(root_id)
    assert len(service.repository.files_for_item(flat["id"])) == 5
    service.repository.patch_root(root_id, {"layout_mode": "auto"})
    service.scan_root(root_id)
    assert service.repository.root_scan_submounts(root_id)[1] == "library"


def test_new_root_can_run_its_initial_scan_without_periodic_scans(tmp_path: Path) -> None:
    from ab_monitor.worker import Worker

    service, jobs, initial, _ = fixture(tmp_path)
    service.run_scan_job(initial)
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "EP01.mp4").write_bytes(b"new episode")
    root = service.repository.create_root({
        "name": "Archive", "host_path": str(archive), "scan_interval_seconds": 0,
    })
    root_id = root["id"]
    assert root["scan_interval_seconds"] == 0
    assert root["next_scan_at"] is None

    worker = Worker.__new__(Worker)
    worker.last_media_schedule = 0
    worker.runtime = SimpleNamespace(media_library=service)
    worker.schedule_media_scans()
    assert not service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))

    scan = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
    service.run_scan_job(scan["id"])
    assert jobs.get(scan["id"])["status"] == "succeeded"
    assert root_id not in service.repository.due_root_ids(time.time() + 31_536_000)
    assert service.repository.get_root(root_id)["next_scan_at"] is None


@pytest.mark.parametrize("interval", [0, 3600, 86400])
def test_changing_periodic_interval_reschedules_from_last_scan(
    tmp_path: Path, interval: int,
) -> None:
    service, _, initial, root_id = fixture(tmp_path)
    service.run_scan_job(initial)
    repository = service.repository
    original = repository.get_root(root_id)
    assert original["next_scan_at"] == original["last_scan_at"] + 21600

    updated = repository.patch_root(root_id, {"scan_interval_seconds": interval})
    if not interval:
        assert updated["next_scan_at"] is None
        assert root_id not in repository.due_root_ids(original["next_scan_at"])
        restarted = repository.patch_root(root_id, {"scan_interval_seconds": 3600})
        assert restarted["next_scan_at"] == original["last_scan_at"] + 3600
        return

    next_scan = original["last_scan_at"] + interval
    assert updated["next_scan_at"] == next_scan
    assert root_id not in repository.due_root_ids(next_scan - 1)
    assert root_id in repository.due_root_ids(next_scan)


def test_saving_interval_preserves_a_scan_due_to_root_configuration_change(tmp_path: Path) -> None:
    service, _, initial, root_id = fixture(tmp_path)
    service.run_scan_job(initial)
    repository = service.repository

    repository.patch_root(root_id, {"recursive_depth": 2})
    updated = repository.patch_root(root_id, {"scan_interval_seconds": 86400})

    assert updated["status"] == "pending"
    assert root_id in repository.due_root_ids()


@pytest.mark.parametrize("smb", [False, True])
def test_media_root_api_keeps_initial_scan_when_periodic_is_disabled(tmp_path: Path, monkeypatch, smb: bool) -> None:
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_modern_architecture import config_for

    origin = {"Origin": "http://testserver"}
    archive = tmp_path / "archive"
    archive.mkdir()
    body: dict[str, Any] = {"name": "Archive", "scan_interval_seconds": 0}
    with TestClient(create_app(config_for(tmp_path)), base_url=origin["Origin"]) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "fixture-password-123",
        }).is_success
        runtime = client.app.state.runtime
        manager = client.app.state.smb
        repository = runtime.media_library.repository
        if not repository.list_roots():
            repository.create_root({"name": "Library", "host_path": str(tmp_path / "library"), "is_primary": True})

        endpoint = "/api/v1/media-roots"
        if smb:
            endpoint += "/smb"
            body.update(server="nas.test", share="archive", username="reader", password="fixture-password")
            monkeypatch.setattr(manager, "save_credentials", lambda *args: None)
            monkeypatch.setattr(manager, "mount", lambda root, *, persist: {"mounted": True})
        else:
            body["host_path"] = str(archive)
        response = client.post(endpoint, headers=origin, json=body)
        assert response.is_success, response.text
        root, job = (response.json()[key] for key in ("item", "job"))
        assert root["scan_interval_seconds"] == 0
        assert root["next_scan_at"] is None
        assert runtime.media_library.jobs.queries.get(job["id"])["root_ids"] == [root["id"]]
        assert root["id"] not in repository.due_root_ids()


def test_offline_root_does_not_stop_the_rest_of_the_scan(tmp_path: Path) -> None:
    from ab_monitor.worker import Worker

    service, jobs, baseline_job, primary = fixture(tmp_path)
    service.run_scan_job(baseline_job)
    primary_path = service.capabilities.roots.host_path()
    primary_path.rename(tmp_path / "disconnected")

    available_path = tmp_path / "available"
    episode = available_path / "另一个作品" / "EP01.mp4"
    episode.parent.mkdir(parents=True)
    episode.write_bytes(b"new episode")
    available = service.repository.create_root({"name": "Available", "host_path": str(available_path)})["id"]

    job = service.enqueue_scan([primary, available], full=False, owner=None, system_task=True)
    refreshes: list[bool] = []
    worker = Worker.__new__(Worker)
    worker.owner = "media-scan-worker"
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.runtime = SimpleNamespace(repository=service.repository.state, media_library=service)
    worker.refresh_controller = SimpleNamespace(request_soon=lambda: refreshes.append(True))
    worker.start_media_scan(job["id"])
    scan_thread = worker.media_scan_thread
    assert scan_thread is not None
    scan_thread.join(timeout=5)
    assert not scan_thread.is_alive()

    root = service.repository.get_root(available)
    assert root["status"] == "online" and root["last_scan_at"] is not None
    original = service.repository.get_root(primary)
    assert original["status"] == "offline" and original["last_error"]
    items = {item["root_id"]: item for item in service.repository.list_items(available_only=True)}
    assert len(service.repository.files_for_item(items[primary]["id"])) == 2
    [new_file] = service.repository.files_for_item(items[available]["id"])
    assert new_file["filename"] == episode.name
    result = jobs.get(job["id"])
    assert result["status"] == "failed"
    assert result["result"]["failed_root_ids"] == [primary]
    assert [row["root_id"] for row in result["result"]["roots"]] == [available]
    assert jobs.public_projection(result)["message"] == "扫描部分完成：1 个目录成功，1 个目录失败。"
    assert refreshes == [True]

    (tmp_path / "disconnected").rename(primary_path)
    retry = service.enqueue_scan([primary, available], full=False, owner=None, system_task=True)
    service.run_scan_job(retry["id"])
    assert jobs.get(retry["id"])["status"] == "succeeded"
    assert service.repository.get_root(primary)["status"] == "online"


@pytest.mark.parametrize("file_returns", [True, False])
def test_first_healthy_miss_is_confirmed_without_a_periodic_full_scan(tmp_path: Path, monkeypatch, file_returns: bool) -> None:
    from ab_monitor.worker import Worker

    service, jobs, initial, root_id = fixture(tmp_path)
    service.repository.patch_root(root_id, {"scan_interval_seconds": 0})
    assert service.run_scan_job(initial)
    media = service.capabilities.roots.host_path()
    removed = media / "测试作品 第二季" / "EP01.mp4"
    removed.unlink()
    first = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
    assert service.run_scan_job(first["id"])
    [item] = service.repository.list_items(available_only=True)

    def indexed_file():
        return next(row for row in service.repository.files_for_item(item["id"], available_only=False)
                    if row["filename"] == removed.name)

    assert indexed_file()["missing_scans"] == 1 and indexed_file()["available"]
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=service.repository.state, jobs=jobs.capabilities())
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert not service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
    now = time.time() + 120
    monkeypatch.setattr(time, "time", lambda: now)
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    [confirmation] = service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
    assert confirmation["root_ids"] == [root_id]
    if file_returns:
        removed.write_bytes(b"returned media")
    else:
        media.rename(tmp_path / "disconnected")
        assert not service.run_scan_job(confirmation["id"])
        assert indexed_file()["missing_scans"] == 1 and indexed_file()["available"]
        (tmp_path / "disconnected").rename(media)
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        [confirmation] = service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))

    assert service.run_scan_job(confirmation["id"])
    assert indexed_file()["available"] == file_returns
    assert indexed_file()["missing_scans"] == (0 if file_returns else 2)
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert not service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))


@pytest.mark.parametrize("rebind", [True, False])
def test_missing_confirmation_respects_root_rebind_or_scan_cancellation(tmp_path: Path, monkeypatch, rebind: bool) -> None:
    from ab_monitor.worker import Worker

    service, jobs, initial, root_id = fixture(tmp_path)
    assert service.run_scan_job(initial)
    media = service.capabilities.roots.host_path()
    (media / "测试作品 第二季" / "EP01.mp4").unlink()
    first = service.enqueue_scan([root_id], full=False, owner=None, system_task=True)
    assert service.run_scan_job(first["id"])
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=service.repository.state, jobs=jobs.capabilities())
    now = time.time() + 120
    monkeypatch.setattr(time, "time", lambda: now)

    if rebind:
        replacement = tmp_path / "replacement"
        replacement.mkdir()
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
    else:
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        [confirmation] = service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))
        assert jobs.job_action({"job_id": confirmation["id"], "action": "cancel"}, JobActor.system())["ok"]

    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert not service.jobs.queries.find(lambda _: True, statuses=frozenset({"queued"}))


def test_worker_scan_recovers_on_lease_expiry_and_fences_the_old_probe(tmp_path: Path) -> None:
    """A dead scan lease must resume promptly even if its last progress is fresh."""
    from ab_monitor.worker import Worker

    service, jobs, job_id, root_id = fixture(tmp_path, worker_lease=True)
    repository = service.repository.state
    entered = threading.Event()
    release = threading.Event()

    def probe(path: Path) -> dict[str, Any]:
        entered.set()
        assert release.wait(10)
        return {"duration": 1234}

    service.capabilities.video_metadata = probe
    worker = Worker.__new__(Worker)
    worker.owner = "old-scan-worker"
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.runtime = SimpleNamespace(repository=repository, media_library=service)
    worker.start_media_scan(job_id)
    try:
        # Starting the real worker and opening SQLite may be descheduled on a
        # busy test host. This handshake is not the lease-expiry or shutdown
        # deadline; keep those assertions below unchanged.
        assert entered.wait(20), {
            "job": jobs.get(job_id),
            "worker_alive": worker.media_scan_thread.is_alive(),
        }
        old_token = jobs.get(job_id)["exec_token"]
        assert jobs.recover_stale()["recovered"] == 0  # still has a live lease
        # Expire only this temporary lease, without a three-minute sleep.
        assert repository.acquire_lease(f"media-scan:{job_id}", f"{worker.owner}:{job_id}", 0)
        assert jobs.recover_stale()["recovered"] == 1
        assert jobs.get(job_id)["status"] == "queued"
        claim = jobs.claim(job_id, expected_type="media_scan")
        assert claim.ok and claim.token != old_token
        service.repository.update_root_scan_state(root_id, status="online", error="new-executor")
        assert jobs.complete(job_id, token=claim.token).ok
    finally:
        release.set()
        worker.media_scan_thread.join(timeout=5)
    assert not worker.media_scan_thread.is_alive()
    assert jobs.get(job_id)["status"] == "succeeded"
    root = service.repository.get_root(root_id)
    assert root["last_scan_at"] is None and root["last_error"] == "new-executor"
    item = service.repository.list_items()[0]
    assert not service.repository.files_for_item(item["id"])[0]["media_info"]


@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_scan_probe_return_cannot_write_after_execution_stops(tmp_path: Path, loss: str) -> None:
    service, jobs, job_id, root_id = fixture(tmp_path)
    calls: list[str] = []

    def probe(path: Path) -> dict[str, Any]:
        calls.append(path.name)
        if loss == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job_id).ok
            service.repository.update_root_scan_state(root_id, status="online", error="new-executor")
        return {"duration": 1234}

    service.capabilities.video_metadata = probe
    service.run_scan_job(job_id)
    items = service.repository.list_items()
    files = service.repository.files_for_item(items[0]["id"])
    assert calls == ["EP01.mp4"]
    assert len(files) == 1 and not files[0]["media_info"]
    root = service.repository.get_root(root_id)
    assert root["last_scan_at"] is None
    if loss == "recover":
        assert jobs.get(job_id)["status"] == "running"
        assert root["last_error"] == "new-executor"
    else:
        assert jobs.get(job_id)["status"] == "canceled"
        assert root["status"] == "online" and root["last_error"] == "扫描已取消"


@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_metadata_search_stop_prevents_next_query_and_cache_write(tmp_path: Path, loss: str) -> None:
    service, jobs, job_id, _root_id = fixture(tmp_path)
    calls: list[str] = []

    def search(query: str, force_refresh: bool = False) -> dict[str, Any]:
        calls.append(query)
        if loss == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job_id).ok
        return {"data": []}

    service.capabilities.bangumi.search_subject = search
    service.run_scan_job(job_id)
    assert len(calls) == 1
    key = hashlib.sha256(calls[0].casefold().encode()).hexdigest()
    assert service.repository.state.get_cache_entry("media_bangumi_search", key) is None
    assert service.repository.list_items()[0]["scrape_state"] == "pending"
    assert jobs.get(job_id)["status"] == ("canceled" if loss == "cancel" else "running")


@pytest.mark.parametrize("mode", ["rank", "frames"])
@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_scan_model_stop_never_persists_decision_or_cache(tmp_path: Path, mode: str, loss: str) -> None:
    service, jobs, job_id, _root_id = fixture(tmp_path)
    calls: list[str] = []
    service.capabilities.configuration.private_payload = lambda: {"ai": {"scrape_frame_identify": mode == "frames"}}
    service.capabilities.bangumi.search_subject = lambda query, force_refresh=False: {"data": [
        {"id": 42, "name_cn": "测试", "platform": "TV", "date": "2020-01-01"}]}
    # The external ffmpeg boundary returns a synthetic JPEG; real scan paths,
    # candidate ranking, model request construction and DB writes remain real.
    service._extract_video_frames = lambda path, count=3: [b"\xff\xd8synthetic"]

    def chat(messages: list[dict[str, Any]], max_tokens: int = 900) -> dict[str, Any]:
        calls.append(type(messages[1]["content"]).__name__)
        if loss == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job_id).ok
        return {"provider": "bangumi", "provider_id": "42", "confidence": 0.99}

    service.capabilities.model = lambda: SimpleNamespace(available=lambda: True, chat_json=chat)
    service.run_scan_job(job_id)
    assert calls == ["list" if mode == "frames" else "str"]
    assert jobs.get(job_id)["status"] == ("canceled" if loss == "cancel" else "running")
    item = service.repository.list_items()[0]
    assert item["scrape_state"] == "pending" and not item["bangumi_subject_id"]
    assert service.repository.list_reviews() == []
    assert service.repository.state.iter_cache("media_scrape_llm") == []
    assert service.repository.state.iter_cache("media_scrape_frame") == []


def test_scan_inner_progress_uses_current_execution_token(tmp_path: Path) -> None:
    service, jobs, job_id, _root_id = fixture(tmp_path)
    directory = service.capabilities.roots.host_path() / "测试作品 第二季"
    for i in range(3, 6):
        (directory / f"EP{i:02d}.mp4").write_bytes(b"synthetic")
    observed: list[int] = []

    def probe(path: Path) -> dict[str, Any]:
        if path.name == "EP05.mp4":
            observed.append(jobs.get(job_id)["percent"])
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return {"duration": 1234}

    service.capabilities.video_metadata = probe
    service.run_scan_job(job_id)
    assert observed and observed[0] >= 50
    assert jobs.get(job_id)["status"] == "canceled"


def test_scan_skips_file_vanished_between_enumeration_and_stat(tmp_path: Path) -> None:
    """并发取回/移动会在枚举后改名文件(.part 替换); 扫描须跳过消失文件而非整轮崩溃。"""
    service, jobs, job_id, root_id = fixture(tmp_path)
    show = service.capabilities.roots.host_path() / "测试作品 第二季"
    vanished = show / "GONE.mp4"
    service._video_paths = lambda root, config, canceled: [vanished, show / "EP01.mp4", show / "EP02.mp4"]
    service.run_scan_job(job_id)
    assert jobs.get(job_id)["status"] == "succeeded", jobs.get(job_id)
    item = service.repository.list_items()[0]
    names = sorted(f["filename"] for f in service.repository.files_for_item(item["id"]))
    assert names == ["EP01.mp4", "EP02.mp4"]
    assert service.repository.get_root(root_id)["status"] == "online"


def test_cancel_racing_final_completion_is_acknowledged(tmp_path: Path) -> None:
    service, jobs, job_id, root_id = fixture(tmp_path)
    original = jobs.complete

    def complete(identifier: str, **kwargs: Any) -> Any:
        jobs.job_action({"job_id": identifier, "action": "cancel"}, ACTOR)
        return original(identifier, **kwargs)

    jobs.complete = complete
    service.run_scan_job(job_id)
    assert jobs.get(job_id)["status"] == "canceled"
    assert service.repository.get_root(root_id)["last_error"] == "扫描已取消"


@pytest.mark.parametrize("outcome", ["response", "retryable_error", "wait"])
@pytest.mark.parametrize("loss", ["cancel", "recover"])
def test_tmdb_internal_stop_blocks_retries_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    outcome: str, loss: str) -> None:
    import io

    from ab_monitor.integrations import tmdb

    service, jobs, job_id, root_id = fixture(tmp_path)
    service.repository.patch_root(root_id, {"source_priority": ["tmdb"]})
    service.capabilities.configuration.private_payload = lambda: {
        "metadata": {"tmdb_enabled": True, "tmdb_bearer_token": "synthetic"}}
    calls: list[str] = []
    waits: list[float] = []

    def stop() -> None:
        if loss == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job_id).ok

    def open_response(request: Any, **kwargs: Any) -> io.BytesIO:
        calls.append(request.full_url)
        if outcome != "wait":
            stop()
        if outcome != "response":
            raise TimeoutError("synthetic transport timeout")
        return io.BytesIO(b'{"results": []}')

    def wait(seconds: float) -> None:
        waits.append(seconds)
        stop()

    monkeypatch.setattr(tmdb.time, "sleep", wait)
    service.tmdb.capabilities = TmdbCapabilities(service.capabilities.configuration, service.capabilities.cache,
                                               SimpleNamespace(open=open_response, timeout_seconds=20))
    service.run_scan_job(job_id)
    assert len(calls) == 1
    assert service.repository.state.iter_cache("tmdb_search") == []
    assert jobs.get(job_id)["status"] == ("canceled" if loss == "cancel" else "running")
    if outcome == "wait":
        assert waits and max(waits) <= 0.1


def test_canceling_scan_preserves_reconfigured_roots_pending_state(tmp_path: Path) -> None:
    service, jobs, job_id, root_id = fixture(tmp_path)
    replacement = tmp_path / "replacement"
    replacement.mkdir()

    def probe(_path: Path) -> dict[str, Any]:
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
        jobs.job_action({"job_id": job_id, "action": "cancel"}, ACTOR)
        return {"duration": 1234}

    service.capabilities.video_metadata = probe
    service.run_scan_job(job_id)

    root = service.repository.get_root(root_id)
    assert jobs.get(job_id)["status"] == "canceled"
    assert root["status"] == "pending"
    assert root["last_error"] == ""


@pytest.mark.parametrize("preserve_size", [True, False])
def test_incremental_scan_refreshes_replaced_file_metadata(tmp_path: Path, preserve_size: bool) -> None:
    service, _jobs, _job_id, root_id = fixture(tmp_path)
    directory = service.capabilities.roots.host_path() / "测试作品 第二季"
    video = directory / "EP01.mp4"
    calls = []

    def run_probe(_cmd, path, **_kwargs):
        calls.append(path.name)
        replaced = path.read_bytes().startswith(b"x")
        return subprocess.CompletedProcess([], 0, json.dumps({
            "format": {"duration": "20" if replaced else "10"},
            "streams": [{"codec_type": "video", "width": 1280, "height": 720,
                         "codec_name": "hevc" if replaced else "h264"}],
        }).encode(), b"")

    probe = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="fixture"),
        cache=service.capabilities.cache, probe=SimpleNamespace(run_probe=run_probe),
    )
    service.capabilities.video_metadata = probe.video_metadata
    service.scan_root(root_id)
    assert calls == ["EP01.mp4", "EP02.mp4"]
    calls.clear()
    item = service.repository.list_items()[0]
    original = service.repository.files_for_item(item["id"])[0]
    before = video.stat()
    stage = video.with_suffix(".next")
    stage.write_bytes(b"x" * (before.st_size + (0 if preserve_size else 1)))
    os.utime(stage, ns=(before.st_atime_ns, before.st_mtime_ns))
    stage.replace(video)
    result = service.scan_root(root_id)
    current = service.repository.files_for_item(item["id"])[0]
    assert current["id"] == original["id"]
    assert current["fingerprint"] != original["fingerprint"]
    assert (current["media_info"]["duration"], current["media_info"]["codec_name"]) == (20, "hevc")
    assert result["changed_files"] == 1 and calls == [video.name]
    assert service.scan_root(root_id)["changed_files"] == 0
    assert calls == [video.name]


def test_scan_retries_metadata_when_source_changes_during_probe(tmp_path: Path) -> None:
    service, _jobs, _job_id, root_id = fixture(tmp_path)
    directory = service.capabilities.roots.host_path() / "测试作品 第二季"
    video = directory / "EP01.mp4"
    previous = video.stat()

    def probe(path):
        if path == video:
            stage = path.with_suffix(".next")
            stage.write_bytes(b"x" * previous.st_size)
            os.utime(stage, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            stage.replace(path)
        return {"duration": 10}

    service.capabilities.video_metadata = probe
    service.scan_root(root_id)
    item = service.repository.list_items()[0]
    row = service.repository.files_for_item(item["id"])[0]
    assert row["available"] and not row["media_info"]
    service.capabilities.video_metadata = lambda _path: {"duration": 20}
    service.scan_root(root_id)
    current = service.repository.files_for_item(item["id"])[0]
    assert current["id"] == row["id"] and current["media_info"] == {"duration": 20}


def test_full_scan_can_correct_metadata_for_unchanged_file(tmp_path: Path) -> None:
    service, _jobs, _job_id, root_id = fixture(tmp_path)
    service.scan_root(root_id)
    item = service.repository.list_items()[0]
    old = service.repository.files_for_item(item["id"])[0]
    service.capabilities.video_metadata = lambda _path: {"duration": 99}
    service.scan_root(root_id, full=True)
    refreshed = service.repository.files_for_item(item["id"])[0]
    assert refreshed["fingerprint"] == old["fingerprint"]
    assert refreshed["media_info"] == {"duration": 99}


def test_late_probe_cannot_overwrite_a_newer_scan_record(tmp_path: Path) -> None:
    service, _jobs, _job_id, root_id = fixture(tmp_path)

    def probe(path):
        if path.name == "EP01.mp4":
            item = service.repository.list_items()[0]
            current = service.repository.files_for_item(item["id"])[0]
            service.repository.upsert_file(item["id"], current["relative_path"], {
                **current, "fingerprint": "newer-committed-version", "media_info": {"duration": 99},
            })
        return {"duration": 10}

    service.capabilities.video_metadata = probe
    service.scan_root(root_id)
    item = service.repository.list_items()[0]
    row = service.repository.files_for_item(item["id"])[0]
    assert row["fingerprint"] == "newer-committed-version" and row["media_info"] == {"duration": 99}
