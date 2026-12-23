"""Shared measured-encode policy and aligned HLS command construction."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .hardware_policy import DecodePlan
from .quality_recipes import EncoderSettings, QualityRecipe, RenditionEncoding, SourceIdentity


@dataclass(frozen=True, slots=True)
class PreparedVideoGraph:
    """Internal subtitle preparation result; output is a filter label, not a path."""
    graph: str
    output: str

    def __post_init__(self) -> None:
        if not self.graph or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', self.output):
            raise ValueError('invalid prepared video graph')


def adaptive_tiers(recipe: QualityRecipe, source: SourceIdentity) -> tuple[RenditionEncoding, ...]:
    if recipe.source != source:
        raise ValueError('adaptive recipe source changed')
    if recipe.settings.runtime_build == 'unverified' or Fraction(source.fps) > 60:
        raise ValueError('adaptive encoder is unverified or outside measured limits')
    eligible = {point.id for point in recipe.frontier}
    # Stable rendition identity, not height, identifies same-resolution rates.
    return tuple(sorted((row for row in recipe.encodings if row.id in eligible), key=lambda row: row.id))


def video_encoding_options(settings: EncoderSettings, source: SourceIdentity,
                           encoding: RenditionEncoding, *, index: int | None = None) -> list[str]:
    suffix = 'v' if index is None else f'v:{index}'
    gop = str(math.ceil(Fraction(source.fps) * settings.segment_seconds))
    values = [('c', 'libx264'), ('preset', settings.preset), ('tune', 'zerolatency'),
              ('threads', str(settings.threads)), ('pix_fmt', 'yuv420p'), ('profile', 'main'),
              ('b', f'{encoding.video_kbps}k'), ('maxrate', f'{int(encoding.video_kbps * 1.25)}k'),
              ('bufsize', f'{int(encoding.video_kbps * 2.5)}k'), ('g', gop), ('keyint_min', gop),
              ('sc_threshold', '0'), ('forced-idr', '1'), ('flags', '+cgop'),
              ('force_key_frames', f'expr:gte(t,n_forced*{settings.segment_seconds})')]
    # Let libx264 signal the level required by actual dimensions/frame rate.
    # Hardcoding4.1 incorrectly labels1080p60 and wide HD streams.
    return [value for option, setting in values for value in ('-' + option + ':' + suffix, setting)]


def aligned_variant_command(ffmpeg: str, path: Path, directory: Path, recipe: QualityRecipe, *,
                            source: SourceIdentity, start_time: float = 0,
                            video_graph: PreparedVideoGraph | None = None,
                            decode: DecodePlan | None = None, decoder_codec: str = '') -> list[str]:
    decode = recipe.settings.decode if decode is None else decode
    if not isinstance(decode, DecodePlan) or decode != recipe.settings.decode:
        raise ValueError('adaptive decode plan differs from measured policy')
    tiers = adaptive_tiers(recipe, source)
    if (not path.is_absolute() or not directory.is_absolute() or not tiers
            or not math.isfinite(start_time) or not 0 <= start_time < source.duration):
        raise ValueError('invalid adaptive input or timeline')
    settings = recipe.settings
    graph = [] if video_graph is None else [video_graph.graph]
    label = '0:v:0' if video_graph is None else video_graph.output
    graph.append(f'[{label}]setpts=PTS-STARTPTS,fps={source.fps},split={len(tiers)}'
                 + ''.join(f'[rd_split_{i}]' for i in range(len(tiers))))
    for i, tier in enumerate(tiers):
        graph.append(f'[rd_split_{i}]scale=-2:{tier.height}:flags=bicubic[rd_video_{i}]')
    maps, codecs, variants = [], [], []
    for i, tier in enumerate(tiers):
        maps += ['-map', f'[rd_video_{i}]']
        codecs += video_encoding_options(settings, source, tier, index=i)
        if source.has_audio:
            maps += ['-map', '0:a:0']
            codecs += [
                f'-c:a:{i}', 'aac', f'-b:a:{i}', f'{settings.audio_kbps}k', f'-ac:a:{i}', '2',
                f'-filter:a:{i}', 'aresample=async=1:first_pts=0',
            ]
        variants.append(f'v:{i}' + (f',a:{i}' if source.has_audio else '') + f',name:{tier.id}')
    return [ffmpeg, '-hide_banner', '-nostdin', '-y', '-threads', str(settings.threads),
            *(['-ss', f'{start_time:.3f}'] if start_time else []), *decode.decoder_args(decoder_codec), '-i', str(path),
            '-filter_complex_threads', '1', '-filter_complex', ';'.join(graph),
            *maps, '-sn', '-dn', *codecs, '-max_muxing_queue_size', '2048',
            '-avoid_negative_ts', 'make_zero', '-f', 'hls', '-hls_time', str(settings.segment_seconds),
            '-hls_list_size', '0', '-hls_playlist_type', 'event',
            '-hls_flags', 'independent_segments+temp_file', '-var_stream_map', ' '.join(variants),
            '-master_pl_name', 'index.m3u8', '-hls_segment_filename', str(directory / 'seg_%v_%05d.ts'),
            str(directory / 'stream_%v.m3u8')]
