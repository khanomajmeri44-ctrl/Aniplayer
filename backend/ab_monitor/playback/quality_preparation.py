"""Authorized background source inspection; never infer missing FPS/depth."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from ..capabilities.external import ExecutionControl
from ..file_identity import media_file_version
from .files import GuardedMediaFiles, media_version_token
from .ports import MediaFiles
from .quality_analysis import AnalysisRequest
from .quality_jobs import QualityTarget
from .quality_ladder import measurement_candidates
from .quality_measurement import MeasurementPolicy
from .quality_process import QualityProcessRunner
from .quality_recipes import SourceIdentity


def _depth(pixel: str, raw: str) -> int:
    eight = {'yuv420p', 'yuv422p', 'yuv444p', 'yuvj420p', 'yuvj422p', 'yuvj444p',
             'nv12', 'nv21', 'rgb24', 'bgr24', 'gray'}
    match = re.fullmatch(r'(?:yuv\d+p|gbrp|gray)(9|10|12|14|16)(?:le|be)', pixel)
    value = 8 if pixel in eight else int(match[1]) if match else 10 if pixel in {'p010le', 'p010be'} else None
    if value is None or (raw not in {'', '0', 'N/A'} and raw != str(value)):
        raise ValueError('unknown or inconsistent source bit depth')
    return value


def _fps(average: str, nominal: str) -> str:
    for candidate in (average, nominal):
        try:
            value = Fraction(candidate)
            if Fraction(1, 10) <= value <= 60:
                return f'{value.numerator}/{value.denominator}'
        except (ValueError, ZeroDivisionError):
            continue
    raise ValueError('missing measured source frame rate')


class QualityRequestPreparation:
    def __init__(self, *, resolve: Callable[[QualityTarget], Path], runner: QualityProcessRunner,
                 ffprobe: Callable[[], str], directory: Path, files: MediaFiles | None = None) -> None:
        self.resolve, self.runner, self.ffprobe, self.directory = resolve, runner, ffprobe, directory
        self.files = files if files is not None else GuardedMediaFiles()

    def prepare(self, target: QualityTarget, execution: ExecutionControl) -> AnalysisRequest:
        execution.checkpoint()
        path = self.resolve(target)
        before = self.files.stat(path)
        if target.source_version is not None and target.source_version != media_version_token(media_file_version(before)):
            raise InterruptedError("quality analysis source changed before probe")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='probe-', dir=self.directory) as owned:
            result = self.runner.run([
                self.ffprobe(), '-v', 'error', '-show_entries',
                'format=duration:stream=codec_type,width,height,pix_fmt,bits_per_raw_sample,avg_frame_rate,r_frame_rate',
                '-of', 'json', str(path)], cwd=Path(owned), execution=execution, timeout=30)
        execution.checkpoint()
        after = self.files.stat(path)
        if any(getattr(before, name) != getattr(after, name)
               for name in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')):
            raise InterruptedError('quality analysis source changed during probe')
        # At loglevel error, FFprobe can still exit successfully and return
        # plausible metadata after demux/decode failures. Do not publish a
        # measurement for such a source or relay its private diagnostics.
        if result.returncode or result.stderr.strip():
            raise ValueError("媒体探测发现错误，已跳过此文件的画质分析")
        data = json.loads(result.stdout)
        streams = data['streams']
        video = next((row for row in streams if row.get('codec_type') == 'video'), None)
        if not isinstance(video, dict):
            raise ValueError('missing measured video stream')
        width, height = video.get('width'), video.get('height')
        if not isinstance(width, int) or not isinstance(height, int):
            raise ValueError('missing measured video dimensions')
        source = SourceIdentity.capture(
            path, width=width, height=height, duration=float(data['format']['duration']),
            fps=_fps(str(video.get('avg_frame_rate', '')), str(video.get('r_frame_rate', ''))),
            bit_depth=_depth(str(video.get('pix_fmt', '')), str(video.get('bits_per_raw_sample', ''))),
            has_audio=any(row.get('codec_type') == 'audio' for row in streams), stat_file=lambda _path: after)
        MeasurementPolicy().coverage(source)
        if source.height < 2 or source.width < 2:
            raise ValueError('source too small for measured encoding')
        return AnalysisRequest(path, source, measurement_candidates(source.height),
                               stat_file=self.files.stat)
