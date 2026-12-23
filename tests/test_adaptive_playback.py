"""Public recipe and cache identity; controlled scores are not measurements."""
from dataclasses import replace

import pytest
from ab_monitor.playback.adaptive_playback import adaptive_playback, public_recipe
from ab_monitor.playback.quality_envelope import MeasuredRendition
from ab_monitor.playback.quality_ladder import MAX_LADDER_LOSS_DB, LadderPoint, select_ladder, select_ladder_audit
from ab_monitor.playback.quality_recipes import RenditionEncoding, V2QualityRecipe
from test_adaptive_encoding import fixture_recipe


@pytest.fixture
def recipe(tmp_path):
    path = tmp_path / 'private-source.mkv'
    path.write_bytes(b'controlled identity only')
    return fixture_recipe(path)


def test_public_recipe_keeps_real_rate_and_score_identity_without_height_ranking(recipe):
    public = public_recipe(recipe)
    assert public['status'] == 'measured'
    assert public['metric'] == 'xpsnr-luma-7.1.5'
    rows = public['renditions']
    assert [r['id'] for r in rows] == ['hd_low', 'hd_high', 'small_best']
    assert rows[-1]['height'] == 720
    assert rows[-1]['quality'] > rows[0]['quality']
    assert rows[0]['measured_kbps'] == 900.0
    assert rows[0]['playlist'] == 'stream_hd_low.m3u8'
    assert public['coverage'] == [[0.0, 1.0]]
    assert public['comparison'] == 'sampled-content'
    assert public['render_basis'] == 'source'
    assert public['budget_basis'] == 'delivered-kbps'
    assert 'private-source' not in str(public)
    assert recipe.source.fingerprint not in str(public)
    assert 'evidence_hashes' not in public


def test_dominated_rows_are_not_advertised_as_playable_candidates(recipe):
    lower = replace(recipe.candidates[0], quality=40.0, measured_kbps=1900.0)
    recipe = replace(recipe, candidates=(lower, *recipe.candidates[1:]))
    assert [r['id'] for r in public_recipe(recipe)['renditions']] == ['hd_high', 'small_best']


def test_cache_identity_is_stable_and_covers_the_actual_complete_recipe(recipe):
    first = adaptive_playback(recipe)
    assert first is not None
    assert first.cache_prefix == adaptive_playback(recipe).cache_prefix
    assert len(first.public['recipe_id']) == 64
    changed = replace(recipe, evidence_hashes=('b' * 64,))
    assert first.cache_prefix != adaptive_playback(changed).cache_prefix


@pytest.mark.parametrize('renderer', ['unmeasured-burn', 'bitmap', 'unknown'])
def test_unmeasured_render_basis_cannot_relabel_original_measurements(recipe, renderer):
    assert adaptive_playback(recipe, renderer=renderer) is None


def test_public_projection_hides_a_cached_over_limit_v2_but_keeps_a_bounded_one(recipe):
    encodings = tuple(RenditionEncoding(f"p{index}", 1080, index * 100) for index in range(1, 11))
    rows = tuple(MeasuredRendition(id=row.id, height=row.height, measured_kbps=float(row.video_kbps),
                                   quality=20.0 + index, metric="xpsnr-luma-7.1.5",
                                   reference=recipe.reference, encoding=recipe.settings.fingerprint,
                                   coverage=((0.0, 1.0),))
                 for index, row in enumerate(encodings, start=1))
    points = [LadderPoint(row.id, row.height, row.measured_kbps, row.quality) for row in rows]
    over = V2QualityRecipe(recipe.source, recipe.settings, recipe.reference, rows, encodings,
                           ("a" * 64,), select_ladder(points, max_points=6))
    assert public_recipe(over) == {'status': 'unmeasured'}
    selection = select_ladder_audit(points, max_points=6, max_loss_db=MAX_LADDER_LOSS_DB,
                                    max_total_points=10)
    bounded = V2QualityRecipe(recipe.source, recipe.settings, recipe.reference, rows, encodings,
                              ("a" * 64,), selection.ids)
    assert public_recipe(bounded)['status'] == 'measured'
    assert [row['id'] for row in public_recipe(bounded)['renditions']] == list(selection.ids)


def test_missing_recipe_has_no_synthetic_rate_or_score():
    assert adaptive_playback(None) is None
    assert public_recipe(None) == {'status': 'unmeasured'}


def test_source_policy_reuses_measured_ladder_only_when_the_best_is_at_the_source_ceiling(recipe):
    assert public_recipe(recipe, native_ceiling=1080) == {"status": "unmeasured"}
    smaller = replace(recipe.candidates[-1], quality=27.0)
    compatible = replace(recipe, candidates=(*recipe.candidates[:-1], smaller))
    assert public_recipe(compatible, native_ceiling=1080)["status"] == "measured"
