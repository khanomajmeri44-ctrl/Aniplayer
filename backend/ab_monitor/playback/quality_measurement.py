"""Bounded, sampled XPSNR measurements of actual audio/video HLS delivery.

This is an off-click-path building block. It does not schedule work, publish
recipes, or turn sampled XPSNR into a claim about whole-title perception.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from ..capabilities.external import ExecutionControl
from .adaptive_encoding import video_encoding_options
from .hardware_errors import HardwareDecodeError, hardware_failure
from .hardware_policy import DecodePlan
from .quality_envelope import MeasuredRendition
from .quality_ladder import (
    MAX_LADDER_LOSS_DB,
    MAX_LADDER_POINTS,
    LadderPoint,
    LadderQualityLossError,
    select_finalists,
    select_ladder_audit,
)
from .quality_probe import parse_xpsnr as parse_xpsnr
from .quality_process import QualityProcessRunner
from .quality_recipes import EncoderSettings, QualityRecipe, RenditionEncoding, SourceIdentity, V2QualityRecipe


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def aggregate_quality(scores: list[tuple[float, int]]) -> float:
    if not scores or any(not math.isfinite(score) or score <= 0 or type(frames) is not int or frames <= 0
                         for score, frames in scores):
        raise ValueError('invalid measured quality samples')
    # Average normalized distortion, weighted by actual compared frames, then
    # convert back to dB. Averaging dB would overvalue one easy/static clip.
    distortion = math.fsum(10 ** (-score / 10) * frames for score, frames in scores) / sum(n for _, n in scores)
    if distortion <= 0:
        raise ValueError('unrepresentable measured distortion')
    return -10 * math.log10(distortion)


@dataclass(frozen=True, slots=True)
class Delivery:
    bytes: int
    segment_bytes: int
    duration: float
    digest: str

    @property
    def kbps(self) -> float:
        return self.bytes * 8 / self.duration / 1000


def hls_delivery(playlist: Path) -> Delivery:
    payload = playlist.read_bytes()
    if playlist.is_symlink() or not 0 < len(payload) <= 64 * 1024:
        raise ValueError('invalid owned delivery playlist')
    lines = payload.decode('utf-8').splitlines()
    if not lines or lines[0] != '#EXTM3U' or lines[-1] != '#EXT-X-ENDLIST':
        raise ValueError('partial HLS delivery')
    total, segment_bytes, duration = len(payload), 0, 0.0
    digest = hashlib.sha256(payload)
    pending: float | None = None
    seen: set[str] = set()
    for line in lines[1:]:
        if line.startswith('#EXTINF:'):
            if pending is not None:
                raise ValueError('missing HLS segment')
            pending = float(line.split(':', 1)[1].rstrip(','))
            if not math.isfinite(pending) or not 0 < pending <= 6:
                raise ValueError('invalid HLS segment duration')
        elif line and not line.startswith('#'):
            if pending is None or not re.fullmatch(r'[A-Za-z0-9_-]+\.ts', line) or line in seen:
                raise ValueError('unowned or ambiguous HLS segment')
            seen.add(line)
            path = playlist.parent / line
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 128 * 1024 * 1024:
                raise ValueError('invalid owned HLS segment')
            size = 0
            with path.open('rb') as stream:
                while chunk := stream.read(64 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
            total += size
            segment_bytes += size
            duration += pending
            pending = None
    if pending is not None or not seen or len(seen) > 6 or duration <= 0:
        raise ValueError('missing or unbounded HLS delivery')
    return Delivery(total, segment_bytes, duration, digest.hexdigest())


@dataclass(frozen=True, slots=True)
class MeasurementPolicy:
    """Versioned common basis; changing any rule invalidates prior recipes."""

    decode: DecodePlan = field(default_factory=DecodePlan)

    def __post_init__(self) -> None:
        if not isinstance(self.decode, DecodePlan):
            raise ValueError('unvalidated measurement decode policy')

    def coverage(self, source: SourceIdentity) -> tuple[tuple[float, float], ...]:
        fps = Fraction(source.fps)
        if source.width > 3840 or source.height > 2160 or fps > 60 or source.bit_depth > 12:
            raise ValueError('source exceeds background analysis budget')
        frames = min(int(3 * fps), int(source.duration * fps / 3))
        if frames < 1:
            raise ValueError('source too short for three measured clips')
        length = float(frames / fps)
        available = source.duration - length
        ratios = (0.1, 0.5, 0.85) if source.duration >= 30 else (0.0, 0.5, 1.0)
        coverage = tuple((float(int(available * ratio * fps) / fps), length) for ratio in ratios)
        if any(coverage[i][0] + length > coverage[i + 1][0] + 1e-9 for i in range(2)):
            raise ValueError('source too short for nonoverlapping coverage')
        return coverage

    def reference(self, source: SourceIdentity) -> str:
        value = {'schema': 'xpsnr-7.1.5-common420-depth-fps-error-mean-v1',
                 'source': asdict(source), 'coverage': self.coverage(source),
                 'scale': 'bicubic', 'metric': 'luma', 'rate': 'complete-aac-ts-playlist-bytes-v1'}
        if self.decode.backend != 'software':
            value['decode'] = self.decode.fingerprint
        return source.fingerprint + ':' + _digest(json.dumps(value, sort_keys=True).encode())


# Derived from the largest accepted request: 12 renditions x 3 clips with a
# per-clip folder, playlist, up to 6 TS segments and 2 logs, plus 3 references
# and bounded common evidence/logs. The previous 160 cap cut a legal ten-tier
# full-grid fallback at 26/30 clips.
MAX_TEMPORARY_ENTRIES = 12 * 3 * 10 + 3 * 2 + 16
MAX_TEMPORARY_BYTES = 512 * 1024 * 1024
# Only one lossless reference is live. Leave headroom for FFmpeg's buffered
# packets, output segments and the remaining private measurement logs.
REFERENCE_HEADROOM = 128 * 1024 * 1024


def _output_bytes(directory: Path) -> int:
    paths = list(directory.rglob('*'))
    if len(paths) > MAX_TEMPORARY_ENTRIES or any(path.is_symlink() for path in paths):
        raise ValueError('quality analysis temporary output budget exceeded')
    return sum(path.stat().st_size for path in paths if path.is_file())


class _BudgetExecution:
    def __init__(self, execution: ExecutionControl, directory: Path) -> None:
        self.execution, self.directory = execution, directory

    def checkpoint(self) -> None:
        self.execution.checkpoint()
        if _output_bytes(self.directory) > MAX_TEMPORARY_BYTES:
            raise ValueError('quality analysis temporary output budget exceeded')

    def wait(self, seconds: float) -> None:
        self.checkpoint()
        self.execution.wait(seconds)

    def commit(self, callback):  # type: ignore[no-untyped-def]
        self.checkpoint()
        self.execution.commit(callback)


class QualityMeasurement:
    def __init__(self, *, ffmpeg: str, ffprobe: str, runner: QualityProcessRunner,
                 policy: MeasurementPolicy | None = None,
                 hardware_failed: Callable[[DecodePlan, str, str], None] | None = None,
                 max_ladder_loss_db: float = MAX_LADDER_LOSS_DB) -> None:
        if (not isinstance(max_ladder_loss_db, (int, float))
                or not math.isfinite(max_ladder_loss_db) or max_ladder_loss_db <= 0):
            raise ValueError('invalid ladder loss limit')
        self.ffmpeg, self.ffprobe, self.runner = ffmpeg, ffprobe, runner
        self.policy = policy or MeasurementPolicy()
        self.hardware_failed = hardware_failed
        self.max_ladder_loss_db = float(max_ladder_loss_db)

    def _run(self, args: list[str], *, directory: Path, execution: ExecutionControl,
             name: str, hashes: list[str], decode: DecodePlan | None = None,
             capability: str = '', stdout_only: bool = False) -> bytes:
        if decode is None:
            result = self.runner.run(args, cwd=directory, execution=execution, timeout=120)
        else:
            result = self.runner.run(args, cwd=directory, execution=execution, timeout=120, decode=decode)
        log = result.stdout + b'\n' + result.stderr
        (directory / (name + '.log')).write_bytes(log)
        hashes.append(_digest(log))
        reason = hardware_failure(log.decode('utf-8', errors='replace')) if decode is not None else None
        if reason is not None and decode is not None:
            if self.hardware_failed is not None:
                self.hardware_failed(decode, reason, capability)
            raise HardwareDecodeError(reason)
        if result.returncode:
            raise ValueError('quality measurement process failed: ' + name)
        return result.stdout if stdout_only else log

    @contextmanager
    def _reference(self, path: Path, source: SourceIdentity, settings: EncoderSettings,
                   position: float, duration: float, pixel: str, index: int,
                   directory: Path, control: ExecutionControl, hashes: list[str]) -> Iterator[Path | None]:
        """Reuse one exact FFV1 clip across renditions, or decode the same window directly.

        FFmpeg -fs can return success with a complete audio stream and a short
        video stream. Discard a capped file before any candidate can consume it.
        Logs stay in the evidence directory. No media survives the window.
        """
        control.checkpoint()
        limit = MAX_TEMPORARY_BYTES - REFERENCE_HEADROOM - _output_bytes(directory)
        if limit > 0:
            with TemporaryDirectory(prefix='sample-', dir=directory) as sample:
                reference = Path(sample) / f'ref-{index}.mkv'
                self._run([
                    self.ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-threads', str(settings.threads),
                    '-ss', str(position), '-i', str(path), '-t', str(duration), '-map', '0:v:0',
                    *(['-map', '0:a:0', '-c:a', 'pcm_s16le'] if source.has_audio else ['-an']), '-sn', '-dn',
                    '-vf', f'setpts=PTS-STARTPTS,fps={source.fps}', '-filter_threads', '1',
                    '-c:v', 'ffv1', '-threads', str(settings.threads), '-pix_fmt', pixel,
                    '-fs', str(limit), str(reference)],
                    directory=directory, execution=control, name=f'ref-{index}', hashes=hashes)
                control.checkpoint()
                if reference.is_symlink() or not reference.is_file() or not reference.stat().st_size:
                    raise ValueError('invalid lossless measurement reference')
                if reference.stat().st_size < limit:
                    yield reference
                    return
        control.checkpoint()
        yield None

    def _measure_encoding(self, path: Path, source: SourceIdentity, settings: EncoderSettings,
                          encoding: RenditionEncoding, *, reference: Path | None, frames: int, position: float,
                          duration: float, directory: Path, control: ExecutionControl, hashes: list[str],
                          decoder_args: tuple[str, ...], accelerated: bool, index: int,
                          label: str) -> tuple[float, Delivery, dict[str, object]]:
        output = directory / label
        output.mkdir()
        playlist = output / 'index.m3u8'
        # Hardware evidence must decode the original compressed source; CUDA
        # cannot validate playback by decoding our FFV1 reference.
        direct = reference is None
        pixel = 'yuv420p' if source.bit_depth == 8 else f'yuv420p{source.bit_depth}le'
        inputs = (['-ss', str(position), *decoder_args, '-i', str(path), '-t', str(duration)]
                  if accelerated or direct else ['-i', str(reference)])
        normalize = f'setpts=PTS-STARTPTS,fps={source.fps},' if accelerated or direct else ''
        audio_filter: list[str] = []
        if direct and not accelerated:
            # Preserve the lossless reference's common 4:2:0 depth and PCM input.
            normalize += f'format={pixel},'
            if source.has_audio:
                audio_filter = ['-af', 'aformat=sample_fmts=s16']
        self._run([self.ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-threads', str(settings.threads),
                   *inputs, '-map', '0:v:0',
                   *(['-map', '0:a:0', '-c:a', 'aac', '-b:a', f'{settings.audio_kbps}k', '-ac', '2']
                     if source.has_audio else ['-an']), '-sn', '-dn',
                   *audio_filter, '-vf', normalize + f'scale=-2:{encoding.height}:flags=bicubic', '-filter_threads', '1',
                   *video_encoding_options(settings, source, encoding),
                   '-f', 'hls', '-hls_time', str(settings.segment_seconds), '-hls_list_size', '0',
                   '-hls_segment_filename', str(output / 'v-%03d.ts'), str(playlist)],
                  directory=directory, execution=control, name=label + '-encode', hashes=hashes,
                  decode=settings.decode if accelerated else None, capability=source.fingerprint)
        delivery = hls_delivery(playlist)
        if abs(delivery.duration - duration) > 1 / float(Fraction(source.fps)) + 0.05:
            raise ValueError('truncated measured delivery duration')
        # The metric always uses CPU-decoded reference pixels, even for a
        # hardware candidate. Do not pad a short source or loop its last frame.
        ref_args = ['-ss', str(position), '-i', str(path)] if direct else ['-i', str(reference)]
        stop = f',trim=end_frame={frames}' if direct else ''
        graph = (f'[0:v]scale={source.width}:{source.height}:flags=bicubic,format={pixel},'
                 f'setpts=PTS-STARTPTS,fps={source.fps}[dist];'
                 f'[1:v]format={pixel},setpts=PTS-STARTPTS,fps={source.fps}{stop}[ref];'
                 '[dist][ref]xpsnr=shortest=1')
        log = self._run([self.ffmpeg, '-hide_banner', '-nostdin', '-threads', str(settings.threads),
                         '-i', str(playlist), '-threads', str(settings.threads), *ref_args,
                         '-filter_complex_threads', '1', '-lavfi', graph, '-an', '-progress', 'pipe:1',
                         '-nostats', '-f', 'null', '-'], directory=directory, execution=control,
                        name=label + '-metric', hashes=hashes)
        compared = re.findall(rb'(?:^|\n)frame=(\d+)', log)
        if not compared or int(compared[-1]) != frames:
            raise ValueError('incomplete measured frame coverage')
        score = parse_xpsnr(log)
        hashes.append(delivery.digest)
        clip = {'id': encoding.id, 'position': position, 'frames': frames,
                'reference_input': 'source' if direct else 'lossless',
                'quality': score, 'has_audio': source.has_audio, 'delivery_bytes': delivery.bytes,
                'segment_bytes': delivery.segment_bytes, 'delivery_duration': delivery.duration,
                'delivery_kbps': delivery.kbps, 'delivery_sha256': delivery.digest}
        return score, delivery, clip

    def measure(self, path: Path, source: SourceIdentity, settings: EncoderSettings,
                encodings: tuple[RenditionEncoding, ...], *, directory: Path,
                execution: ExecutionControl) -> QualityRecipe:
        if (not directory.is_absolute() or not directory.is_dir() or directory.is_symlink()
                or any(directory.iterdir()) or not path.is_absolute() or not encodings or len(encodings) > 12
                or len({row.id for row in encodings}) != len(encodings)):
            raise ValueError('invalid owned measurement request')
        floor, ceiling = 1, min(source.height, 1080)
        if any(not floor <= row.height <= ceiling for row in encodings):
            raise ValueError('encoding exceeds automatic source bounds')
        policy = replace(self.policy, decode=settings.decode)
        coverage = policy.coverage(source)
        fps = Fraction(source.fps)
        pixel = 'yuv420p' if source.bit_depth == 8 else f'yuv420p{source.bit_depth}le'
        hashes: list[str] = []
        control = _BudgetExecution(execution, directory)
        version = self._run([self.ffmpeg, '-version'], directory=directory, execution=control,
                            name='version', hashes=hashes)
        if not version.startswith(b'ffmpeg version 7.1.5'):
            raise ValueError('unsupported XPSNR runtime version')
        decoder_args: tuple[str, ...] = ()
        accelerated = settings.decode.backend != 'software'
        if accelerated:
            # SourceIdentity already pins the authorized source bytes/metadata.
            # Inspect the codec once off-click; keep CPU record shapes intact.
            codec_log = self._run([self.ffprobe, '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=codec_name', '-of', 'json', str(path)],
                directory=directory, execution=control, name='decoder-source', hashes=hashes, stdout_only=True)
            try:
                codec = json.loads(codec_log)['streams'][0]['codec_name']
                decoder_args = settings.decode.decoder_args(codec)
            except (ValueError, KeyError, IndexError, TypeError) as error:
                if self.hardware_failed is not None:
                    self.hardware_failed(settings.decode, 'unsupported_format', source.fingerprint)
                raise HardwareDecodeError('unsupported_format') from error
        coarse_index = len(coverage) // 2
        coarse_position, coarse_duration = coverage[coarse_index]
        coarse_frames = round(coarse_duration * float(fps))
        coarse_scores: dict[str, float] = {}
        coarse_deliveries: dict[str, Delivery] = {}
        coarse_clips: dict[str, dict[str, object]] = {}
        with self._reference(path, source, settings, coarse_position, coarse_duration,
                             pixel, coarse_index, directory, control, hashes) as coarse_reference:
            for encoding in encodings:
                score, delivery, clip = self._measure_encoding(path, source, settings, encoding,
                    reference=coarse_reference, frames=coarse_frames, position=coarse_position,
                    duration=coarse_duration, directory=directory, control=control, hashes=hashes,
                    decoder_args=decoder_args, accelerated=accelerated, index=coarse_index,
                    label=f'clip-{coarse_index}-{encoding.id}')
                coarse_scores[encoding.id] = score
                coarse_deliveries[encoding.id] = delivery
                coarse_clips[encoding.id] = clip
        coarse_points = tuple(
            LadderPoint(row.id, row.height, coarse_deliveries[row.id].kbps, coarse_scores[row.id])
            for row in encodings)
        finalist = select_finalists(encodings, coarse_points, max_points=6,
                                    max_loss_db=self.max_ladder_loss_db,
                                    max_total_points=min(len(encodings), MAX_LADDER_POINTS))
        finalist_ids = set(finalist.ids)
        finalists = tuple(row for row in encodings if row.id in finalist_ids)
        if not finalists:
            raise ValueError('coarse measurement selected no finalist')
        clips: list[dict[str, object]] = []
        scores: dict[str, list[tuple[float, int]]] = {row.id: [] for row in finalists}
        deliveries: dict[str, list[Delivery]] = {row.id: [] for row in finalists}
        for index, (position, duration) in enumerate(coverage):
            control.checkpoint()
            frames = round(duration * float(fps))
            if index == coarse_index:
                for encoding in finalists:
                    scores[encoding.id].append((coarse_scores[encoding.id], coarse_frames))
                    deliveries[encoding.id].append(coarse_deliveries[encoding.id])
                    clips.append(coarse_clips[encoding.id])
                continue
            with self._reference(path, source, settings, position, duration, pixel, index,
                                 directory, control, hashes) as reference:
                for encoding in finalists:
                    score, delivery, clip = self._measure_encoding(path, source, settings, encoding,
                        reference=reference, frames=frames, position=position, duration=duration,
                        directory=directory, control=control, hashes=hashes, decoder_args=decoder_args,
                        accelerated=accelerated, index=index, label=f'clip-{index}-{encoding.id}')
                    scores[encoding.id].append((score, frames))
                    deliveries[encoding.id].append(delivery)
                    clips.append(clip)
        candidates = tuple(MeasuredRendition(
            id=row.id, height=row.height,
            measured_kbps=sum(d.bytes for d in deliveries[row.id]) * 8 / sum(d.duration for d in deliveries[row.id]) / 1000,
            quality=aggregate_quality(scores[row.id]), metric='xpsnr-luma-7.1.5',
            reference=policy.reference(source), encoding=settings.fingerprint, coverage=coverage) for row in finalists)
        control.checkpoint()
        ladder_selection = select_ladder_audit(
            tuple(LadderPoint(row.id, row.height, row.measured_kbps, row.quality) for row in candidates),
            max_points=6, max_loss_db=self.max_ladder_loss_db,
            max_total_points=min(len(candidates), MAX_LADDER_POINTS))
        if not ladder_selection.within_limit:
            raise LadderQualityLossError(
                f'measured ladder loss {ladder_selection.max_loss_db:.3f} dB exceeds '
                f'{self.max_ladder_loss_db:.3f} dB')
        grid_basis = 'full-grid' if len(finalists) == len(encodings) else 'coarse-pruned'
        evidence = {'complete': True, 'source': asdict(source), 'settings': settings.to_record(),
                    'reference': policy.reference(source), 'coverage': coverage, 'clips': clips,
                    'selection': {'candidates': len(encodings), 'finalists': [row.id for row in finalists],
                                  'finalist_basis': finalist.basis},
                    'ladder_audit': {
                        'limit_db': self.max_ladder_loss_db, 'final': ladder_selection.to_record(),
                        'finalist': finalist.to_record(), 'grid_basis': grid_basis,
                        'unmeasured_candidates': len(encodings) - len(finalists),
                        'claim': ('full-candidate-grid-three-clip' if grid_basis == 'full-grid'
                                  else 'measured-finalists-three-clip-only')},
                    'limits': 'coarse middle clip + three sampled clips for finalists; no network overhead or whole-title acceptance'}
        payload = json.dumps(evidence, sort_keys=True, allow_nan=False).encode()
        (directory / 'evidence.json').write_bytes(payload)
        hashes.append(_digest(payload))
        return V2QualityRecipe(source, settings, policy.reference(source), candidates, finalists,
                               tuple(hashes), ladder_selection.ids)
