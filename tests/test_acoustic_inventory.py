"""The scanner must use the same per-file publication as playable media."""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import pytest
from ab_monitor.acoustic.service import AcousticService
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.catalog.library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
    BLOCKED_VIDEO_VERSIONS,
    QB_INDEX_EVIDENCE,
    indexed_video_key,
    library_video_key,
    qb_index_source,
)
from ab_monitor.catalog.root_scan import scan_file_fingerprint
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.media_library import MediaLibraryService


@pytest.fixture
def inventory(tmp_path):
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    media = MediaRepository(state)
    folder = tmp_path / "videos"
    folder.mkdir()
    root = media.create_root({"name": "local", "host_path": str(folder), "downloader_path": "/downloads", "enabled": True})
    item = media.upsert_item(root["id"], "Season", {"title": "Season", "available": True})
    media.update_item_manual(item["id"], {}, {"bangumi_subject_id": 41})
    (folder / "Season").mkdir()
    paths = [folder / "Season" / f"track-{i}.mp4" for i in (1, 2)]
    keys = []
    for episode, path in enumerate(paths, 1):
        with path.open("wb") as dst:
            dst.truncate(18 * 1024 * 1024)
        when = time.time() - 900
        os.utime(path, (when, when))
        stat = path.stat()
        fingerprint = scan_file_fingerprint(path.name, stat)
        media.upsert_file(item["id"], path.name, {
            "filename": path.name, "episode": episode, "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns, "fingerprint": fingerprint, "available": True,
        })
        keys.append(indexed_video_key(path, fingerprint, root["downloader_path"]))
    source = qb_index_source("http://downloader.invalid")
    library = object.__new__(MediaLibraryService)
    library.repository = media
    library.qb_index_source = lambda: source
    service = AcousticService(SimpleNamespace(repository=state, media_library=library),
                              ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
    service.store.update_settings(enabled=True, song_recognize_enabled=False)

    def publish(*, endpoint=source, versions=None, **fields):
        state.save_status({
            QB_INDEX_EVIDENCE: {"source": endpoint, "versions": keys if versions is None else versions},
            **fields,
        }, time.time())

    try:
        yield SimpleNamespace(publish=publish, service=service, library=library, paths=paths, keys=keys, state=state)
    finally:
        state.engine.dispose()


@pytest.mark.parametrize("marker", ["partial", "paused", "file", "writer", "directory"])
def test_unfinished_members_are_not_decoded_or_recorded_as_corrupt(inventory, marker, monkeypatch):
    first, second = inventory.paths
    stat = first.stat()
    version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    fields = {
        "partial": {"items": [{"local": {"path": str(first.parent), "files": [
            {"kind": "video", "relative": first.name, "qb_progress": 0.3, "completed": False},
            {"kind": "video", "relative": second.name, "qb_progress": 1, "completed": True},
        ]}}]},
        "paused": {"items": [{"local": {"paths": [str(first.parent)], "files": [
            {"kind": "video", "path_relative": first.name, "qb_progress": 0.98},
        ]}}]},
        "file": {BLOCKED_LIBRARY_VIDEO_KEYS: [library_video_key(first)]},
        # A writer may have a different path and a more recent mtime than our index.
        "writer": {BLOCKED_VIDEO_VERSIONS: [[library_video_key(first.with_suffix(".part")),
                                             [*version[:3], stat.st_mtime_ns + 1, stat.st_ctime_ns]]]},
        "directory": {BLOCKED_LIBRARY_DIRECTORY_KEYS: [library_video_key(first.parent)]},
    }
    inventory.publish(**fields[marker])
    svc = inventory.service
    expected = [] if marker == "directory" else [second]
    assert [row.path for row in svc.discover_local_episodes()] == expected
    calls = []

    def scan(**kwargs):
        calls.append(kwargs["path"])
        return {"file_key": file_fingerprint_key(kwargs["path"]), "segments": []}

    monkeypatch.setattr(svc, "scan_episode_file", scan)
    monkeypatch.setattr(svc, "yield_reason", lambda: "")
    status = svc.run_background_cycle(threading.Event())
    assert calls == expected and status["total"] == len(expected)
    assert svc.store.get_episode(file_fingerprint_key(first)) is None


def test_publication_and_endpoint_changes_wake_idle_scanner(inventory, monkeypatch):
    svc = inventory.service
    assert not svc.has_pending_episodes()  # No published index for this download root.
    inventory.publish(endpoint=qb_index_source("http://other.invalid"))
    assert not svc.has_pending_episodes()
    inventory.publish(versions=[])
    assert not svc.has_pending_episodes()
    discover = svc.discover_local_episodes
    with monkeypatch.context() as patch:
        patch.setattr(svc, "discover_local_episodes", lambda: pytest.fail("unchanged publication must stay idle"))
        inventory.publish(versions=[], unrelated="refresh timestamp alone must not wake NAS disks")
        assert not svc.has_pending_episodes()
    inventory.publish(versions=inventory.keys[:1])
    assert svc.has_pending_episodes()
    assert [c.path for c in discover()] == inventory.paths[:1]
    inventory.publish(**{BLOCKED_LIBRARY_VIDEO_KEYS: [library_video_key(p) for p in inventory.paths]})
    assert not svc.has_pending_episodes()
    inventory.publish()
    assert svc.has_pending_episodes()


def test_managed_source_requires_the_observed_version_but_offline_library_needs_no_qb(inventory):
    first, second = inventory.paths
    inventory.publish()
    original = first.stat()
    replacement = first.with_suffix(".new")
    with replacement.open("wb") as out:
        out.truncate(original.st_size)
    os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
    replacement.replace(first)
    assert [c.path for c in inventory.service.discover_local_episodes()] == [second]
    inventory.library.qb_index_source = lambda: None
    assert [c.path for c in inventory.service.discover_local_episodes()] == [first, second]


def test_changed_candidate_is_not_tombstoned_or_decoded(inventory, monkeypatch):
    svc = inventory.service
    inventory.publish(versions=inventory.keys[:1])
    first = inventory.paths[0]
    previous = file_fingerprint_key(first)

    def change_during_wait():
        with first.open("ab") as stream:
            stream.write(b"next piece")
        return ""

    monkeypatch.setattr(svc, "yield_reason", change_during_wait)
    monkeypatch.setattr(svc, "scan_episode_file", lambda **_: pytest.fail("discovered version is gone"))
    svc.run_background_cycle(threading.Event())
    assert svc.store.get_episode(previous) is None
    assert svc.store.get_episode(file_fingerprint_key(first)) is None


def test_a_changing_video_is_not_marked_corrupt_on_decode_error(inventory, monkeypatch):
    svc = inventory.service
    inventory.publish(versions=inventory.keys[:1])
    first = inventory.paths[0]
    previous = file_fingerprint_key(first)

    def partial_read(**kwargs):
        with kwargs["path"].open("ab") as stream:
            stream.write(b"new piece")
        raise ValueError("input changed")

    monkeypatch.setattr(svc, "yield_reason", lambda: "")
    monkeypatch.setattr(svc, "scan_episode_file", partial_read)
    status = svc.run_background_cycle(threading.Event())
    assert status["scanned"] == 0
    assert previous != file_fingerprint_key(first)
    assert not svc.store.all_episode_records()


def test_fresh_file_cools_down_without_another_index_write(inventory, monkeypatch):
    svc = inventory.service
    inventory.library.qb_index_source = lambda: None
    first, second = inventory.paths
    inventory.publish(**{BLOCKED_LIBRARY_VIDEO_KEYS: [library_video_key(second)]})
    now = time.time()
    os.utime(first, (now, now))
    assert not svc.has_pending_episodes()
    monkeypatch.setattr(time, "time", lambda: now + 11)
    assert svc.has_pending_episodes()


def test_disabled_roots_and_truncated_members_stay_out_of_the_queue(inventory):
    svc = inventory.service
    media = inventory.library.repository
    inventory.publish()
    root = media.list_roots()[0]
    item = media.list_items()[0]
    row = media.files_for_item(item["id"])[0]
    media.upsert_file(item["id"], row["relative_path"], {**row, "media_info": {"truncated": True}})
    assert [c.path for c in svc.discover_local_episodes()] == [p for p in inventory.paths if p.name != row["filename"]]
    media.create_root({"name": "new primary", "host_path": str(inventory.paths[0].parents[1] / "primary"),
                       "downloader_path": "/main", "is_primary": True})
    media.patch_root(root["id"], {"enabled": False})
    assert not svc.has_pending_episodes()
    media.patch_root(root["id"], {"enabled": True})
    assert svc.has_pending_episodes()


@pytest.mark.parametrize("change", ["claim", "endpoint", "withdraw"])
def test_publication_withdrawn_while_queued_prevents_decode(inventory, change, monkeypatch):
    svc = inventory.service
    inventory.publish(versions=inventory.keys[:1])
    first = inventory.paths[0]
    before = file_fingerprint_key(first)

    def withdraw():
        if change == "claim":
            inventory.publish(**{BLOCKED_LIBRARY_VIDEO_KEYS: [library_video_key(first)]})
        elif change == "endpoint":
            inventory.library.qb_index_source = lambda: qb_index_source("http://replacement.invalid")
        else:
            inventory.publish(versions=[])
        return ""

    monkeypatch.setattr(svc, "yield_reason", withdraw)
    monkeypatch.setattr(svc, "scan_episode_file", lambda **_: pytest.fail("no current publication"))
    svc.run_background_cycle(threading.Event())
    assert before == file_fingerprint_key(first)
    assert not svc.store.all_episode_records()
