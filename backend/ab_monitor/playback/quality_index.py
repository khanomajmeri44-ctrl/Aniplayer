"""Find complete measured recipes using authorized source stat, never a probe."""
from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from ..capabilities.cache import MetadataCache
from ..capabilities.external import ExecutionControl
from .hardware_policy import DecodePlan
from .quality_ladder import MAX_LADDER_LOSS_DB
from .quality_recipes import (
    EncoderSettings,
    LegacyQualityRecipeStore,
    QualityRecipe,
    QualityRecipeStore,
    SourceIdentity,
)
from .quality_validation import recipe_is_playable


class QualityRecipeIndex:
    namespace = 'playback_measured_quality_source_index_v2'
    legacy_namespace = 'playback_measured_quality_source_index_v1'

    def __init__(self, *, cache: MetadataCache, settings: Callable[[], EncoderSettings],
                 reference: Callable[[SourceIdentity], str], stat_file: Callable[[Path], os.stat_result],
                 current_decode: Callable[[SourceIdentity], DecodePlan] | None = None,
                 max_ladder_loss_db: float = MAX_LADDER_LOSS_DB) -> None:
        if (not isinstance(max_ladder_loss_db, (int, float))
                or not math.isfinite(max_ladder_loss_db) or max_ladder_loss_db <= 0):
            raise ValueError('invalid ladder loss limit')
        self.cache, self.settings, self.reference, self.stat_file = cache, settings, reference, stat_file
        self.current_decode = current_decode
        self.max_ladder_loss_db = float(max_ladder_loss_db)

    def key(self, path: Path, encoding: str) -> str:
        if not path.is_absolute() or re.fullmatch('[a-f0-9]{64}', encoding) is None:
            raise ValueError('invalid authorized source index identity')
        value = self.stat_file(path)
        if not stat.S_ISREG(value.st_mode) or value.st_size <= 0:
            raise ValueError('source index requires nonempty media')
        # Private cache key only. Neither media content nor native metadata is
        # read; ctime/identity prevent same-name/same-size replacement reuse.
        signature = [str(path), value.st_dev, value.st_ino, value.st_size,
                     value.st_mtime_ns, value.st_ctime_ns, encoding]
        return hashlib.sha256(json.dumps(signature, separators=(',', ':')).encode()).hexdigest()

    def _capture(self, path: Path, source: SourceIdentity) -> SourceIdentity:
        return SourceIdentity.capture(path, width=source.width, height=source.height,
            duration=source.duration, fps=source.fps, bit_depth=source.bit_depth,
            has_audio=source.has_audio, stat_file=self.stat_file)

    def _recipe_store(self, path: Path, source: SourceIdentity) -> QualityRecipeStore:
        return QualityRecipeStore(self.cache, current_source=functools.partial(self._capture, path, source),
            current_encoding=lambda: self.settings().fingerprint, current_reference=self.reference)

    def read(self, path: Path) -> QualityRecipe | None:
        settings = self.settings()
        if settings.runtime_build == 'unverified':
            return None
        try:
            key = self.key(path, settings.fingerprint)
            for namespace in (self.namespace, self.legacy_namespace):
                value = self.cache.get_any(namespace, key)
                if (not isinstance(value, dict) or set(value) != {'schema', 'source'}
                        or type(value['schema']) is not int or value['schema'] != 1):
                    continue
                source = SourceIdentity(**value['source'])
                if self.key(path, settings.fingerprint) != key or self.settings() != settings:
                    return None
                # An index record contains metadata, never a ready quality score.
                # The complete-recipe owner validates scores, coverage, encoder
                # and reference policy on both sides.
                row = self._recipe_store(path, source).read(source, settings.fingerprint)
                if row is None:
                    legacy = LegacyQualityRecipeStore(
                        self.cache,
                        current_source=functools.partial(self._capture, path, source),
                        current_encoding=lambda: self.settings().fingerprint,
                        current_reference=self.reference,
                    )
                    row = legacy.read(source, settings.fingerprint)
                if row is None:
                    continue
                if self.current_decode is not None and self.current_decode(source) != row.settings.decode:
                    return None
                if not recipe_is_playable(row, self.max_ladder_loss_db):
                    # A stale over-limit v2 record must fall through to a
                    # compatible v1 copy in the legacy namespace.
                    continue
                return row
            return None
        except (FileNotFoundError, KeyError, TypeError, ValueError, OverflowError):
            return None

    def publish(self, path: Path, recipe: QualityRecipe, execution: ExecutionControl) -> None:
        execution.checkpoint()
        def validate() -> None:
            execution.checkpoint()
            current = self.settings()
            if (current.runtime_build == 'unverified' or current != recipe.settings
                    or (self.current_decode is not None and self.current_decode(recipe.source) != recipe.settings.decode)):
                raise InterruptedError('quality index encoder changed')
            if self._capture(path, recipe.source) != recipe.source:
                raise InterruptedError('quality index source changed')
            if self._recipe_store(path, recipe.source).read(recipe.source, current.fingerprint) != recipe:
                raise ValueError('quality index requires a complete current recipe')
            if not recipe_is_playable(recipe, self.max_ladder_loss_db):
                raise ValueError('quality index rejects an invalid v2 ladder')
        validate()
        key = self.key(path, recipe.settings.fingerprint)
        value = {'schema': 1, 'source': asdict(recipe.source)}
        def write() -> None:
            validate()
            if self.key(path, recipe.settings.fingerprint) != key:
                raise InterruptedError('quality index source changed before publication')
            execution.checkpoint()
            self.cache.set(self.namespace, key, value)
        execution.commit(write)
