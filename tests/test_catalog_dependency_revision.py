"""Catalog invalidation is transactional and must not serialize every media row."""
import sqlite3

import pytest
from ab_monitor.repositories.models import MediaFile, MediaItem, MediaRoot
from sqlalchemy import delete, event, text, update
from test_media_catalog_startup import catalog_service


def test_content_revision_reads_change_signal_without_serializing_library(tmp_path):
    media, state = catalog_service(tmp_path)
    statements = []
    def observed(_connection, _cursor, statement, *_args):
        statements.append(statement)
    event.listen(state.engine, 'before_cursor_execute', observed)
    before = media.repository.projection_content_revision()
    assert media.repository.projection_content_revision() == before
    assert not any('json_group_array' in sql.lower() for sql in statements), 'each playback revalidation serialized the entire media library'


def test_root_visibility_revision_tracks_binding_changes_without_scan_churn(tmp_path):
    media, state = catalog_service(tmp_path)
    root = media.repository.list_roots()[0]
    before = media.repository.root_visibility_revision()
    with state.session() as db, db.begin():
        db.execute(update(MediaFile).values(available=False))
        db.execute(update(MediaRoot).values(name='Reference', status='scanning'))
    assert media.repository.root_visibility_revision() == before

    with sqlite3.connect(state.path) as writer:
        writer.execute('UPDATE media_roots SET host_path=? WHERE id=?', (str(tmp_path / 'new'), root['id']))
        writer.execute('UPDATE media_roots SET host_path=? WHERE id=?', (root['host_path'], root['id']))
    restored = media.repository.root_visibility_revision()
    assert restored != before

    with state.engine.begin() as connection:
        connection.execute(text('DROP TRIGGER aniplayer_root_visibility_revision_v1_update'))
        connection.execute(update(MediaRoot).values(host_path=str(tmp_path / 'other')))
    assert media.repository.root_visibility_revision().startswith('catalog-v1:')
    state.initialize()
    repaired = media.repository.root_visibility_revision()
    assert repaired.startswith('root-visibility-v1:') and repaired != restored


@pytest.mark.parametrize('change', ['root', 'item', 'file', 'old-file-delete', 'item-delete', 'franchise'])
def test_every_projection_dependency_invalidates_even_without_timestamp_changes(tmp_path, change):
    media, state = catalog_service(tmp_path)
    before = media.repository.projection_content_revision()
    with state.session() as db, db.begin():
        if change == 'root':
            db.execute(update(MediaRoot).values(name='Different label'))
        elif change == 'item':
            db.execute(update(MediaItem).where(MediaItem.id == 1).values(title='Different title'))
        elif change == 'file':
            db.execute(update(MediaFile).where(MediaFile.item_id == 1).values(available=False))
        elif change == 'old-file-delete':
            db.execute(delete(MediaFile).where(MediaFile.item_id == 1))
        elif change == 'item-delete':
            db.execute(delete(MediaFile).where(MediaFile.item_id == 1))
            db.execute(delete(MediaItem).where(MediaItem.id == 1))
    if change == 'franchise':
        state.set_cache('series_franchise', 'fixture-pair', {'same_series': True})
    assert media.repository.projection_content_revision() != before


def test_ignored_franchise_insert_may_invalidate_conservatively_without_changing_rows(tmp_path):
    media, state = catalog_service(tmp_path)
    state.set_cache('series_franchise', 'ignored', {'same_series': True})
    with sqlite3.connect(state.path) as legacy:
        original = legacy.execute("SELECT * FROM cache_entries WHERE namespace='series_franchise' AND cache_key='ignored'").fetchone()
        legacy.execute("INSERT OR IGNORE INTO cache_entries (namespace,cache_key,value_json,created_at,updated_at) VALUES ('series_franchise','ignored','{}',1,1)")
        assert legacy.execute("SELECT * FROM cache_entries WHERE namespace='series_franchise' AND cache_key='ignored'").fetchone() == original
    assert media.repository.projection_content_revision().startswith('catalog-v1:')


