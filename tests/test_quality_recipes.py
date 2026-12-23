"""Identity-fenced measured recipes on the actual persistent cache adapter."""

import hashlib
from dataclasses import replace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.persistence.cache import SqliteCacheAdapter
from ab_monitor.playback.adaptive_playback import adaptive_playback
from ab_monitor.playback.quality_envelope import MeasuredRendition
from ab_monitor.playback.quality_recipes import (
    EncoderSettings,
    LegacyQualityRecipeStore,
    QualityRecipe,
    QualityRecipeStore,
    RenditionEncoding,
    SourceIdentity,
)
from ab_monitor.repositories.state import StateRepository


def identity(path):
    return SourceIdentity.capture(
        path, width=1920, height=1080, duration=1000.0, fps="24000/1001", bit_depth=8, has_audio=True
    )


def recipe(source, settings=None):
    settings = settings or EncoderSettings()
    reference = source.fingerprint + ":" + hashlib.sha256(b"common1080depth8fps24").hexdigest()
    rows = tuple(
        MeasuredRendition(
            id=name,
            height=height,
            measured_kbps=rate,
            quality=score,
            metric="xpsnr-luma-7.1.5",
            reference=reference,
            encoding=settings.fingerprint,
            coverage=((60.0, 3.0), (180.0, 3.0)),
        )
        for name, height, rate, score in [("r720", 720, 900.0, 42.0), ("r1080", 1080, 950.0, 41.0)]
    )
    return QualityRecipe(
        source=source,
        settings=settings,
        reference=reference,
        candidates=rows,
        encodings=(RenditionEncoding("r720", 720, 1000), RenditionEncoding("r1080", 1080, 1000)),
        evidence_hashes=(hashlib.sha256(b"fixture measurement log").hexdigest(),),
    )


@pytest.fixture
def kit(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"original media identity fixture")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    cache = SqliteCacheAdapter(repository)
    store = QualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: EncoderSettings().fingerprint,
        current_reference=lambda source: recipe(source).reference,
    )
    yield path, repository, cache, store
    repository.engine.dispose()


def test_recipe_survives_new_sqlite_adapter_and_keeps_lower_resolution_winner(kit):
    path, repository, _, store = kit
    row = recipe(identity(path))
    store.publish(row, ContextExternalExecution())
    reopened = QualityRecipeStore(
        SqliteCacheAdapter(repository),
        current_source=lambda: identity(path),
        current_encoding=lambda: row.settings.fingerprint,
        current_reference=lambda source: recipe(source).reference,
    )
    assert reopened.read(identity(path), row.settings.fingerprint) == row
    assert [r.id for r in row.frontier] == ["r720"]


def test_schema1_legacy_recipe_is_readable_with_unchanged_identity_rules(kit):
    path, _, cache, _ = kit
    row = recipe(identity(path))
    legacy = LegacyQualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: row.settings.fingerprint,
        current_reference=lambda source: row.reference,
    )
    value = row.to_record()
    value['schema'] = 1
    for key in ('ladder', 'ladder_version', 'min_height'):
        value.pop(key, None)
    cache.set(legacy.namespace, legacy.key(row.source, row.settings.fingerprint), value)
    assert legacy.read(row.source, row.settings.fingerprint) == row
    path.write_bytes(b"replaced legacy media bytes")
    assert legacy.read(row.source, row.settings.fingerprint) is None


def test_schema1_double_read_keeps_recipe_id_and_transcode_prefix(kit):
    path, _, cache, _ = kit
    row = recipe(identity(path), EncoderSettings(runtime_build='f' * 64))
    legacy = LegacyQualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: row.settings.fingerprint,
        current_reference=lambda source: row.reference,
    )
    record = row.to_record()
    assert record['schema'] == 1
    assert set(record) == {'schema', 'complete', 'source', 'settings', 'reference', 'candidates',
                           'encodings', 'evidence_hashes'}
    legacy_value = dict(record)
    cache.set(legacy.namespace, legacy.key(row.source, row.settings.fingerprint), legacy_value)
    loaded = legacy.read(row.source, row.settings.fingerprint)
    assert loaded is not None and loaded.to_record() == record
    direct, reread = adaptive_playback(row), adaptive_playback(loaded)
    assert direct is not None and reread is not None
    assert direct.recipe_id == reread.recipe_id
    assert direct.cache_prefix == reread.cache_prefix == 'measured-rd-v1-' + direct.recipe_id
    assert reread.public['ladder_version'] == 1


def test_replaced_source_and_changed_encoder_never_reuse_old_recipe(kit):
    path, _, _, store = kit
    old = identity(path)
    row = recipe(old)
    store.publish(row, ContextExternalExecution())
    assert store.read(old, replace(row.settings, preset="fast").fingerprint) is None
    path.write_bytes(b"replaced media bytes, same filename")
    assert store.read(identity(path), row.settings.fingerprint) is None
    with pytest.raises(InterruptedError, match="source"):
        store.publish(row, ContextExternalExecution())


