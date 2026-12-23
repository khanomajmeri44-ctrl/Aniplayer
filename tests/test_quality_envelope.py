"""Actual cross-resolution quality, never a hard-coded height ranking."""
from dataclasses import replace
from itertools import permutations

import pytest
from ab_monitor.playback.quality_envelope import MeasuredRendition, choose_sustainable, measured_frontier


def candidate(name, height, bitrate, quality):
    return MeasuredRendition(
        id=name, height=height, measured_kbps=bitrate, quality=quality,
        metric='xpsnr-luma-7.1.5', reference='source-identity-scale-depth',
        encoding='x264-superfast-main41', coverage=((60.0, 3.0), (180.0, 3.0), (600.0, 3.0)),
    )


def test_cross_resolution_dominance_uses_actual_quality_not_height():
    low = candidate('720', 720, 1400, 42)
    high = candidate('1080', 1080, 1500, 41)
    assert measured_frontier([high, low], source_height=1080) == (low,)
    opposite = replace(high, quality=43)
    assert choose_sustainable([low, opposite], budget_kbps=1600, source_height=1080) == opposite


def test_budget_uses_actual_measured_rate_and_returns_only_encoded_points():
    low = candidate('low', 720, 900, 35)
    middle = candidate('middle', 1080, 1500, 36)
    high = candidate('high', 720, 2400, 42)
    # Middle is below the line joining low/high, yet is the best real encode
    # at this discrete budget. A convex-hull interpolation cannot be played.
    assert choose_sustainable([high, middle, low], budget_kbps=1500, source_height=1080) == middle
    assert choose_sustainable([low, middle], budget_kbps=899, source_height=1080) is None


def test_equal_rate_and_quality_ties_do_not_prefer_resolution_and_are_stable():
    a = candidate('a', 720, 1000, 40)
    b = candidate('b', 1080, 1000, 40)
    better = candidate('c', 720, 1000, 41)
    for rows in permutations([a, b, better]):
        assert measured_frontier(rows, source_height=1080) == (better,)
    for rows in permutations([a, b]):
        assert measured_frontier(rows, source_height=1080) == (a,)


@pytest.mark.parametrize('field', ['metric', 'reference', 'encoding', 'coverage'])
def test_incomparable_measurements_fail_closed(field):
    a = candidate('a', 720, 1000, 40)
    other = ((61.0, 3.0),) if field == 'coverage' else 'different'
    with pytest.raises(ValueError, match='incomparable'):
        measured_frontier([a, replace(a, id='b', **{field: other})], source_height=1080)


@pytest.mark.parametrize('changes', [
    {'measured_kbps': float('nan')}, {'measured_kbps': 0}, {'quality': float('inf')},
    {'height': 0}, {'height': True}, {'metric': ''}, {'id': ''}, {'coverage': ()},
    {'coverage': ((-1.0, 3.0),)}, {'coverage': ((60.0, 0.0),)},
    {'coverage': ((60.0, 3.0), (61.0, 3.0))},
])
def test_invalid_or_incomplete_measured_candidate_is_rejected(changes):
    with pytest.raises(ValueError):
        replace(candidate('a', 720, 1000, 40), **changes)


def test_low_resolutions_are_playable_and_source_ceiling_still_applies():
    small = candidate('480', 480, 800, 39)
    hd = candidate('720', 720, 1200, 40)
    larger = candidate('1080', 1080, 2400, 42)
    assert measured_frontier([small, hd, larger], source_height=1080) == (small, hd, larger)
    assert measured_frontier([small, hd, larger], source_height=480) == (small,)
    assert measured_frontier([small], source_height=1080) == (small,)


def test_unknown_source_duplicate_id_and_invalid_budget_are_not_guessed():
    a = candidate('a', 720, 1000, 40)
    with pytest.raises(ValueError):
        measured_frontier([a], source_height=0)
    with pytest.raises(ValueError):
        measured_frontier([a, replace(a, quality=41)], source_height=1080)
    with pytest.raises(ValueError):
        choose_sustainable([a], budget_kbps=float('nan'), source_height=1080)


def test_unknown_metric_is_never_admitted_as_measured_quality():
    row = replace(candidate('a', 720, 1000, 40), metric='unimplemented-score')
    with pytest.raises(ValueError, match='unsupported'):
        measured_frontier([row], source_height=1080)
