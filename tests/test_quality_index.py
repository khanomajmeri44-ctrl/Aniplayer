"""Persistent stat-only recipe lookup; no first-frame metadata/native work."""
from dataclasses import asdict, replace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.persistence.cache import SqliteCacheAdapter
from ab_monitor.playback.quality_index import QualityRecipeIndex
from ab_monitor.playback.quality_ladder import MAX_LADDER_LOSS_DB, LadderPoint, select_ladder_audit
from ab_monitor.playback.quality_recipes import EncoderSettings, LegacyQualityRecipeStore, QualityRecipeStore
from ab_monitor.repositories.state import StateRepository

from tests.test_quality_analysis import synthetic_ladder_recipe
from tests.test_quality_recipes import identity, recipe


@pytest.fixture
def indexed(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"original media identity fixture")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    cache = SqliteCacheAdapter(repository)
    state = {"settings": replace(EncoderSettings(), runtime_build="f" * 64), "policy": None}
    def reference(source):
        return state['policy'] or recipe(source, state['settings']).reference
    store = QualityRecipeStore(cache, current_source=lambda: identity(path),
        current_encoding=lambda: state['settings'].fingerprint, current_reference=reference)
    index = QualityRecipeIndex(cache=cache, settings=lambda: state['settings'], reference=reference,
                              stat_file=lambda target: target.stat())
    row = recipe(identity(path), state['settings'])
    store.publish(row, ContextExternalExecution())
    yield path, repository, cache, state, index, row
    repository.engine.dispose()


def test_reopened_sqlite_lookup_recovers_actual_metadata_without_native_probe(indexed):
    path, repository, _, state, index, row = indexed
    index.publish(path, row, ContextExternalExecution())
    calls = []
    def guarded_stat(target):
        calls.append(target)
        return target.stat()
    reopened = QualityRecipeIndex(cache=SqliteCacheAdapter(repository), settings=lambda: state['settings'],
        reference=lambda source: recipe(source, state['settings']).reference, stat_file=guarded_stat)
    assert reopened.read(path) == row
    assert calls and all(target == path for target in calls)
    assert reopened.read(path).source.fps == "24000/1001"


def test_cached_over_limit_v2_is_hidden_but_valid_v2_and_v1_still_read(indexed):
    path, _, cache, state, _, _ = indexed
    source = identity(path)
    settings = state["settings"]
    _, _, reference, over = synthetic_ladder_recipe(
        source, settings, ("p1", "p2", "p3", "p4", "p5", "p10"))
    store = QualityRecipeStore(cache, current_source=lambda: source,
        current_encoding=lambda: settings.fingerprint, current_reference=lambda source: reference)
    index = QualityRecipeIndex(cache=cache, settings=lambda: settings, reference=lambda source: reference,
                               stat_file=lambda target: target.stat())
    execution = ContextExternalExecution()
    store.publish(over, execution)
    cache.set(index.namespace, index.key(path, settings.fingerprint), {'schema': 1, 'source': asdict(source)})
    assert index.read(path) is None

    selection = select_ladder_audit(
        [LadderPoint(f"p{index}", 1080, index * 100.0, 20.0 + index) for index in range(1, 11)],
        max_points=6, max_loss_db=MAX_LADDER_LOSS_DB, max_total_points=10)
    _, _, _, valid = synthetic_ladder_recipe(source, settings, selection.ids)
    store.publish(valid, execution)
    index.publish(path, valid, execution)
    assert index.read(path) == valid

    # The legacy v1 index/recipe path is covered by the fixture record.
    legacy_store = LegacyQualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: settings.fingerprint,
        current_reference=lambda source: recipe(source, state["settings"]).reference,
    )
    legacy_row = recipe(source, settings)
    cache.set(legacy_store.namespace, legacy_store.key(source, settings.fingerprint), legacy_row.to_record())
    legacy_index = QualityRecipeIndex(cache=cache, settings=lambda: settings,
        reference=lambda source: legacy_row.reference, stat_file=lambda target: target.stat())
    cache.set(legacy_index.legacy_namespace, legacy_index.key(path, settings.fingerprint),
              {'schema': 1, 'source': asdict(source)})
    assert legacy_index.read(path) == legacy_row


