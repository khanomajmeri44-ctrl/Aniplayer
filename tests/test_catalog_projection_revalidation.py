"""Expired playback catalog reads check dependencies without rebuilding unchanged items."""
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Lock

import pytest
from ab_monitor.repositories.models import MediaFile, MediaItem, MediaRoot
from sqlalchemy import delete, update
from test_catalog_item_startup import TrackedContent, snapshot_for
from test_media_catalog_startup import catalog_service


def prepared(tmp_path, monkeypatch, *, json_source=False):
    media, state = catalog_service(tmp_path)
    now = [10.0]
    monkeypatch.setattr('ab_monitor.catalog.media_projection.time.monotonic', lambda: now[0])
    snapshot = snapshot_for(media)
    if json_source:
        snapshot.latest_status['items'][0]['large'] = dict(snapshot.latest_status['items'][0]['large'])
    first = snapshot.status_item_by_id(1_000_000_008)
    calls = []
    build = media.repository.list_items
    def observed(*args, **kwargs):
        calls.append(True)
        return build(*args, **kwargs)
    monkeypatch.setattr(media.repository, 'list_items', observed)
    now[0] = 15.0
    return media, state, now, snapshot, first, calls


def test_expired_unchanged_playback_does_not_copy_or_rebuild_neighbors(tmp_path, monkeypatch):
    _media, _state, _now, snapshot, first, calls = prepared(tmp_path, monkeypatch)
    TrackedContent.copies.clear()
    result = snapshot.status_item_by_id(1_000_000_008)
    assert result == first
    assert calls == [], 'five-second expiry rebuilt the entire unchanged media library'
    assert TrackedContent.copies == [], 'expired single-video lookup copied unrelated content'
    result['local']['files'][0]['relative'] = 'mutated'
    assert snapshot.status_item_by_id(1_000_000_008)['local']['files'][0]['relative'] != 'mutated'


def test_disabled_nested_root_is_hidden_from_warm_catalog_and_direct_lookup(tmp_path, monkeypatch):
    import sqlite3

    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for
    from test_metadata_callers import config_for

    media, state = catalog_service(tmp_path)
    repository = media.repository
    nested = tmp_path / 'library' / 'archive'
    nested.mkdir(parents=True)
    path = nested / 'Archive E01.mkv'
    path.write_bytes(b'archive bytes')
    root = repository.create_root({'name': 'Archive', 'host_path': str(nested)})
    item = repository.upsert_item(root['id'], '.', {'title': 'Archive'})
    repository.upsert_file(item['id'], path.name, {
        'episode': 1, 'fingerprint': 'archive-file', 'size': path.stat().st_size,
        'media_info': {'duration': 30},
    })
    virtual_id = 1_000_000_000 + item['id']
    monkeypatch.setattr('ab_monitor.catalog.media_projection.time.monotonic', lambda: 10.0)
    snapshot = snapshot_for(media)

    with TestClient(create_app(config_for(tmp_path / 'web')), base_url='http://testserver') as client:
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'controlled-password'}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / 'library'
        graph.playback_sources._status = snapshot.status_item_by_id
        graph.playback_sources._refresh = lambda **_: None
        route = f'/api/video?bangumi_id={virtual_id}&episode=1&file=0'
        headers = {'Range': 'bytes=0-6'}
        before = client.get(route, headers=headers)
        assert (before.status_code, before.content) == (206, b'archive')

        revision = repository.root_visibility_revision()
        with sqlite3.connect(state.path) as writer:
            writer.execute('UPDATE media_roots SET enabled=0 WHERE id=?', (root['id'],))

        assert repository.get_root(root['id'])['enabled'] is False
        assert repository.root_visibility_revision() != revision
        assert media.lookup_virtual_item(virtual_id) is None
        assert snapshot.status_item_by_id(virtual_id) is None
        assert virtual_id not in {row['id'] for row in snapshot.status_snapshot()['items']}
        assert client.get(route, headers=headers).status_code == 400
        assert snapshot.status_item_by_id(1_000_000_008)['title'] == 'Show 7'
        assert repository.files_for_item(item['id'])
        repository.patch_root(root['id'], {'enabled': True})
        restored = client.get(route, headers=headers)
        assert (restored.status_code, restored.content) == (206, b'archive')