def test_source_is_revalidated_inside_atomic_execution_commit(kit):
    path, _, _, store = kit
    row = recipe(identity(path))

    class ReplacedAtCommit:
        def checkpoint(self):
            pass

        def commit(self, callback):
            path.write_bytes(b"changed after the initial validation")
            callback()

    with pytest.raises(InterruptedError, match="source"):
        store.publish(row, ReplacedAtCommit())
    assert store.read(identity(path), row.settings.fingerprint) is None


def test_revoked_execution_cannot_publish_a_ready_recipe(kit):
    path, _, _, store = kit
    row = recipe(identity(path))

    class Revoked:
        def checkpoint(self):
            raise InterruptedError("lease lost")

        def commit(self, callback):
            raise InterruptedError("lease lost")

    with pytest.raises(InterruptedError, match="lease lost"):
        store.publish(row, Revoked())
    assert store.read(identity(path), row.settings.fingerprint) is None


@pytest.mark.parametrize(
    "damage", ["partial", "bad-score", "wrong-reference", "missing-encode", "missing-proof", "schema-bool"]
)
def test_corrupt_or_partial_cached_recipe_is_unknown_without_mutating_cache(kit, damage):
    path, _, cache, store = kit
    row = recipe(identity(path))
    value = row.to_record()
    if damage == "partial":
        value["complete"] = False
    if damage == "bad-score":
        value["candidates"][0]["quality"] = "not measured"
    if damage == "wrong-reference":
        value["candidates"][0]["reference"] = "another source"
    if damage == "missing-encode":
        value["encodings"].pop()
    if damage == "missing-proof":
        value["evidence_hashes"] = []
    if damage == "schema-bool":
        value["schema"] = True
    cache.set(store.namespace, store.key(row.source, row.settings.fingerprint), value)
    assert store.read(row.source, row.settings.fingerprint) is None
    assert cache.get_any(store.namespace, store.key(row.source, row.settings.fingerprint)) == value


def test_missing_scores_or_incompatible_encoding_metadata_cannot_form_ready_recipe(kit):
    path, _, _, _ = kit
    row = recipe(identity(path))
    with pytest.raises(ValueError):
        replace(row, candidates=())
    with pytest.raises(ValueError):
        replace(row, encodings=(replace(row.encodings[0], height=1080), *row.encodings[1:]))
    with pytest.raises(ValueError):
        replace(row, reference="another-source-reference")
    with pytest.raises(ValueError):
        replace(row, evidence_hashes=())
    with pytest.raises(ValueError):
        replace(row, settings=replace(row.settings, audio_kbps=128))


def test_source_signature_carries_real_reference_properties_and_rejects_missing_metadata(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"media")
    first = identity(path)
    changed = SourceIdentity.capture(
        path, width=1920, height=1080, duration=1000.0, fps="24/1", bit_depth=10, has_audio=True
    )
    assert changed.fingerprint != first.fingerprint
    with pytest.raises(ValueError):
        SourceIdentity.capture(path, width=0, height=1080, duration=1000.0, fps="0/0", bit_depth=8, has_audio=True)
    with pytest.raises(ValueError):
        EncoderSettings(preset="unbounded-user-command")


def test_current_encoding_and_measurement_policy_invalidate_cached_measurements(kit):
    path, _, cache, _ = kit
    row = recipe(identity(path))
    version = {"encoding": row.settings.fingerprint, "reference": row.reference}
    store = QualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: version["encoding"],
        current_reference=lambda source: version["reference"],
    )
    store.publish(row, ContextExternalExecution())
    version["encoding"] = replace(row.settings, preset="fast").fingerprint
    assert store.read(row.source, row.settings.fingerprint) is None
    with pytest.raises(InterruptedError, match="encoding"):
        store.publish(row, ContextExternalExecution())
    version["encoding"] = row.settings.fingerprint
    version["reference"] = row.source.fingerprint + ":" + hashlib.sha256(b"new metric/coverage version").hexdigest()
    assert store.read(row.source, row.settings.fingerprint) is None
    with pytest.raises(InterruptedError, match="measurement"):
        store.publish(row, ContextExternalExecution())


def test_changed_measurement_policy_cannot_publish_inside_commit(kit):
    path, _, cache, _ = kit
    row = recipe(identity(path))
    version = {"reference": row.reference}
    store = QualityRecipeStore(
        cache,
        current_source=lambda: identity(path),
        current_encoding=lambda: row.settings.fingerprint,
        current_reference=lambda source: version["reference"],
    )

    class ChangedAtCommit:
        def checkpoint(self):
            pass

        def commit(self, callback):
            version["reference"] = row.source.fingerprint + ":" + hashlib.sha256(b"changed during analysis").hexdigest()
            callback()

    with pytest.raises(InterruptedError, match="measurement"):
        store.publish(row, ChangedAtCommit())
    assert store.read(row.source, row.settings.fingerprint) is None


def test_source_identity_uses_injected_guarded_stat_port(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"media")
    calls = []
    def stat_file(target):
        calls.append(target)
        return target.stat()
    observed = SourceIdentity.capture(path, width=1920, height=1080, duration=1000,
                                      fps="24/1", bit_depth=10, has_audio=True, stat_file=stat_file)
    assert calls == [path] and observed.bit_depth == 10
