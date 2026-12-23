"""Composition of the off-click measured-quality job owner."""
from __future__ import annotations

import logging
import os
from dataclasses import replace
from pathlib import Path

from ..capabilities.cache import MetadataCache
from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..jobs.ports import DomainJobCapabilities
from ..playback.files import media_version_token
from ..playback.hardware_policy import DecodePlan
from ..playback.hardware_runtime import HardwareRuntime
from ..playback.quality_activity import ForegroundPlaybackActivity
from ..playback.quality_analysis import AnalysisRequest, QualityAnalysisService
from ..playback.quality_encoder import QualityEncoderIdentity
from ..playback.quality_index import QualityRecipeIndex
from ..playback.quality_jobs import QualityAnalysisJobs, QualityTarget
from ..playback.quality_measurement import MeasurementPolicy, QualityMeasurement
from ..playback.quality_preparation import QualityRequestPreparation
from ..playback.quality_process import QualityProcessRunner
from ..playback.quality_recipes import EncoderSettings, SourceIdentity
from ..playback.sources import PlaybackSourcesService
from .settings import RuntimeSettings

LOG = logging.getLogger('uvicorn.error.quality')


def quality_encoder_paths(settings: RuntimeSettings) -> tuple[str, str]:
    """Quality measurement may need a pinned FFmpeg (XPSNR-capable) while the
    general transcoder keeps the distribution build and its codec coverage."""
    return (os.environ.get('AB_MONITOR_QUALITY_FFMPEG') or str(settings.ffmpeg_path),
            os.environ.get('AB_MONITOR_QUALITY_FFPROBE') or str(settings.ffprobe_path))


def build_quality_runtime(*, root: Path, settings: RuntimeSettings, cache: MetadataCache,
                          jobs: DomainJobCapabilities, sources: PlaybackSourcesService,
                          activity: ForegroundPlaybackActivity,
                          hardware: HardwareRuntime | None = None) -> QualityAnalysisJobs:
    directory = root / 'quality-analysis'
    runner = QualityProcessRunner()
    quality_ffmpeg, quality_ffprobe = quality_encoder_paths(settings)
    measurement = QualityMeasurement(ffmpeg=quality_ffmpeg, ffprobe=quality_ffprobe, runner=runner,
                                     hardware_failed=None if hardware is None else hardware.failed)
    encoder = QualityEncoderIdentity(ffmpeg=lambda: quality_ffmpeg, runner=runner, directory=directory,
        policy=lambda: EncoderSettings(preset=settings.transcode_preset, threads=settings.transcode_threads,
                                        segment_seconds=min(6, settings.transcode_segment_seconds)))
    # Both Web and Worker assemble before serving requests. Verify only the
    # encoder binary/version here, never media. A restarted Web can then read
    # Worker recipes with stat-only lookup rather than probing on first click.
    try:
        encoder.prime(ContextExternalExecution())
    except (OSError, ValueError, RuntimeError) as error:
        LOG.info('measured quality unavailable at startup (%s: %s)',
                 type(error).__name__, str(error).replace('\n', ' ')[:240])
    def current_settings() -> EncoderSettings:
        return replace(encoder.settings(), decode=DecodePlan() if hardware is None else hardware.plan())

    def current_reference(source: SourceIdentity) -> str:
        return replace(measurement.policy, decode=current_settings().decode).reference(source)

    software_index = QualityRecipeIndex(cache=cache, settings=encoder.settings,
        reference=MeasurementPolicy().reference, stat_file=sources.files.stat)
    index = QualityRecipeIndex(cache=cache, settings=current_settings,
        reference=current_reference, stat_file=sources.files.stat,
        current_decode=None if hardware is None else lambda source: hardware.plan(source.fingerprint))
    analyzer = QualityAnalysisService(
        cache=cache, measurement=measurement, runner=runner, directory=directory,
        settings=current_settings,
        reference=current_reference, playback_active=activity.active, require_verified_runtime=True,
        recipe_index=index)

    def select_source(target: QualityTarget) -> tuple[QualityTarget, Path]:
        selected = sources.background_video_payload(
            target.bangumi_id, target.episode, target.file_index, target.episode_kind, target.source_version,
        )["file"]
        path = sources.ensure_media_file_path(Path(selected["path"]))
        version = media_version_token(selected["_stream_version"])
        return replace(target, file_index=selected["index"], source_version=version), path

    def resolve(target: QualityTarget) -> Path:
        return select_source(target)[1]

    preparation = QualityRequestPreparation(resolve=resolve, runner=runner,
                                            ffprobe=lambda: quality_ffprobe, directory=directory)
    def prepare(target: QualityTarget, execution: ExecutionControl) -> AnalysisRequest:
        encoder.prime(execution)
        measurement.ffmpeg = quality_ffmpeg
        return preparation.prepare(target, execution)
    return QualityAnalysisJobs(jobs=jobs, analyzer=analyzer, prepare=prepare, resolve=resolve,
                               schedule_source=select_source, software_read_path=software_index.read,
                               measurement_available=lambda: encoder.capable)