def test_new_publication_reuses_identical_source_items_and_database_but_refreshes_envelope(tmp_path, monkeypatch):
    media, _state, now, snapshot, first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    now[0] = 11.0  # A new publication, rather than ordinary five-second expiry.
    payload = dict(snapshot.latest_status, refreshing=True, cache_age_seconds=3)
    snapshot.latest_status_ts += 1
    TrackedContent.copies.clear()
    projection = media._catalog_projection()
    assert projection.cached_item(lambda: payload, (snapshot.latest_status_ts, 1), 1_000_000_008) == first
    assert calls == [], 'unchanged published items forced an entire projection rebuild'
    assert TrackedContent.copies == []
    result = projection.cached(payload, (snapshot.latest_status_ts, 1))
    assert result['refreshing'] is True and result['cache_age_seconds'] == 3
    result['items'][0]['title'] = 'caller mutation'
    assert snapshot.status_item_by_id(19)['title'] == 'Neighbor'


def test_new_publication_still_observes_changed_nested_source_items(tmp_path, monkeypatch):
    _media, _state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    payload = copy.deepcopy(snapshot.latest_status)
    payload['items'][0]['title'] = 'New publication title'
    payload['items'][0]['nested'] = {'download': {'completed': True}}
    snapshot.latest_status, snapshot.latest_status_ts = payload, snapshot.latest_status_ts + 1
    result = snapshot.status_item_by_id(19)
    assert result['title'] == 'New publication title'
    assert result['nested'] == {'download': {'completed': True}}
    assert calls == []
    assert 'latest_episode_at' not in payload['items'][0]


def test_new_publication_checks_database_even_before_old_expiry(tmp_path, monkeypatch):
    _media, state, now, snapshot, _first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    now[0] = 11.0
    with state.session() as db, db.begin():
        db.execute(update(MediaFile).where(MediaFile.item_id == 8).values(available=False))
    snapshot.latest_status_ts += 1
    assert snapshot.status_item_by_id(1_000_000_008)['local']['files'] == []
    assert len(calls) == 1


def test_new_publication_retries_pending_series_discovery_without_rebuilding(tmp_path, monkeypatch):
    media, _state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    projection = media._catalog_projection()
    pairs = [{'left': 'fixture-alpha', 'right': 'fixture-beta'}]
    projection._pending_review_pairs = pairs
    observed = []
    projection.review_unknown_pairs = lambda value: observed.append(copy.deepcopy(value))
    snapshot.latest_status_ts += 1
    snapshot.status_item_by_id(1_000_000_008)
    assert calls == [] and observed == [pairs]


def test_non_json_source_falls_back_to_full_build_without_changing_payload_contract(tmp_path, monkeypatch):
    media, _state, _now, _snapshot, _first, calls = prepared(tmp_path, monkeypatch)
    projection = media._catalog_projection()
    payload = {'items': [{'id': 19, 'title': 'Legacy object', 'opaque': object()}]}
    first = projection.cached(payload, (1001.0, 1))
    assert first['items'][0]['title'] == 'Legacy object'
    calls.clear()
    second = projection.cached(payload, (1002.0, 1))
    assert second['items'][0]['title'] == 'Legacy object' and calls == []


@pytest.mark.parametrize('before,after', [((1, 2), [1, 2]), ({1: 'v'}, {'1': 'v'})])
def test_new_publication_never_reuses_implicitly_json_coerced_python_types(tmp_path, monkeypatch, before, after):
    media, _state, _now, _snapshot, _first, calls = prepared(tmp_path, monkeypatch)
    projection = media._catalog_projection()
    projection.cached({'items': [{'id': 19, 'title': 'Legacy source', 'opaque': before}]}, (1001.0, 1))
    calls.clear()
    result = projection.cached({'items': [{'id': 19, 'title': 'Legacy source', 'opaque': after}]}, (1002.0, 1))
    assert type(result['items'][0]['opaque']) is type(after)
    assert list(result['items'][0]['opaque']) == list(after)
    assert calls == []


