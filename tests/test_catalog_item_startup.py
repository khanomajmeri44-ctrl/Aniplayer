"""Single-video reads must not copy unrelated catalog content on a cache hit."""
import copy
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from typing import ClassVar

import pytest
from ab_monitor.catalog.snapshot import CatalogSnapshotService
from catalog_snapshot_parity_scenarios import SnapshotStore
from sqlalchemy import event
from test_media_catalog_startup import catalog_service


class TrackedContent(dict):
    copies: ClassVar[list[int]] = []

    def __deepcopy__(self, memo):
        self.copies.append(self["id"])
        result = TrackedContent()
        memo[id(self)] = result
        result.update({key: copy.deepcopy(value, memo) for key, value in self.items()})
        return result


class Clock:
    def time(self): return 1000.0
    def iso(self): return "fixture-clock"


def snapshot_for(media, revision=lambda: 1):
    snapshot = CatalogSnapshotService(
        SnapshotStore(), lambda: 60, lambda: {}, lambda _force: {"items": []},
        lambda _limit: {}, lambda: [], lambda _payload: None, "test",
        media=lambda: media, media_revision=revision, clock=Clock(),
    )
    snapshot.latest_status = {"items": [{"id": 19, "title": "Neighbor", "large": TrackedContent(id=19)}]}
    snapshot.latest_status_ts = 999.0
    return snapshot


def test_warm_video_lookup_copies_only_selected_item_and_isolates_mutation(tmp_path):
    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    snapshot.status_snapshot()
    TrackedContent.copies.clear()
    result = snapshot.status_item_by_id(1_000_000_008)
    assert result["title"] == "Show 7"
    assert result["local"]["files"][0]["relative"] == "Show 7 E01.mkv"
    assert TrackedContent.copies == [], "warm video lookup copied unrelated catalog content"
    result["local"]["files"][0]["relative"] = "caller mutation"
    assert snapshot.status_item_by_id(1_000_000_008)["local"]["files"][0]["relative"] == "Show 7 E01.mkv"
    assert snapshot.status_snapshot()["items"][0]["title"] == "Neighbor"


def test_parallel_video_reads_build_once_without_recopied_neighbor(tmp_path):
    media, state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    started, release = Event(), Event()
    reads, guard = [], Lock()

    def observe(_connection, _cursor, statement, *_args):
        if "FROM media_items" in statement:
            with guard:
                reads.append(statement)
                first = len(reads) == 1
            if first:
                started.set()
                assert release.wait(5)

    event.listen(state.engine, "before_cursor_execute", observe)
    with ThreadPoolExecutor(4) as pool:
        first = pool.submit(snapshot.status_item_by_id, 1_000_000_008)
        assert started.wait(5)
        rest = [pool.submit(snapshot.status_item_by_id, 1_000_000_008) for _ in range(3)]
        release.set()
        rows = [first.result(5), *(future.result(5) for future in rest)]
    assert len(reads) == 1  # Shared enrichment; revision reads do not scan media rows.
    assert sum('WHERE media_items.available' in sql for sql in reads) == 1
    assert [row["title"] for row in rows] == ["Show 7"] * 4
    rows[0]["title"] = "changed"
    assert rows[1]["title"] == "Show 7"


def test_single_item_observes_new_snapshot_and_media_revision(tmp_path):
    media, _state = catalog_service(tmp_path)
    revision = [1]
    snapshot = snapshot_for(media, lambda: revision[0])
    assert snapshot.status_item_by_id(1_000_000_008)["title"] == "Show 7"
    media.repository.update_item_manual(8, {"summary": "changed metadata"}, {})
    revision[0] = 2
    assert snapshot.status_item_by_id(1_000_000_008)["bangumi_tv"]["subject"]["summary"] == "changed metadata"
    snapshot.latest_status, snapshot.latest_status_ts = {"items": [{"id": 19, "title": "Published"}]}, 1000.0
    assert snapshot.status_item_by_id(19)["title"] == "Published"
    assert snapshot.status_item_by_id(999_999) is None


