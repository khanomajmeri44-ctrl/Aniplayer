import json

import pytest
from ab_monitor.playback.quality_ladder import (
    MAX_LADDER_LOSS_DB,
    FinalistSelection,
    LadderPoint,
    ladder_quality_loss,
    measurement_candidates,
    select_finalists,
    select_ladder,
    select_ladder_audit,
)
from ab_monitor.playback.quality_recipes import RenditionEncoding


def synthetic_ten():
    return [LadderPoint(f'p{index}', 1080, index * 100.0, 20.0 + index) for index in range(1, 11)]


def test_candidate_grid_keeps_existing_points_and_adds_low_tiers():
    rows = measurement_candidates(1080)
    assert [row.id for row in rows] == [
        'rd-h360-b300', 'rd-h360-b600', 'rd-h480-b500', 'rd-h480-b900',
        'rd-h720-b900', 'rd-h720-b1500', 'rd-h720-b2400',
        'rd-h1080-b900', 'rd-h1080-b1500', 'rd-h1080-b2400']
    assert [row.id for row in measurement_candidates(720)] == [
        'rd-h360-b300', 'rd-h360-b600', 'rd-h480-b500', 'rd-h480-b900',
        'rd-h720-b900', 'rd-h720-b1500', 'rd-h720-b2400']
    assert [row.id for row in measurement_candidates(480)] == [
        'rd-h360-b300', 'rd-h360-b600', 'rd-h480-b500', 'rd-h480-b900']
    assert [row.id for row in measurement_candidates(360)] == ['rd-h360-b300', 'rd-h360-b600']


def test_selection_keeps_low_and_high_endpoints_and_bounds_the_ladder():
    points = [LadderPoint(f'p{index}', height, rate, quality) for index, (height, rate, quality) in enumerate([
        (360, 300, 30), (360, 600, 34), (480, 500, 36), (480, 900, 39),
        (720, 900, 41), (720, 1500, 44), (720, 2400, 47),
        (1080, 900, 42), (1080, 1500, 45), (1080, 2400, 50)])]
    selected = select_ladder(points, max_points=6)
    assert 4 <= len(selected) <= 6
    assert 'p0' in selected  # cheapest playable
    assert 'p9' in selected  # highest quality
    assert any(point_id.startswith('p2') for point_id in selected)  # 480 tier retained
    assert selected == tuple(sorted(selected, key=lambda point_id: points[int(point_id[1:])].measured_kbps))


def test_selection_returns_all_points_when_the_cap_is_not_exceeded():
    points = [LadderPoint('a', 720, 1000, 40), LadderPoint('b', 1080, 2000, 45)]
    assert select_ladder(points, max_points=6) == ('a', 'b')


def test_selection_rejects_duplicate_or_invalid_points():
    with pytest.raises(ValueError):
        select_ladder([LadderPoint('a', 720, 1000, 40), LadderPoint('a', 1080, 2000, 45)])
    with pytest.raises(ValueError):
        select_ladder([LadderPoint('a', 720, 0, 40)])


def test_pareto_filter_runs_even_when_input_fits_the_cap():
    points = [LadderPoint('cheap', 360, 300, 30), LadderPoint('bad-hi', 720, 900, 20),
              LadderPoint('good-hi', 1080, 1000, 45)]
    assert select_ladder(points, max_points=6) == ('cheap', 'good-hi')


def test_max_points_is_strict_and_keeps_endpoint_priority():
    points = [LadderPoint(f'p{index}', height, rate, quality) for index, (height, rate, quality) in enumerate([
        (360, 300, 30), (480, 500, 36), (720, 900, 41), (1080, 900, 42),
        (720, 1500, 44), (1080, 2400, 50)])]
    selected = select_ladder(points, max_points=4)
    assert len(selected) == 4
    assert selected[0] == 'p0' and selected[-1] == 'p5'


def test_quality_loss_audit_reports_the_worst_breakpoint():
    points = [LadderPoint('a', 360, 300, 30), LadderPoint('b', 480, 500, 36),
              LadderPoint('c', 720, 900, 41), LadderPoint('d', 1080, 2400, 50)]
    assert ladder_quality_loss(points, ['a', 'd']) == pytest.approx(11.0)


def test_bounded_audit_expands_beyond_the_cap_instead_of_accepting_four_db_loss():
    points = synthetic_ten()
    fixed = select_ladder_audit(points, max_points=6, max_loss_db=MAX_LADDER_LOSS_DB,
                                max_total_points=len(points))
    assert fixed.within_limit and fixed.expanded and not fixed.full_frontier
    assert len(fixed.ids) == 9 and fixed.max_loss_db <= MAX_LADDER_LOSS_DB
    record = json.loads(json.dumps(fixed.to_record(), allow_nan=False))
    assert record['ids'] == list(fixed.ids)
    assert record['limit_db'] == MAX_LADDER_LOSS_DB
    assert record['max_loss_db'] <= MAX_LADDER_LOSS_DB and record['expanded'] is True


def test_bounded_audit_reports_an_over_limit_ladder_when_expansion_is_not_allowed():
    points = synthetic_ten()
    fixed = select_ladder_audit(points, max_points=6, max_loss_db=MAX_LADDER_LOSS_DB,
                                max_total_points=6)
    assert not fixed.within_limit and not fixed.full_frontier
    assert fixed.ids == ('p1', 'p2', 'p3', 'p4', 'p5', 'p10')
    assert fixed.max_loss_db == 4.0


def test_coarse_audit_falls_back_to_a_full_grid_when_the_coarse_proxy_exceeds_the_limit():
    encodings = tuple(RenditionEncoding(f'p{index}', 1080, index * 100) for index in range(1, 11))
    fallback = select_finalists(encodings, synthetic_ten(), max_points=6,
                                max_loss_db=MAX_LADDER_LOSS_DB, max_total_points=10)
    assert isinstance(fallback, FinalistSelection)
    assert fallback.basis == 'full-grid-fallback'
    assert fallback.ids == tuple(row.id for row in encodings)
    bounded_points = [LadderPoint(f'p{index}', 1080, index * 100.0, 20.0 + index * 0.05)
                      for index in range(1, 11)]
    bounded = select_finalists(encodings, bounded_points, max_points=6,
                               max_loss_db=MAX_LADDER_LOSS_DB, max_total_points=10)
    assert bounded.basis == 'coarse-bounded'
    assert len(bounded.ids) <= 6 and bounded.coarse is not None and bounded.coarse.within_limit


def test_marginal_gain_below_half_db_stops_filling():
    points = [LadderPoint('a', 360, 300, 30), LadderPoint('b', 480, 500, 36),
              LadderPoint('c', 720, 900, 41), LadderPoint('d', 720, 1000, 41.2),
              LadderPoint('e', 720, 1100, 41.4), LadderPoint('f', 1080, 2400, 50),
              LadderPoint('g', 1080, 3000, 50.1)]
    selected = select_ladder(points, max_points=6)
    assert 'd' not in selected


def test_cropped_hd_measurement_keeps_a_source_height_candidate():
    from ab_monitor.playback.quality_ladder import measurement_candidates

    assert {row.height for row in measurement_candidates(1072)} == {360, 480, 720, 1072}
    assert max(row.height for row in measurement_candidates(1071)) == 1070
