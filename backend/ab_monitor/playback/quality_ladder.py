"""Per-title candidate grid and final encode-set selection.

The measurement candidate set may contain more points than the final ladder.
Selection keeps the cheapest and highest-quality endpoints and the cheapest
point at every represented height, then fills by marginal quality per kbps.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from .quality_recipes import RenditionEncoding


@dataclass(frozen=True, slots=True)
class LadderPoint:
    id: str
    height: int
    measured_kbps: float
    quality: float


def measurement_candidates(source_height: int) -> tuple[RenditionEncoding, ...]:
    if type(source_height) is not int or source_height <= 0:
        raise ValueError('invalid source height')
    even = max(2, source_height // 2 * 2)
    rows: tuple[tuple[int, int], ...]
    if even > 720:
        high = min(even, 1080)
        rows = ((360, 300), (360, 600), (480, 500), (480, 900),
                (720, 900), (720, 1500), (720, 2400),
                (high, 900), (high, 1500), (high, 2400))
    elif even >= 720:
        rows = ((360, 300), (360, 600), (480, 500), (480, 900),
                (720, 900), (720, 1500), (720, 2400))
    elif even >= 480:
        rows = ((360, 300), (360, 600), (480, 500), (480, 900))
    else:
        rows = ((even, 300), (even, 600))
    return tuple(RenditionEncoding(f'rd-h{height}-b{rate}', height, rate)
                 for height, rate in rows if height <= even)


MIN_MARGINAL_GAIN_DB = 0.5
MAX_LADDER_LOSS_DB = 1.0
MAX_LADDER_POINTS = 12


class LadderQualityLossError(ValueError):
    """The measured ladder cannot satisfy the published quality-loss bound."""


@dataclass(frozen=True, slots=True)
class LadderSelection:
    ids: tuple[str, ...]
    max_loss_db: float
    limit_db: float
    worst_budget_kbps: float | None
    candidate_count: int
    frontier_count: int
    expanded: bool
    full_frontier: bool

    @property
    def within_limit(self) -> bool:
        return self.max_loss_db <= self.limit_db

    def to_record(self) -> dict[str, object]:
        return {'ids': list(self.ids), 'max_loss_db': self.max_loss_db, 'limit_db': self.limit_db,
                'worst_budget_kbps': self.worst_budget_kbps, 'candidate_count': self.candidate_count,
                'frontier_count': self.frontier_count, 'expanded': self.expanded,
                'full_frontier': self.full_frontier, 'within_limit': self.within_limit}


@dataclass(frozen=True, slots=True)
class FinalistSelection:
    ids: tuple[str, ...]
    basis: str
    coarse: LadderSelection | None

    def to_record(self) -> dict[str, object]:
        return {'ids': list(self.ids), 'basis': self.basis,
                'coarse': None if self.coarse is None else self.coarse.to_record()}


def _frontier(rows: tuple[LadderPoint, ...]) -> list[LadderPoint]:
    ordered = sorted(rows, key=lambda row: (row.measured_kbps, -row.quality, row.id))
    frontier: list[LadderPoint] = []
    for row in ordered:
        if not frontier or row.quality > frontier[-1].quality:
            frontier.append(row)
    return frontier


def ladder_loss_details(points: Iterable[LadderPoint],
                        selected_ids: Iterable[str]) -> tuple[float, float | None]:
    """Maximum quality loss and its budget breakpoint on the full frontier.
    This is a sampling comparison, not a claim about whole-title perception."""
    rows = tuple(points)
    selected = set(selected_ids)
    frontier = _frontier(rows)
    loss, worst = 0.0, None
    for point in frontier:
        choices = [row.quality for row in frontier if row.id in selected
                   and row.measured_kbps <= point.measured_kbps]
        best = max(choices) if choices else 0.0
        delta = point.quality - best
        if delta > loss:
            loss, worst = delta, point.measured_kbps
    return max(0.0, loss), worst


def ladder_quality_loss(points: Iterable[LadderPoint], selected_ids: Iterable[str]) -> float:
    return ladder_loss_details(points, selected_ids)[0]


def _validate_points(rows: tuple[LadderPoint, ...]) -> None:
    if len({row.id for row in rows}) != len(rows):
        raise ValueError('duplicate ladder identity')
    if any(not row.id or not row.height or not math.isfinite(row.measured_kbps)
           or row.measured_kbps <= 0 or not math.isfinite(row.quality) for row in rows):
        raise ValueError('invalid ladder point')


def _selection_at_cap(frontier: list[LadderPoint], max_points: int) -> tuple[str, ...]:
    if len(frontier) <= max_points:
        return tuple(row.id for row in frontier)
    anchors: list[LadderPoint] = [frontier[0], frontier[-1]]
    for height in sorted({row.height for row in frontier}):
        cheapest = next(row for row in frontier if row.height == height)
        if all(row.id != cheapest.id for row in anchors):
            anchors.append(cheapest)
    selected: dict[str, LadderPoint] = {}
    for row in anchors:
        if len(selected) >= max_points:
            break
        selected.setdefault(row.id, row)
    while len(selected) < max_points:
        remaining = [row for row in frontier if row.id not in selected]
        if not remaining:
            break
        def marginal(row: LadderPoint) -> tuple[float, float]:
            cheaper = [p for p in selected.values() if p.measured_kbps < row.measured_kbps]
            base = max(cheaper, key=lambda p: p.measured_kbps) if cheaper else None
            gain = row.quality - (base.quality if base else 0.0)
            cost = row.measured_kbps - (base.measured_kbps if base else 0.0)
            return gain, gain / max(cost, 1.0)
        best = max(remaining, key=lambda row: (marginal(row)[1], -row.measured_kbps))
        if marginal(best)[0] < MIN_MARGINAL_GAIN_DB:
            break
        selected[best.id] = best
    return tuple(row.id for row in sorted(selected.values(), key=lambda row: row.measured_kbps))


def select_ladder(points: Iterable[LadderPoint], max_points: int = 6) -> tuple[str, ...]:
    rows = tuple(points)
    if not rows:
        return ()
    if type(max_points) is not int or max_points < 1:
        raise ValueError('invalid ladder size')
    _validate_points(rows)
    return _selection_at_cap(_frontier(rows), max_points)


def select_ladder_audit(points: Iterable[LadderPoint], *, max_points: int = 6,
                        max_loss_db: float = MAX_LADDER_LOSS_DB,
                        max_total_points: int = MAX_LADDER_POINTS) -> LadderSelection:
    """Bounded-loss selection: expand beyond the preferred cap until the
    measured frontier satisfies the published loss bound, or return the
    best available over-limit audit for the publish gate to reject."""
    rows = tuple(points)
    if type(max_points) is not int or max_points < 1:
        raise ValueError('invalid ladder size')
    if (not isinstance(max_loss_db, (int, float)) or not math.isfinite(max_loss_db)
            or max_loss_db <= 0):
        raise ValueError('invalid ladder loss limit')
    if type(max_total_points) is not int or max_total_points < 1:
        raise ValueError('invalid maximum ladder size')
    if not rows:
        return LadderSelection((), 0.0, float(max_loss_db), None, 0, 0, False, False)
    _validate_points(rows)
    frontier = _frontier(rows)
    first = min(max_points, max_total_points, len(frontier))
    last = min(max_total_points, len(frontier))
    selected_ids: tuple[str, ...] = ()
    loss, worst = 0.0, None
    for cap in range(first, last + 1):
        selected_ids = _selection_at_cap(frontier, cap)
        loss, worst = ladder_loss_details(frontier, selected_ids)
        if loss <= max_loss_db:
            return LadderSelection(selected_ids, loss, float(max_loss_db), worst, len(rows),
                                   len(frontier), cap > max_points, len(selected_ids) == len(frontier))
    selected_ids = _selection_at_cap(frontier, last)
    loss, worst = ladder_loss_details(frontier, selected_ids)
    return LadderSelection(selected_ids, loss, float(max_loss_db), worst, len(rows),
                           len(frontier), last > max_points, len(selected_ids) == len(frontier))


def select_finalists(encodings: Iterable[RenditionEncoding], points: Iterable[LadderPoint], *,
                     max_points: int = 6, max_loss_db: float = MAX_LADDER_LOSS_DB,
                     max_total_points: int = MAX_LADDER_POINTS) -> FinalistSelection:
    """Choose measured finalists from coarse evidence. If the coarse proxy
    already needs more than the preferred cap to satisfy the loss bound, the
    whole candidate grid is measured so unmeasured points are never presented
    as a proven zero-loss grid."""
    rows = tuple(encodings)
    ids = tuple(row.id for row in rows)
    measured = tuple(points)
    if tuple(point.id for point in measured) != ids:
        raise ValueError('coarse points do not match encodings')
    if len(ids) <= max_points:
        return FinalistSelection(ids, 'fits-cap', None)
    coarse = select_ladder_audit(measured, max_points=max_points, max_loss_db=max_loss_db,
                                 max_total_points=min(max_total_points, len(ids)))
    if coarse.within_limit and not coarse.expanded:
        return FinalistSelection(coarse.ids, 'coarse-bounded', coarse)
    return FinalistSelection(ids, 'full-grid-fallback', coarse)
