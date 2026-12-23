"""Compare actual encoded candidates on one content/metric/reference basis.

This module neither encodes nor interpolates. A point is eligible only when a
caller has measured the complete delivered rate and can identify its actual
encode. Missing analysis is not a synthetic quality score.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from numbers import Real

_SUPPORTED_METRICS = frozenset({'xpsnr-luma-7.1.5'})


def _finite(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True, slots=True)
class MeasuredRendition:
    id: str
    height: int
    measured_kbps: float
    quality: float
    metric: str
    reference: str
    encoding: str
    coverage: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', self.id):
            raise ValueError('invalid rendition identity')
        if type(self.height) is not int or self.height <= 0:
            raise ValueError('invalid measured height')
        if not _finite(self.measured_kbps) or self.measured_kbps <= 0 or not _finite(self.quality):
            raise ValueError('invalid measured rate or quality')
        if any(not isinstance(value, str) or not value.strip() for value in (self.metric, self.reference, self.encoding)):
            raise ValueError('missing comparison identity')
        if not isinstance(self.coverage, tuple) or not self.coverage:
            raise ValueError('missing immutable measurement coverage')
        previous_end = 0.0
        for interval in self.coverage:
            if not isinstance(interval, tuple) or len(interval) != 2:
                raise ValueError('invalid measurement interval')
            start, duration = interval
            if not _finite(start) or not _finite(duration) or start < previous_end or duration <= 0:
                raise ValueError('invalid or overlapping measurement intervals')
            previous_end = start + duration
            if not math.isfinite(previous_end):
                raise ValueError('invalid measurement endpoint')


def measured_frontier(
    candidates: Iterable[MeasuredRendition], *, source_height: int,
) -> tuple[MeasuredRendition, ...]:
    """All non-dominated *discrete* playable points, ordered by measured rate.

    A below-hull point can still be best within an exact budget. Do not remove
    it on the assumption that a blend of neighboring encodes is playable.
    Ties use opaque identity, never a resolution preference.
    """
    if type(source_height) is not int or source_height <= 0:
        raise ValueError('unknown source height')
    rows = tuple(candidates)
    if not rows:
        return ()
    if any(not isinstance(row, MeasuredRendition) for row in rows):
        raise ValueError('unvalidated measurement')
    if len({row.id for row in rows}) != len(rows):
        raise ValueError('duplicate rendition identity')
    first = rows[0]
    basis = (first.metric, first.reference, first.encoding, first.coverage)
    if any((row.metric, row.reference, row.encoding, row.coverage) != basis for row in rows):
        raise ValueError('incomparable quality measurements')
    if first.metric not in _SUPPORTED_METRICS:
        raise ValueError('unsupported quality metric')
    floor = 1
    ceiling = min(source_height, 1080)
    eligible = sorted(
        (row for row in rows if floor <= row.height <= ceiling),
        key=lambda row: (row.measured_kbps, -row.quality, row.id),
    )
    frontier: list[MeasuredRendition] = []
    for row in eligible:
        if not frontier or row.quality > frontier[-1].quality:
            frontier.append(row)
    return tuple(frontier)


def choose_sustainable(
    candidates: Iterable[MeasuredRendition], *, budget_kbps: float, source_height: int,
) -> MeasuredRendition | None:
    """Best measured quality inside an explicit delivery budget, or no HD fit.

    Throughput safety margins, actual playback rate and switching hysteresis
    belong to the player controller, which supplies this budget explicitly.
    """
    if not _finite(budget_kbps) or budget_kbps < 0:
        raise ValueError('invalid delivery budget')
    result = None
    for row in measured_frontier(candidates, source_height=source_height):
        if row.measured_kbps <= budget_kbps:
            result = row
    return result
