"""Scanning cannot publish observations collected before its root changed."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_media_scan_execution import fixture


@pytest.mark.parametrize("restore_original", [False, True])
def test_scan_refuses_to_create_items_after_root_configuration_changes(tmp_path, restore_original):
    service, _jobs, _job, root_id = fixture(tmp_path)
    original = service.repository.get_root(root_id)["host_path"]
    replacement = tmp_path / "new-library"
    replacement.mkdir()

    def read_hints(_directory):
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
        if restore_original:
            service.repository.patch_root(root_id, {"host_path": original})
        return {}

    service._nfo_hints = read_hints

    with pytest.raises(OSError, match="扫描期间媒体目录"):
        service.scan_root(root_id)
    assert service.repository.list_items() == []
    assert service.repository.get_root(root_id)["status"] == "pending"


def test_probe_result_cannot_write_into_a_root_reconfigured_during_probe(tmp_path):
    service, _jobs, _job, root_id = fixture(tmp_path)
    replacement = tmp_path / "new-library"
    replacement.mkdir()

    def probe(_path):
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
        return {"duration": 10}

    service.capabilities.video_metadata = probe

    with pytest.raises(OSError, match="扫描期间媒体目录"):
        service.scan_root(root_id)
    assert service.repository.list_items() == []
    [item] = service.repository.list_items(available_only=False)
    [file] = service.repository.files_for_item(item["id"], available_only=False)
    assert file["media_info"] == {}
    assert file["filename"] == "EP01.mp4"


def test_scan_refuses_to_publish_scrape_candidates_from_the_old_root(tmp_path):
    service, _jobs, _job, root_id = fixture(tmp_path)
    replacement = tmp_path / "new-library"
    replacement.mkdir()

    def bangumi_candidates(_item, _force):
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
        return [{"provider": "bangumi", "provider_id": "12", "title": "Old Show", "score": 0.70}]

    service._bangumi_candidates = bangumi_candidates

    with pytest.raises(OSError, match="扫描期间媒体目录"):
        service.scan_root(root_id)
    assert service.repository.list_items() == []
    [item] = service.repository.list_items(available_only=False)
    assert item["scrape_state"] == "pending"
    assert service.repository.list_reviews() == []


def test_root_directory_replacement_during_discovery_cannot_publish_old_items(tmp_path):
    service, _jobs, _job, root_id = fixture(tmp_path)
    root = service.capabilities.roots.host_path()

    def read_hints(_directory):
        root.rename(tmp_path / "unmounted")
        root.mkdir()
        return {}

    service._nfo_hints = read_hints

    with pytest.raises(OSError, match="扫描期间媒体挂载已变更"):
        service.scan_root(root_id)
    assert service.repository.list_items() == []


def test_newer_scan_claim_cannot_be_overwritten_by_an_older_probe(tmp_path):
    service, _jobs, _job, root_id = fixture(tmp_path)
    entered, release = threading.Event(), threading.Event()
    first_call = [True]

    def probe(_path):
        if first_call[0]:
            first_call[0] = False
            entered.set()
            assert release.wait(5)
            return {"duration": 10}
        return {"duration": 20}

    service.capabilities.video_metadata = probe
    with ThreadPoolExecutor(max_workers=1) as pool:
        old = pool.submit(service.scan_root, root_id)
        try:
            assert entered.wait(5)
            assert service.scan_root(root_id)["files"] == 2
        finally:
            release.set()
        with pytest.raises(OSError, match="扫描已被替换"):
            old.result(timeout=5)
    [item] = service.repository.list_items()
    assert [file["media_info"]["duration"] for file in service.repository.files_for_item(item["id"])] == [20, 20]


def test_scan_sidecar_guard_is_checked_again_after_poster_download(tmp_path):
    from ab_monitor.repositories.media import SCAN_WRITER, MediaScanWriter
    from ab_monitor.services.media_manual_metadata import sync_scrape_sidecar

    service, _jobs, _job, root_id = fixture(tmp_path)
    root = service.repository.patch_root(root_id, {"scrape_sidecar": True})
    original = service.capabilities.roots.host_path()
    replacement = tmp_path / "new-library"
    replacement.mkdir()
    relative = "测试作品 第二季"
    item = service.repository.upsert_item(root_id, relative, {
        "folder_name": relative, "scrape_state": "matched",
        "metadata": {"images": {"large": "https://example.invalid/poster.jpg"}},
    })

    def poster(*_args):
        service.repository.patch_root(root_id, {"host_path": str(replacement)})
        return SimpleNamespace(content=b"\xff\xd8\xffsynthetic", content_type="image/jpeg")

    token = service.repository.begin_root_scan(root_id, root)
    binding = SCAN_WRITER.set(MediaScanWriter(root_id, token, lambda: None))
    try:
        sync_scrape_sidecar(
            item["id"], repository=service.repository, static_dir=tmp_path,
            images_provider=SimpleNamespace(feature_image=poster),
        )
    finally:
        SCAN_WRITER.reset(binding)
    assert (original / relative / "tvshow.nfo").is_file()
    assert not list((original / relative).glob("poster.*"))
    assert not list(replacement.iterdir())


def test_old_database_can_scan_after_write_token_column_is_added(tmp_path):
    service, _jobs, _job, root_id = fixture(tmp_path)
    state = service.repository.state
    with state.engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE media_roots DROP COLUMN scan_write_token")
    state.initialize()
    state.initialize()

    assert service.scan_root(root_id)["files"] == 2
    assert "scan_write_token" not in service.repository.get_root(root_id)