def test_cancelled_single_item_read_does_not_return_cached_content(tmp_path):
    from ab_monitor.capabilities.external import external_execution
    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    snapshot.status_snapshot()

    cancelled = False
    def cancel():
        if cancelled:
            raise InterruptedError("cancelled item lookup")
    with external_execution(cancel):
        cancelled = True
        with pytest.raises(InterruptedError, match="cancelled item lookup"):
            snapshot.status_item_by_id(1_000_000_008)
        cancelled = False


def test_item_lookup_adopts_persisted_snapshot_and_preserves_revision_failure_fallback(tmp_path):
    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    snapshot.latest_status_ts = 800.0
    snapshot.store.payload, snapshot.store.timestamp = {"items": [{"id": 19, "title": "Persisted"}]}, 999.0
    assert snapshot.status_item_by_id(19)["title"] == "Persisted"
    assert not snapshot.refreshing

    def fail_revision(): raise OSError("revision unavailable")
    snapshot.media_revision = fail_revision
    media.repository.update_item_manual(8, {"summary": "uncached update"}, {})
    assert snapshot.status_item_by_id(1_000_000_008)["bangumi_tv"]["subject"]["summary"] == "uncached update"
    snapshot.close()
    with pytest.raises(InterruptedError, match="shutting down"):
        snapshot.status_item_by_id(19)


def test_item_lookup_retains_five_second_metadata_expiry(tmp_path, monkeypatch):
    media, _state = catalog_service(tmp_path)
    now = [10.0]
    monkeypatch.setattr("ab_monitor.catalog.media_projection.time.monotonic", lambda: now[0])
    snapshot = snapshot_for(media)
    assert snapshot.status_item_by_id(1_000_000_008)["bangumi_tv"]["subject"]["summary"] == ""
    media.repository.update_item_manual(8, {"summary": "after expiry"}, {})
    now[0] = 14.9
    assert snapshot.status_item_by_id(1_000_000_008)["bangumi_tv"]["subject"]["summary"] == ""
    now[0] = 15.0
    assert snapshot.status_item_by_id(1_000_000_008)["bangumi_tv"]["subject"]["summary"] == "after expiry"


def test_cold_item_lookup_copies_source_once_and_preserves_published_snapshot(tmp_path):
    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    original = snapshot.latest_status
    TrackedContent.copies.clear()
    item = snapshot.status_item_by_id(19)
    assert TrackedContent.copies == [19, 19], "source copied more than once before copying the selected result"
    assert 'library_key' not in original['items'][0]
    item['large']['id'] = 99
    assert original['items'][0]['large']['id'] == 19
    assert snapshot.status_item_by_id(19)['large']['id'] == 19


def test_delayed_item_input_stays_bound_to_its_original_snapshot(tmp_path):
    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    source, _timestamp = snapshot._snapshot_input(copy_source=False)
    snapshot.latest_status = {'items': [{'id': 19, 'title': 'new publication'}]}
    result = media.enrich_cached_item(source, 'old revision', 19)
    assert result['title'] == 'Neighbor'
    result['title'] = 'caller mutation'
    assert snapshot.latest_status['items'][0]['title'] == 'new publication'


def test_episode_catalog_and_playback_share_one_projection_for_same_publication(tmp_path):
    media, state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    snapshot.latest_status_ts = 999.000123
    reads = []
    event.listen(state.engine, 'before_cursor_execute',
                 lambda _c, _s, statement, *_args: reads.append(statement) if 'FROM media_items' in statement else None)
    # Episode HTTP route uses persisted generated_at; playback pins that same
    # publication. Sub-millisecond storage precision must not force two builds.
    media.enrich_cached(snapshot.latest_status, (999.000123, 1))
    item = snapshot.status_item_by_id(1_000_000_008)
    assert item['title'] == 'Show 7'
    assert len(reads) == 1, 'episode catalog and video request rebuilt the same publication'
    assert sum('WHERE media_items.available' in sql for sql in reads) == 1