@pytest.mark.parametrize('change', ['metadata', 'file', 'root', 'file-delete', 'item-delete', 'franchise'])
def test_expiry_observes_dependencies_even_when_timestamps_are_unchanged(tmp_path, monkeypatch, change):
    _media, state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch)
    with state.session() as db, db.begin():
        if change == 'metadata':
            db.execute(update(MediaItem).where(MediaItem.id == 8).values(title='Revised title'))
        elif change == 'file':
            db.execute(update(MediaFile).where(MediaFile.item_id == 8).values(available=False))
        elif change == 'root':
            db.execute(update(MediaRoot).values(host_path=str(tmp_path / 'new-root')))
        elif change == 'file-delete':
            db.execute(delete(MediaFile).where(MediaFile.item_id == 8))
        elif change == 'item-delete':
            db.execute(delete(MediaItem).where(MediaItem.id == 8))
    if change == 'franchise':
        state.set_cache('series_franchise', 'new-decision', {'same_series': True})
    result = snapshot.status_item_by_id(1_000_000_008)
    assert len(calls) == 1, 'changed projection dependency was reused past its old expiry'
    if change == 'metadata':
        assert result['title'] == 'Revised title'
    elif change in {'file', 'file-delete'}:
        assert result['local']['files'] == []
    elif change == 'root':
        assert result['local']['path'].startswith(str(tmp_path / 'new-root'))
    elif change == 'item-delete':
        assert result is None


def test_unrelated_cache_writes_do_not_rebuild_catalog(tmp_path, monkeypatch):
    _media, state, _now, snapshot, first, calls = prepared(tmp_path, monkeypatch)
    state.set_cache('dandan_comments', 'fixture', {'comments': []})
    assert snapshot.status_item_by_id(1_000_000_008) == first
    assert calls == []


def test_revalidation_updates_envelope_and_preserves_source_and_result_isolation(tmp_path, monkeypatch):
    media, _state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch)
    projection = media._catalog_projection()
    payload = copy.deepcopy(snapshot.latest_status)
    payload['refreshing'] = True
    payload['cache_age_seconds'] = 42
    result = projection.cached(payload, (snapshot.latest_status_ts, 1))
    assert result['refreshing'] is True and result['cache_age_seconds'] == 42
    assert calls == []
    result['items'][0]['title'] = 'mutated'
    assert payload['items'][0]['title'] == 'Neighbor'
    assert snapshot.status_item_by_id(19)['title'] == 'Neighbor'


def test_date_boundary_invalidates_placeholder_rules(tmp_path, monkeypatch):
    _media, _state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch)
    class Tomorrow:
        @staticmethod
        def today(): return date(2099, 1, 1)
    monkeypatch.setattr('ab_monitor.catalog.media_projection.calendar_date', Tomorrow)
    snapshot.status_item_by_id(1_000_000_008)
    assert len(calls) == 1


def test_failed_dependency_read_never_returns_stale_result_or_poison_next_lookup(tmp_path, monkeypatch):
    media, _state, _now, snapshot, first, calls = prepared(tmp_path, monkeypatch)
    revision = media.repository.projection_content_revision
    def fail(): raise OSError('dependency query failed')
    monkeypatch.setattr(media.repository, 'projection_content_revision', fail)
    with pytest.raises(OSError, match='dependency query failed'):
        snapshot.status_item_by_id(1_000_000_008)
    monkeypatch.setattr(media.repository, 'projection_content_revision', revision)
    assert snapshot.status_item_by_id(1_000_000_008) == first
    assert calls == []


def test_parallel_expiry_checks_content_once_and_preserves_independent_results(tmp_path, monkeypatch):
    media, _state, _now, snapshot, first, calls = prepared(tmp_path, monkeypatch)
    revision = media.repository.projection_content_revision
    guard, revisions = Lock(), []
    def observed():
        with guard:
            revisions.append(True)
        return revision()
    monkeypatch.setattr(media.repository, 'projection_content_revision', observed)
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(lambda _: snapshot.status_item_by_id(1_000_000_008), range(4)))
    assert len(revisions) == 1 and calls == []
    rows[0]['title'] = 'mutated'
    assert rows[1] == first


