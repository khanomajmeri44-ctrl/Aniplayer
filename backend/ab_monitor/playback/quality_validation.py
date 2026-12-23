"""Shared, side-effect-free validity checks for persisted measured recipes."""
from __future__ import annotations

from .quality_ladder import MAX_LADDER_LOSS_DB, MAX_LADDER_POINTS, LadderPoint, LadderSelection, select_ladder_audit
from .quality_recipes import QualityRecipe, V2QualityRecipe


def ladder_audit(recipe: QualityRecipe, max_loss_db: float = MAX_LADDER_LOSS_DB) -> LadderSelection | None:
    if not isinstance(recipe, V2QualityRecipe):
        return None
    points = tuple(LadderPoint(row.id, row.height, row.measured_kbps, row.quality)
                   for row in recipe.candidates)
    return select_ladder_audit(points, max_points=6, max_loss_db=max_loss_db,
                               max_total_points=min(len(points), MAX_LADDER_POINTS))


def recipe_is_playable(recipe: QualityRecipe | None,
                       max_loss_db: float = MAX_LADDER_LOSS_DB) -> bool:
    """v1 records keep their frozen contract; v2 must match the bounded
    ladder derived from its stored candidates. This never probes or encodes."""
    if recipe is None:
        return False
    if not isinstance(recipe, V2QualityRecipe):
        return True
    audit = ladder_audit(recipe, max_loss_db)
    return audit is not None and audit.within_limit and recipe.ladder == audit.ids
