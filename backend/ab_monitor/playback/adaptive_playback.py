"""Identity-bound playable recipe projection, without native work or paths."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .adaptive_encoding import adaptive_tiers
from .quality_recipes import QualityRecipe
from .quality_validation import recipe_is_playable


@dataclass(frozen=True, slots=True)
class AdaptivePlayback:
    recipe: QualityRecipe
    recipe_id: str

    @property
    def cache_prefix(self) -> str:
        return 'measured-rd-v1-' + self.recipe_id

    @property
    def public(self) -> dict[str, Any]:
        rows = self.recipe.frontier
        return {
            'status': 'measured', 'recipe_id': self.recipe_id,
            'metric': rows[0].metric, 'comparison': 'sampled-content',
            'render_basis': 'source', 'budget_basis': 'delivered-kbps',
            'ladder_version': self.recipe.schema, 'min_height': min(row.height for row in rows),
            'source_height': self.recipe.source.height,
            'coverage': [list(interval) for interval in rows[0].coverage],
            'renditions': [
                {'id': row.id, 'height': row.height, 'measured_kbps': row.measured_kbps,
                 'quality': row.quality, 'playlist': f'stream_{row.id}.m3u8'}
                for row in rows
            ],
        }


def adaptive_playback(recipe: QualityRecipe | None, *, renderer: str = 'source',
                      native_ceiling: int | None = None) -> AdaptivePlayback | None:
    # Source measurements do not prove the quality of subtitle-burned output.
    # Keep that supported playback path explicitly unmeasured until its actual
    # rendered reference has matching measurements; never transplant scores.
    if recipe is None or renderer != 'source' or not recipe_is_playable(recipe):
        return None
    try:
        tiers = adaptive_tiers(recipe, recipe.source)
    except ValueError:
        return None
    if not tiers:
        return None
    if native_ceiling is not None:
        heights = {tier.height for tier in tiers}
        # A measured ladder can omit a height after Pareto pruning. Use the
        # bounded HLS ladder when those tiers cannot implement the source policy.
        if (max(heights) != native_ceiling
                or recipe.frontier[-1].height != native_ceiling
                or (native_ceiling < 720 and len(heights) != 1)
                or len(tiers) < 2):
            return None
    identity = hashlib.sha256(json.dumps(recipe.to_record(), sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return AdaptivePlayback(recipe, identity)


def public_recipe(recipe: QualityRecipe | None, *, native_ceiling: int | None = None) -> dict[str, Any]:
    playable = adaptive_playback(recipe, native_ceiling=native_ceiling)
    return {'status': 'unmeasured'} if playable is None else playable.public