@pytest.mark.parametrize('operation', ['insert', 'update'])
def test_rolled_back_replace_does_not_publish_invalidation(tmp_path, operation):
    media, state = catalog_service(tmp_path)
    state.set_cache('series_franchise', 'replaced', {'same_series': True})
    state.set_cache('video_meta', 'replacement', {'duration': 123})
    before = media.repository.projection_content_revision()
    with sqlite3.connect(state.path) as legacy:
        franchise_id = legacy.execute("SELECT id FROM cache_entries WHERE namespace='series_franchise' AND cache_key='replaced'").fetchone()[0]
        if operation == 'insert':
            legacy.execute("INSERT OR REPLACE INTO cache_entries (id,namespace,cache_key,value_json,created_at,updated_at) VALUES (?,'video_meta','new-replacement','{}',1,1)", (franchise_id,))
        else:
            legacy.execute("UPDATE OR REPLACE cache_entries SET id=? WHERE namespace='video_meta' AND cache_key='replacement'", (franchise_id,))
        legacy.rollback()
    assert media.repository.projection_content_revision() == before


def test_separate_legacy_sqlite_writer_is_observed_and_rollback_is_not_published(tmp_path):
    media, state = catalog_service(tmp_path)
    before = media.repository.projection_content_revision()
    with sqlite3.connect(state.path) as legacy:
        legacy.execute('UPDATE media_items SET title=? WHERE id=1', ('Legacy writer update',))
    changed = media.repository.projection_content_revision()
    assert changed != before
    with state.session() as db:
        db.execute(update(MediaItem).where(MediaItem.id == 1).values(title='Rolled back'))
        db.rollback()
    assert media.repository.projection_content_revision() == changed


def test_unrelated_cache_and_runtime_metadata_do_not_invalidate_projection(tmp_path):
    media, state = catalog_service(tmp_path)
    before = media.repository.projection_content_revision()
    state.set_cache('video_meta', 'fixture', {'duration': 123})
    state.set_meta('fixture_heartbeat', 'new')
    assert media.repository.projection_content_revision() == before


def test_missing_change_trigger_falls_back_and_repair_fences_unobserved_updates(tmp_path):
    media, state = catalog_service(tmp_path)
    before = media.repository.projection_content_revision()
    with state.engine.begin() as connection:
        names = connection.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='media_items' AND sql LIKE '%AFTER UPDATE%'" )).scalars().all()
        assert len(names) == 1
        connection.execute(text('DROP TRIGGER "' + names[0].replace('"', '""') + '"'))
    with sqlite3.connect(state.path) as legacy:
        legacy.execute('UPDATE media_items SET title=? WHERE id=1', ('Unobserved update',))
    fallback = media.repository.projection_content_revision()
    assert fallback != before
    state.initialize()
    assert media.repository.projection_content_revision() != before
    assert media.repository.projection_content_revision() != fallback


def test_legacy_read_only_database_uses_full_hash_without_installing_schema(tmp_path):
    from ab_monitor.repositories.media import MediaRepository
    from ab_monitor.repositories.models import Base
    from ab_monitor.repositories.state import StateRepository
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    state = StateRepository(tmp_path / 'legacy.db')
    Base.metadata.create_all(state.engine)
    repo = MediaRepository(state)
    root = repo.migrate_legacy_root(str(tmp_path / 'library'), '/fixture')
    before = repo.projection_content_revision()
    with state.session() as db, db.begin():
        db.execute(update(MediaRoot).where(MediaRoot.id == root['id']).values(name='Changed legacy root'))
    readonly = StateRepository.__new__(StateRepository)
    readonly.engine = create_engine('sqlite://', creator=lambda: sqlite3.connect('file:' + str(state.path) + '?mode=ro', uri=True))
    readonly.sessions = sessionmaker(readonly.engine)
    changed = MediaRepository(readonly).projection_content_revision()
    assert changed != before and len(changed) == 64
    with readonly.session() as db:
        assert db.scalar(text("SELECT count(*) FROM sqlite_master WHERE name='aniplayer_catalog_revision_v1'")) == 0
    readonly.engine.dispose()


