"""Playback startup must not rebuild the whole catalog once per API read."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import pytest
from ab_monitor.repositories.media import MediaRepository
from ab_monitor.repositories.state import StateRepository
from capability_test_support import new_media_test_service
from sqlalchemy import event


def catalog_service(tmp_path: Path):
    state = StateRepository(tmp_path / "state.db")
    state.initialize()
    repository = MediaRepository(state)
    root = repository.migrate_legacy_root(str(tmp_path / "library"), "/downloads")
    for index in range(20):
        item = repository.upsert_item(root["id"], f"Show {index}", {"title": f"Show {index}", "season": 1})
        repository.upsert_file(item["id"], f"Show {index} E01.mkv", {
            "filename": f"Show {index} E01.mkv", "size": 10, "mtime_ns": 100, "fingerprint": str(index),
            "episode": 1, "episode_kind": "tv", "media_info": {"duration": 100, "codec_name": "h264"},
        })
    service = new_media_test_service()
    service.repository = repository
    service._series_review_synced_at = float("inf")
    return service, state


def test_parallel_startup_reads_share_one_catalog_build(tmp_path):
    service, state = catalog_service(tmp_path)
    first_select = Event()
    release_select = Event()
    second_select = Event()
    read_lock = Lock()
    reads = 0

    def observe(_connection, _cursor, statement, *_args):
        nonlocal reads
        if "FROM media_items" not in statement:
            return
        with read_lock:
            reads += 1
            count = reads
        if count == 1:
            first_select.set()
            assert release_select.wait(5)
        else:
            second_select.set()

    event.listen(state.engine, "before_cursor_execute", observe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.enrich_cached, {"items": []}, (1, 1))
        assert first_select.wait(5)
        second = pool.submit(service.enrich_cached, {"items": []}, (1, 1))
        duplicated = second_select.wait(0.2)
        release_select.set()
        left, right = first.result(5), second.result(5)
    assert not duplicated, "concurrent metadata/subtitle reads duplicated the full catalog build"
    assert left == right and len(left["items"]) == 20
    left["items"][0]["title"] = "caller mutation"
    assert right["items"][0]["title"] != "caller mutation"
    assert service.enrich_cached({"items": []}, (1, 1))["items"][0]["title"] != "caller mutation"


def test_projection_reads_media_in_batches_and_preserves_episode_payload(tmp_path):
    service, state = catalog_service(tmp_path)
    statements = []
    event.listen(state.engine, "before_cursor_execute", lambda _c, _s, statement, *_args: statements.append(statement))
    result = service.enrich_catalog({"items": []})
    assert len(result["items"]) == 20
    show = next(row for row in result["items"] if row["title"] == "Show 7")
    assert show["local"]["files"][0]["relative"] == "Show 7 E01.mkv"
    assert show["episode_statuses"][0]["status"] == "complete"
    # Per-item file/root SELECTs caused the measured production startup cost.
    assert len([sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]) <= 6


def test_failed_catalog_build_does_not_poison_cache_and_revision_changes_are_visible(tmp_path):
    service, state = catalog_service(tmp_path)
    fail = True

    def fail_once(_connection, _cursor, statement, *_args):
        nonlocal fail
        if fail and "FROM media_items" in statement:
            fail = False
            raise RuntimeError("read failed")

    event.listen(state.engine, "before_cursor_execute", fail_once)
    with pytest.raises(RuntimeError, match="read failed"):
        service.enrich_cached({"items": []}, 1)
    recovered = service.enrich_cached({"items": []}, 1)
    assert len(recovered["items"]) == 20
    row = service.repository.get_item_by_library_key("media-1")
    assert row is not None
    service.repository.update_item_manual(row["id"], {"summary": "updated description"}, {})
    refreshed = service.enrich_cached({"items": []}, 2)
    assert next(item for item in refreshed["items"] if item["media_item_id"] == row["id"])["bangumi_tv"]["subject"]["summary"] == "updated description"


def test_bulk_files_preserve_decimal_order_and_omit_missing_files_across_chunks(tmp_path):
    service, state = catalog_service(tmp_path)
    repository = service.repository
    repository.upsert_file(1, "Extra 11.5.mkv", {"filename": "Extra 11.5.mkv", "fingerprint": "extra",
                                               "episode": 11.5, "episode_kind": "tv"})
    from ab_monitor.repositories.models import MediaFile
    from sqlalchemy import update
    with state.session() as db, db.begin():
        db.execute(update(MediaFile).where(MediaFile.item_id == 2).values(available=False))
    grouped = repository.files_for_items([*range(1, 805), 1])
    assert [row["episode"] for row in grouped[1]] == [1.0, 11.5]
    assert grouped[2] == [] and grouped[804] == []
    assert grouped[1] == repository.files_for_item(1)