def test_schema1_legacy_index_and_recipe_remain_readable(indexed):
    path, _, cache, state, index, row = indexed
    legacy_store = LegacyQualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: row.settings.fingerprint,
        current_reference=lambda source: recipe(source, state['settings']).reference,
    )
    value = row.to_record()
    value['schema'] = 1
    for key in ('ladder', 'ladder_version', 'min_height'):
        value.pop(key, None)
    cache.set(legacy_store.namespace, legacy_store.key(row.source, row.settings.fingerprint), value)
    cache.set(index.legacy_namespace, index.key(path, row.settings.fingerprint),
              {'schema': 1, 'source': asdict(row.source)})
    assert index.read(path) == row


def test_file_replacement_does_not_bind_old_metadata_to_new_media(indexed):
    path, _, _, _, index, row = indexed
    index.publish(path, row, ContextExternalExecution())
    replacement = path.with_suffix('.new')
    replacement.write_bytes(b"different original source")
    replacement.replace(path)
    assert index.read(path) is None
    with pytest.raises(InterruptedError, match='source'):
        index.publish(path, row, ContextExternalExecution())


def test_missing_recipe_or_invalid_measurement_policy_is_unknown(indexed):
    path, _, cache, state, index, row = indexed
    assert index.read(path) is None
    index.publish(path, row, ContextExternalExecution())
    assert index.read(path) == row
    cache.set(QualityRecipeStore.namespace, QualityRecipeStore._key(
        row.source, row.settings.fingerprint, row.reference), {'complete': False})
    assert index.read(path) is None
    with pytest.raises(ValueError, match='complete'):
        index.publish(path, row, ContextExternalExecution())
    state['policy'] = row.source.fingerprint + ':' + 'a' * 64
    assert index.read(path) is None


def test_encoder_change_and_unverified_build_never_reuse_index(indexed):
    path, _, _, state, index, row = indexed
    index.publish(path, row, ContextExternalExecution())
    state['settings'] = replace(state['settings'], preset='fast')
    assert index.read(path) is None
    state['settings'] = replace(row.settings, runtime_build='unverified')
    assert index.read(path) is None
    with pytest.raises(InterruptedError, match='encoder'):
        index.publish(path, row, ContextExternalExecution())


def test_source_change_inside_commit_cannot_publish_index(indexed):
    path, _, _, _, index, row = indexed
    class Changed:
        def checkpoint(self): pass
        def commit(self, callback):
            path.write_bytes(b"replacement after initial validation")
            callback()
    with pytest.raises(InterruptedError, match='source'):
        index.publish(path, row, Changed())
    assert index.read(path) is None


def test_corrupt_index_and_forged_metadata_cannot_select_a_real_recipe(indexed):
    path, _, cache, _, index, row = indexed
    index.publish(path, row, ContextExternalExecution())
    key = index.key(path, row.settings.fingerprint)
    for value in ({'schema': True, 'source': asdict(row.source)},
                  {'schema': 1, 'source': {**asdict(row.source), 'fps': '60/1'}},
                  {'schema': 1, 'source': 'not metadata'}):
        cache.set(index.namespace, key, value)
        assert index.read(path) is None
        assert cache.get_any(index.namespace, key) == value


def test_missing_file_does_not_spawn_work_and_guard_errors_are_preserved(indexed):
    path, _, cache, state, index, _ = indexed
    path.unlink()
    assert index.read(path) is None
    def broken_stat(_): raise TimeoutError('storage read deadline')
    guarded = QualityRecipeIndex(cache=cache, settings=lambda: state['settings'],
                                reference=lambda source: '', stat_file=broken_stat)
    with pytest.raises(TimeoutError, match='storage read deadline'):
        guarded.read(path)


def test_canceled_publication_never_creates_a_lookup_record(indexed):
    path, _, _, _, index, row = indexed
    class Canceled:
        def checkpoint(self): raise InterruptedError('lease lost')
        def commit(self, callback): raise AssertionError('canceled commit')
    with pytest.raises(InterruptedError, match='lease lost'):
        index.publish(path, row, Canceled())
    assert index.read(path) is None


def test_lookup_rechecks_source_after_index_fetch(indexed):
    path, _, cache, state, index, row = indexed
    index.publish(path, row, ContextExternalExecution())
    class ReplacingCache:
        def get_any(self, section, key):
            value = cache.get_any(section, key)
            if section == index.namespace:
                path.write_bytes(b"replaced during lookup")
            return value
        def get(self, *args): return cache.get(*args)
        def set(self, *args): return cache.set(*args)
    reader = QualityRecipeIndex(cache=ReplacingCache(), settings=lambda: state['settings'],
        reference=lambda source: recipe(source, state['settings']).reference, stat_file=lambda target: target.stat())
    assert reader.read(path) is None
