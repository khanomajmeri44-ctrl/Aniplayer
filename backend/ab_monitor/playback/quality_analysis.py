"""Single background analysis owner; no scheduler or first-frame work here."""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from ..capabilities.cache import MetadataCache
from ..capabilities.external import ExecutionControl
from .quality_index import QualityRecipeIndex
from .quality_ladder import MAX_LADDER_LOSS_DB, LadderQualityLossError
from .quality_process import QualityAnalysisBusy, QualityProcessRunner
from .quality_recipes import (
    EncoderSettings,
    LegacyQualityRecipeStore,
    QualityRecipe,
    QualityRecipeStore,
    RenditionEncoding,
    SourceIdentity,
    V2QualityRecipe,
)
from .quality_slot import analysis_slot
from .quality_validation import ladder_audit, recipe_is_playable


class QualityAnalysisDeferred(RuntimeError):
    """Foreground playback owns resources; retain the persistent queued job."""


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    path: Path
    source: SourceIdentity
    encodings: tuple[RenditionEncoding, ...]
    stat_file: Callable[[Path], os.stat_result] | None = None

    def capture(self) -> SourceIdentity:
        row = self.source
        return SourceIdentity.capture(self.path, width=row.width, height=row.height, duration=row.duration,
                                      fps=row.fps, bit_depth=row.bit_depth, has_audio=row.has_audio, stat_file=self.stat_file)


class Measurement(Protocol):
    def measure(self, path: Path, source: SourceIdentity, settings: EncoderSettings,
                encodings: tuple[RenditionEncoding, ...], *, directory: Path,
                execution: ExecutionControl) -> QualityRecipe: ...


class _AnalysisExecution:
    def __init__(self, owner: QualityAnalysisService, execution: ExecutionControl) -> None:
        self.owner, self.execution = owner, execution

    def checkpoint(self) -> None:
        self.execution.checkpoint()
        self.owner.checkpoint()

    def wait(self, seconds: float) -> None:
        self.checkpoint()
        self.execution.wait(seconds)
        self.checkpoint()

    def commit(self, callback: Callable[[], None]) -> None:
        self.checkpoint()
        def guarded() -> None:
            self.checkpoint()
            callback()
        self.execution.commit(guarded)