def test_unchanged_expiry_retries_discovery_of_unknown_series_pairs(tmp_path, monkeypatch):
    media, _state = catalog_service(tmp_path)
    media.repository.update_item_manual(1, {}, {'title': 'Unresolved Series Alpha'})
    media.repository.update_item_manual(2, {}, {'title': 'Unresolved Series Beta'})
    now = [10.0]
    monkeypatch.setattr('ab_monitor.catalog.media_projection.time.monotonic', lambda: now[0])
    projection = media._catalog_projection()
    observed = []
    projection.review_unknown_pairs = lambda pairs: observed.append(copy.deepcopy(pairs))
    snapshot = snapshot_for(media)
    snapshot.status_item_by_id(1_000_000_008)
    assert len(observed) == 1 and observed[0]
    now[0] = 15.0
    snapshot.status_item_by_id(1_000_000_008)
    assert len(observed) == 2, 'expiry lost series jobs skipped by throttle or temporary failure'
    assert observed[1] == observed[0]


def test_authenticated_range_after_expiry_reuses_projection_but_restats_replaced_media(tmp_path, monkeypatch, caplog):
    import hashlib
    import json
    import logging

    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for
    from test_metadata_callers import config_for

    media, _state = catalog_service(tmp_path)
    snapshot = snapshot_for(media)
    snapshot.latest_status['items'][0]['large'] = dict(snapshot.latest_status['items'][0]['large'])
    path = tmp_path / 'library' / 'Show 7' / 'Show 7 E01.mkv'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'0123456789')
    caplog.set_level(logging.INFO, logger='uvicorn.error.playback_timing')
    with TestClient(create_app(config_for(tmp_path)), base_url='http://testserver') as client:
        route = '/api/video?bangumi_id=1000000008&episode=1&file=0'
        assert client.get(route, headers={'Range': 'bytes=2-5'}).status_code == 401
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'controlled-password'}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / 'library'
        graph.playback_sources._status = snapshot.status_item_by_id
        graph.playback_sources._refresh = lambda **_: None
        first = client.get(route, headers={'Range': 'bytes=2-5'})
        assert first.status_code == 206 and first.content == b'2345'
        assert first.headers['content-range'] == 'bytes 2-5/10'
        old_etag = first.headers.get('etag', '"previous-source"')
        same = client.get(route, headers={'Range': 'bytes=2-5', 'If-Range': old_etag})
        assert same.status_code == 206 and same.content == b'2345'
        timings = [json.loads(record.message) for record in caplog.records if record.name == 'uvicorn.error.playback_timing']
        first_timing = next(t for t in timings if t['request_id_hash'] == hashlib.sha256(first.headers['x-request-id'].encode()).hexdigest())
        assert first_timing['outcome'] == 'headers-ready'
        assert first_timing['status_code'] == 206
        assert {'auth', 'selection', 'catalog_item', 'projection_build', 'series_review', 'file_candidates', 'quota'} <= {s['stage'] for s in first_timing['stages']}
        projection = media._catalog_projection()
        projection._expires = 0
        def no_rebuild(*_args, **_kwargs):
            raise AssertionError('Range expiry rebuilt unchanged catalog')
        monkeypatch.setattr(media.repository, 'list_items', no_rebuild)
        snapshot.latest_status = copy.deepcopy(snapshot.latest_status)
        snapshot.latest_status['items'][0]['qb'] = {'download_speed': 4321}
        snapshot.latest_status_ts += 1  # Changed provider publication must not reread unchanged local DB rows.
        initial_stat = path.stat()
        staged = path.with_suffix(".new")
        staged.write_bytes(b'abcdefghij')
        import os

        os.utime(staged, ns=(initial_stat.st_atime_ns, initial_stat.st_mtime_ns))
        staged.replace(path)
        restarted = client.get(route, headers={'Range': 'bytes=2-5', 'If-Range': old_etag})
        assert restarted.status_code == 200 and restarted.content == b'abcdefghij'
        assert restarted.headers['etag'] != old_etag and 'content-range' not in restarted.headers
        path.write_bytes(b'abcdefghijk')  # Native stat must see a changed file, independently of DB projection.
        second = client.get(route, headers={'Range': 'bytes=2-5'})
        assert second.status_code == 206 and second.content == b'cdef'
        assert second.headers['content-range'] == 'bytes 2-5/11'
        assert second.headers['etag'] != old_etag
        restarted = client.get(route, headers={'Range': 'bytes=2-5', 'If-Range': old_etag})
        assert restarted.status_code == 200 and restarted.content == b'abcdefghijk'
        assert 'content-range' not in restarted.headers
        head = client.head(route, headers={'Range': 'bytes=2-5', 'If-Range': second.headers['etag']})
        assert head.status_code == 206 and head.headers['content-length'] == '4' and head.content == b''
        assert head.headers['etag'] == second.headers['etag']
        invalid = client.get(route, headers={'Range': 'bytes=100-150'})
        assert invalid.status_code == 416 and invalid.headers['content-range'] == 'bytes */11'
        path.unlink()  # This fixture owns the temporary media; exercise missing-file HTTP response.
        missing = client.get(route, headers={'Range': 'bytes=2-5'})
        assert missing.status_code == 404
        timings = [json.loads(record.message) for record in caplog.records if record.name == 'uvicorn.error.playback_timing']
        missing_timing = next(t for t in timings if t['request_id_hash'] == hashlib.sha256(missing.headers['x-request-id'].encode()).hexdigest())
        assert missing_timing['outcome'] == 'headers-ready' and missing_timing['status_code'] == 404
        path.write_bytes(b'abcdefghijk')
        from ab_monitor.identity.sqlite import SqliteAuthStore
        monkeypatch.setattr(SqliteAuthStore, 'traffic_remaining_bytes', lambda _self, _user: 2)
        clamped = client.get(route, headers={'Range': 'bytes=2-5'})
        assert clamped.status_code == 206 and clamped.content == b'cd'
        assert clamped.headers['content-range'] == 'bytes 2-3/11'
        assert client.get(route, headers={'Range': 'bytes=2-5', 'If-Range': old_etag}).status_code == 429
        monkeypatch.setattr(SqliteAuthStore, 'traffic_remaining_bytes', lambda _self, _user: 0)
        denied = client.get(route, headers={'Range': 'bytes=2-5'})
        assert denied.status_code == 429
        timings = [json.loads(record.message) for record in caplog.records if record.name == 'uvicorn.error.playback_timing']
        denied_timing = next(t for t in timings if t['request_id_hash'] == hashlib.sha256(denied.headers['x-request-id'].encode()).hexdigest())
        assert denied_timing['outcome'] == 'headers-ready' and denied_timing['status_code'] == 429