def test_franchise_namespace_transitions_and_delete_invalidate_but_other_caches_do_not(tmp_path):
    media, state = catalog_service(tmp_path)
    state.set_cache('series_franchise', 'fixture', {'same_series': True})
    before = media.repository.projection_content_revision()
    with sqlite3.connect(state.path) as legacy:
        legacy.execute("UPDATE cache_entries SET namespace='video_meta' WHERE cache_key='fixture'")
    removed = media.repository.projection_content_revision()
    assert removed != before
    with sqlite3.connect(state.path) as legacy:
        legacy.execute("UPDATE cache_entries SET value_json='{}' WHERE cache_key='fixture'")
    assert media.repository.projection_content_revision() == removed
    with sqlite3.connect(state.path) as legacy:
        legacy.execute("UPDATE cache_entries SET namespace='series_franchise' WHERE cache_key='fixture'")
    restored = media.repository.projection_content_revision()
    assert restored != removed
    assert state.delete_cache_entry('series_franchise', 'fixture')
    assert media.repository.projection_content_revision() != restored


def test_change_tracking_does_not_bypass_background_write_or_commit_fences(tmp_path):
    from ab_monitor.persistence.execution import background_write_control
    media, state = catalog_service(tmp_path)
    before = media.repository.projection_content_revision()
    def reject():
        raise InterruptedError('lost write ownership')
    with (background_write_control(reject), pytest.raises(InterruptedError, match='lost write ownership'),
          state.session() as db, db.begin()):
        db.execute(update(MediaItem).where(MediaItem.id == 1).values(title='Rejected'))
    assert media.repository.projection_content_revision() == before
    checks = []
    def reject_commit():
        checks.append(True)
        if len(checks) > 1:
            reject()
    with (background_write_control(reject_commit), pytest.raises(InterruptedError, match='lost write ownership'),
          state.session() as db, db.begin()):
        db.execute(update(MediaItem).where(MediaItem.id == 1).values(title='Rolled back at commit'))
    assert media.repository.projection_content_revision() == before


def test_insert_and_root_delete_are_tracked_and_reinitialization_keeps_epoch(tmp_path):
    from ab_monitor.repositories.media import MediaRepository
    from ab_monitor.repositories.state import StateRepository
    state = StateRepository(tmp_path / 'fixture.db')
    state.initialize()
    repo = MediaRepository(state)
    before = repo.projection_content_revision()
    root = repo.migrate_legacy_root(str(tmp_path / 'library'), '/fixture')
    inserted = repo.projection_content_revision()
    assert inserted != before
    state.initialize()
    assert repo.projection_content_revision() == inserted
    with state.session() as db, db.begin():
        db.execute(delete(MediaRoot).where(MediaRoot.id == root['id']))
    assert repo.projection_content_revision() != inserted


def test_web_and_worker_can_install_tracking_concurrently_on_existing_database(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from ab_monitor.repositories.media import MediaRepository
    from ab_monitor.repositories.models import Base
    from ab_monitor.repositories.state import StateRepository
    path = tmp_path / 'shared.db'
    first, second = StateRepository(path), StateRepository(path)
    Base.metadata.create_all(first.engine)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda state: state.initialize(), [first, second]))
    assert MediaRepository(first).projection_content_revision() == MediaRepository(second).projection_content_revision()
    assert MediaRepository(first).projection_content_revision().startswith('catalog-v1:')


@pytest.mark.parametrize('operation', ['insert', 'update'])
def test_legacy_replace_cross_namespace_tracks_implicitly_deleted_franchise(tmp_path, operation):
    media, state = catalog_service(tmp_path)
    state.set_cache('series_franchise', 'replaced', {'same_series': True})
    state.set_cache('video_meta', 'replacement', {'duration': 123})
    before = media.repository.projection_content_revision()
    with sqlite3.connect(state.path) as legacy:
        assert legacy.execute('PRAGMA recursive_triggers').fetchone()[0] == 0
        franchise_id = legacy.execute("SELECT id FROM cache_entries WHERE namespace='series_franchise' AND cache_key='replaced'").fetchone()[0]
        if operation == 'insert':
            legacy.execute("INSERT OR REPLACE INTO cache_entries (id,namespace,cache_key,value_json,created_at,updated_at) VALUES (?,'video_meta','new-replacement','{}','2026-10-14','2026-10-14')", (franchise_id,))
        else:
            legacy.execute("UPDATE OR REPLACE cache_entries SET id=? WHERE namespace='video_meta' AND cache_key='replacement'", (franchise_id,))
        assert legacy.execute("SELECT count(*) FROM cache_entries WHERE namespace='series_franchise' AND cache_key='replaced'").fetchone()[0] == 0
    assert media.repository.projection_content_revision() != before