class QualityAnalysisService:
    def __init__(self, *, cache: MetadataCache, measurement: Measurement, runner: QualityProcessRunner,
                 directory: Path, settings: Callable[[], EncoderSettings],
                 reference: Callable[[SourceIdentity], str], playback_active: Callable[[], bool],
                 require_verified_runtime: bool = False, recipe_index: QualityRecipeIndex | None = None,
                 max_ladder_loss_db: float = MAX_LADDER_LOSS_DB) -> None:
        if not directory.is_absolute() or directory.is_symlink():
            raise ValueError('analysis requires an owned absolute directory')
        if (not isinstance(max_ladder_loss_db, (int, float))
                or not math.isfinite(max_ladder_loss_db) or max_ladder_loss_db <= 0):
            raise ValueError('invalid ladder loss limit')
        self.directory, self.cache, self.measurement, self.runner = directory, cache, measurement, runner
        self.settings, self.reference, self.playback_active = settings, reference, playback_active
        self.max_ladder_loss_db = float(max_ladder_loss_db)
        self.require_verified_runtime = require_verified_runtime
        self.recipe_index = recipe_index
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._busy = False
        self._checking = threading.local()

    def _recipe_store(self, request: AnalysisRequest) -> QualityRecipeStore:
        return QualityRecipeStore(self.cache, current_source=request.capture,
                                  current_encoding=lambda: self.settings().fingerprint,
                                  current_reference=self.reference)

    def _legacy_store(self, request: AnalysisRequest) -> LegacyQualityRecipeStore:
        return LegacyQualityRecipeStore(self.cache, current_source=request.capture,
                                        current_encoding=lambda: self.settings().fingerprint,
                                        current_reference=self.reference)

    def read(self, request: AnalysisRequest) -> QualityRecipe | None:
        if self._closed.is_set():
            return None
        settings = self.settings()
        if self.require_verified_runtime and settings.runtime_build == 'unverified':
            return None
        value = self._recipe_store(request).read(request.source, settings.fingerprint)
        if value is not None and not recipe_is_playable(value, self.max_ladder_loss_db):
            value = None
        if value is None:
            value = self._legacy_store(request).read(request.source, settings.fingerprint)
        if value is not None and not recipe_is_playable(value, self.max_ladder_loss_db):
            value = None
        return None if self._closed.is_set() else value

    def read_path(self, path: Path) -> QualityRecipe | None:
        if self._closed.is_set() or self.recipe_index is None:
            return None
        value = self.recipe_index.read(path)
        if value is not None and not recipe_is_playable(value, self.max_ladder_loss_db):
            value = None
        return None if self._closed.is_set() else value

    def checkpoint(self) -> None:
        """The foreground/shutdown fence also binds context-owned preparation."""
        if self._closed.is_set():
            raise InterruptedError('quality analysis is stopping')
        # Activity inspection itself uses RuntimeExecution, which calls the
        # current job checkpoint. Keep its runtime/lease checks, but do not
        # recursively inspect activity (or reacquire its lock) in that call.
        if getattr(self._checking, 'activity', False):
            return
        self._checking.activity = True
        try:
            if self.playback_active():
                raise QualityAnalysisDeferred('foreground playback owns encoding resources')
        finally:
            self._checking.activity = False

    def _preserve_evidence(self, directory: Path, recipe: QualityRecipe) -> None:
        # Keep bounded private logs/measurement records, never sampled media.
        # An orphan evidence folder is harmless if lease-fenced publication
        # subsequently fails; an incomplete recipe is never made visible.
        key = hashlib.sha256(json.dumps(recipe.to_record(), sort_keys=True).encode()).hexdigest()
        destination = self.directory / 'evidence' / key
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        files = [directory / 'evidence.json', *directory.glob('*.log')]
        for path in files:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
                raise ValueError('invalid bounded quality evidence')
            shutil.copyfile(path, destination / path.name)
            (destination / path.name).chmod(0o600)

    def _valid_finalist_subset(self, recipe: QualityRecipe, request: AnalysisRequest) -> bool:
        requested = tuple(row.id for row in request.encodings)
        final = tuple(row.id for row in recipe.encodings)
        if not final or len(set(final)) != len(final) or not set(final) <= set(requested):
            return False
        if isinstance(recipe, V2QualityRecipe):
            # A v2 two-stage recipe must preserve the requested grid order so
            # its final ladder stays reproducible and within the loss bound.
            if final != tuple(row_id for row_id in requested if row_id in set(final)):
                return False
            if tuple(row.id for row in recipe.candidates) != final:
                return False
            if not recipe_is_playable(recipe, self.max_ladder_loss_db):
                return False
        return True

    def run_one(self, request: AnalysisRequest, execution: ExecutionControl) -> QualityRecipe:
        control = _AnalysisExecution(self, execution)
        control.checkpoint()
        with self._lock:
            control.checkpoint()
            if self._busy:
                raise QualityAnalysisBusy('another title analysis is active')
            self._busy = True
            self._idle.clear()
        try:
            settings = self.settings()
            if self.require_verified_runtime and settings.runtime_build == 'unverified':
                raise ValueError('quality encoder build is not verified')
            store = self._recipe_store(request)
            existing = store.read(request.source, settings.fingerprint)
            if existing is None:
                existing = self._legacy_store(request).read(request.source, settings.fingerprint)
            if existing is not None and existing.schema == 1:
                # Legacy recipes have no ladder; their six known points are a
                # valid subset of the new candidate grid.
                if self._valid_finalist_subset(existing, request):
                    return existing
            elif existing is not None and self._valid_finalist_subset(existing, request):
                if self.recipe_index is not None:
                    self.recipe_index.publish(request.path, existing, control)
                return existing
            if request.capture() != request.source:
                raise InterruptedError('quality analysis source changed')
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with analysis_slot(self.directory / 'analysis.lock', reuse=True), TemporaryDirectory(prefix='work-', dir=self.directory) as owned:
                directory = Path(owned)
                recipe = self.measurement.measure(request.path, request.source, settings, request.encodings,
                                                  directory=directory, execution=control)
                control.checkpoint()
                if isinstance(recipe, V2QualityRecipe):
                    audit = ladder_audit(recipe, self.max_ladder_loss_db)
                    if audit is None:
                        raise LadderQualityLossError('measured ladder has no bounded selection')
                    if not audit.within_limit:
                        raise LadderQualityLossError(
                            f'measured ladder loss {audit.max_loss_db:.3f} dB exceeds '
                            f'{self.max_ladder_loss_db:.3f} dB')
                    if recipe.ladder != audit.ids:
                        raise LadderQualityLossError(
                            'measured ladder does not satisfy the bounded selection')
                if (recipe.source != request.source or recipe.settings != settings
                        or not self._valid_finalist_subset(recipe, request)):
                    raise ValueError('analysis returned mismatched encoding evidence')
                if request.capture() != request.source:
                    raise InterruptedError('quality analysis source changed')
                self._preserve_evidence(directory, recipe)
                store.publish(recipe, control)
                if self.recipe_index is not None:
                    self.recipe_index.publish(request.path, recipe, control)
                return recipe
        except BlockingIOError as error:
            raise QualityAnalysisBusy('another native title analysis retains the shared slot') from error
        finally:
            # TemporaryDirectory exits only after the synchronous real process
            # runner finishes its process-group and pipe cleanup.
            with self._lock:
                self._busy = False
                self._idle.set()

    def close(self, deadline: float) -> bool:
        self._closed.set()
        process_idle = self.runner.close(deadline)
        analysis_idle = self._idle.wait(max(0.0, deadline - time.monotonic()))
        return process_idle and analysis_idle