def test_new_provider_content_reuses_local_materialization_but_matches_fresh_catalog(tmp_path, monkeypatch):
    media, _state, _now, snapshot, _first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    owner = media._catalog_projection()
    payload = copy.deepcopy(snapshot.latest_status)
    payload['items'][0]['title'] = 'Changed provider publication'
    payload['items'][0]['qb'] = {'download_speed': 1234}
    expected = owner.enrich_catalog(payload)
    calls.clear()
    snapshot.latest_status_ts += 1
    result = owner.cached(payload, (snapshot.latest_status_ts, 1))
    assert result == expected
    assert calls == [], 'provider-only update reread/materialized the whole unchanged local library'
    result['items'][-1]['local']['files'][0]['media_info']['duration'] = -1
    assert owner.cached(payload, (snapshot.latest_status_ts, 1)) == expected


def test_repointed_media_root_requires_rescan_before_serving_same_relative_path(tmp_path):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for
    from test_metadata_callers import config_for

    media, _state = catalog_service(tmp_path)
    repository = media.repository
    snapshot = snapshot_for(media)
    root = repository.list_roots()[0]
    item_id = 8
    original = tmp_path / 'library' / 'Show 7' / 'Show 7 E01.mkv'
    replacement_root = tmp_path / 'replacement'
    replacement = replacement_root / 'Show 7' / original.name
    for path, content in [(original, b'original-media'), (replacement, b'different-media')]:
        path.parent.mkdir(parents=True)
        path.write_bytes(content)

    with TestClient(create_app(config_for(tmp_path)), base_url='http://testserver') as client:
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'controlled-password'}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / 'library'
        graph.playback_sources._status = snapshot.status_item_by_id
        graph.playback_sources._refresh = lambda **_: None
        route = '/api/video?bangumi_id=1000000008&episode=1&file=0'
        headers = {'Range': 'bytes=0-3'}
        first = client.get(route, headers=headers)
        assert (first.status_code, first.content) == (206, b'orig')

        file = repository.files_for_item(item_id)[0]
        repository.patch_root(root['id'], {'host_path': str(replacement_root)})
        graph.settings.downloads_host = replacement_root
        media._catalog_projection()._expires = 0
        assert client.get(route, headers=headers).status_code == 400
        stored = repository.files_for_item(item_id, available_only=False)
        assert [(row['id'], row['available'], row['media_info']) for row in stored] == [(file['id'], False, {})]

        repository.mark_missing_after_scan(root['id'], [], [])
        assert repository.get_item(item_id)['available'] is False
        assert repository.files_for_item(item_id) == []

        assert repository.upsert_item(root['id'], 'Show 7', {'title': 'Show 7'})['id'] == item_id
        observed, _ = repository.upsert_file(item_id, file['relative_path'], {**file, 'media_info': {'duration': 32}})
        assert observed['id'] == file['id']
        assert observed['media_info'] == {'duration': 32}
        media._catalog_projection()._expires = 0
        scanned = client.get(route, headers=headers)
        assert (scanned.status_code, scanned.content) == (206, b'diff')


def test_materialized_rows_remain_isolated_across_duplicate_provider_merges(tmp_path, monkeypatch):
    media, state, _now, _snapshot, _first, calls = prepared(tmp_path, monkeypatch, json_source=True)
    with state.session() as db, db.begin():
        db.execute(update(MediaItem).where(MediaItem.id.in_([8, 9])).values(bangumi_subject_id=900))
    owner = media._catalog_projection()
    source = {'items': [{'id': 19, 'title': 'Provider', 'season': 1, 'bangumi_tv': {'subject_id': 900},
                         'episode_statuses': [{'episode': 1, 'status': 'missing'}]}]}
    first = owner.cached(source, (1001.0, 1))
    changed = copy.deepcopy(source)
    changed['items'][0]['episode_statuses'][0]['name'] = 'fresh provider title'
    expected = owner.enrich_catalog(changed)
    calls.clear()
    second = owner.cached(changed, (1002.0, 1))
    assert second == expected and first != second
    assert calls == []
    assert owner.cached(source, (1003.0, 1)) == first, 'merge mutated cached local statuses'


def test_provider_only_update_reuses_unchanged_neighbor_merge_and_keeps_full_contract(tmp_path, monkeypatch):
    media, _state, _now, _snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    owner = media._catalog_projection()
    seen = []
    identity = owner.provider_identity
    def observed(row):
        seen.append(row.get('id'))
        return identity(row)
    owner.provider_identity = observed
    source = {'items': [{'id': 19, 'title': 'Provider Alpha', 'qb': {'download_speed': 1}},
                        {'id': 21, 'title': 'Provider Beta', 'nested': {'large': [1, 2, 3]}}]}
    owner.cached(source, (1001.0, 1))
    changed = copy.deepcopy(source)
    changed['items'][0]['qb']['download_speed'] = 2
    expected = owner.enrich_catalog(changed)
    seen.clear()
    actual = owner.cached(changed, (1002.0, 1))
    assert actual == expected
    assert seen == [19], 'unchanged provider neighbor was corrected and merged again'
    actual['items'][1]['nested']['large'].append(99)
    assert owner.cached(changed, (1002.0, 1)) == expected
    assert source['items'][1]['nested']['large'] == [1, 2, 3]


def test_changed_provider_matching_identity_invalidates_reuse_of_unchanged_recipient(tmp_path, monkeypatch):
    media, state, _now, _snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    with state.session() as db, db.begin():
        db.execute(update(MediaItem).where(MediaItem.id.in_([8, 9])).values(bangumi_subject_id=900))
    owner = media._catalog_projection()
    source = {'items': [{'id': 19, 'title': 'First', 'bangumi_tv': {'subject_id': 900}},
                        {'id': 21, 'title': 'Second', 'bangumi_tv': {'subject_id': 900}}]}
    owner.cached(source, (1001.0, 1))
    changed = copy.deepcopy(source)
    changed['items'][0]['bangumi_tv']['subject_id'] = 901
    expected = owner.enrich_catalog(changed)
    result = owner.cached(changed, (1002.0, 1))
    assert result == expected
    assert len(next(row for row in result['items'] if row['id'] == 21)['local']['files']) == 2
    assert owner.cached(source, (1003.0, 1)) == owner.enrich_catalog(source)


def test_legacy_aliased_provider_status_keeps_full_copy_contract(tmp_path, monkeypatch):
    media, state, _now, _snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    with state.session() as db, db.begin():
        db.execute(update(MediaItem).where(MediaItem.id == 8).values(bangumi_subject_id=900))
    status = [{'episode': 1, 'status': 'missing'}]
    source = {'items': [{'id': 19, 'title': 'Provider', 'bangumi_tv': {'subject_id': 900},
                         'episode_statuses': status}], 'extra': status}
    owner = media._catalog_projection()
    result = owner.cached(source, (1001.0, 1))
    provider = next(row for row in result['items'] if row['id'] == 19)
    assert result['extra'][0] is provider['episode_statuses'][0]
    assert result['extra'][0]['status'] == 'complete'
    assert source['extra'][0]['status'] == 'missing'
    assert owner._provider_merge is None, 'aliased legacy inputs entered provider reuse'


def test_failed_series_assembly_does_not_publish_partial_provider_or_local_inputs(tmp_path, monkeypatch):
    media, _state, _now, snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    owner = media._catalog_projection()
    local, providers = owner._local_materialization, owner._provider_merge
    original = owner._merge_series_groups
    def fail(*_args, **_kwargs):
        raise RuntimeError('series assembly failed')
    source = copy.deepcopy(snapshot.latest_status)
    source['items'][0]['qb'] = {'download_speed': 9}
    monkeypatch.setattr(owner, '_merge_series_groups', fail)
    with pytest.raises(RuntimeError, match='series assembly failed'):
        owner.cached(source, (1002.0, 1))
    assert owner._local_materialization is local and owner._provider_merge is providers
    monkeypatch.setattr(owner, '_merge_series_groups', original)
    assert owner.cached(source, (1002.0, 1)) == owner.enrich_catalog(source)


def test_parallel_changed_provider_publication_corrects_once_and_returns_isolated_results(tmp_path, monkeypatch):
    media, _state, _now, snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    owner = media._catalog_projection()
    identity = owner.provider_identity
    guard, seen = Lock(), []
    def observed(row):
        with guard:
            seen.append(row.get('id'))
        return identity(row)
    owner.provider_identity = observed
    source = copy.deepcopy(snapshot.latest_status)
    source['items'][0]['qb'] = {'download_speed': 8}
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(lambda _: owner.cached(source, (1002.0, 1)), range(4)))
    assert seen == [19]
    rows[0]['items'][0]['qb']['download_speed'] = -1
    assert rows[1]['items'][0]['qb']['download_speed'] == 8


def test_noncanonical_json_identity_keeps_direct_catalog_compatibility(tmp_path, monkeypatch):
    media, _state, _now, _snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    owner = media._catalog_projection()
    source = {'items': [{'id': 19, 'title': 'Unknown identity', 'bangumi_tv': {'subject_id': 'unknown'}}]}
    assert owner.cached(source, (1001.0, 1)) == owner.enrich_catalog(source)
    assert owner._provider_merge is None


def test_changed_provider_keeps_unmatched_local_duplicate_merge_without_copying_it_again(tmp_path, monkeypatch):
    media, state, _now, _snapshot, _first, _calls = prepared(tmp_path, monkeypatch, json_source=True)
    with state.session() as db, db.begin():
        db.execute(update(MediaItem).where(MediaItem.id.in_([8, 9])).values(bangumi_subject_id=900))
    owner = media._catalog_projection()
    source = {'items': [{'id': 19, 'title': 'Independent provider', 'qb': {'download_speed': 1}}]}
    owner.cached(source, (1001.0, 1))
    changed = copy.deepcopy(source)
    changed['items'][0]['qb']['download_speed'] = 2
    expected = owner.enrich_catalog(changed)
    local_files = {id(row['local']['files']) for _, row in owner._local_materialization.rows}
    original_copy = copy.deepcopy
    copied = []
    def observed(value, *args, **kwargs):
        if id(value) in local_files:
            copied.append(True)
        return original_copy(value, *args, **kwargs)
    monkeypatch.setattr(copy, 'deepcopy', observed)
    result = owner.cached(changed, (1002.0, 1))
    assert result == expected
    assert copied == [], 'unmatched duplicate local group was merged and copied again'
    local = next(row for row in result['items'] if row['id'] == 1_000_000_008)
    assert len(local['local']['files']) == 2
