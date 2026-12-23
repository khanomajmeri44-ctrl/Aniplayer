"""Lossless browser HLS packaging; no scale, seek preroll, or subtitle burn."""
from pathlib import Path
from typing import Any

ORIGINAL_HLS_POLICY = 'original-hls-v2-key-headers'


def wants_original_hls(payload: dict[str, Any], metadata: dict[str, Any], *, audio_codec: str | None = None) -> bool:
    packaging = payload.get('packaging')
    if not packaging:
        return False
    if packaging != 'original-hls':
        raise ValueError('unsupported original packaging')
    height = int(metadata.get('height') or 0)
    if (metadata.get('codec_name') != 'h264' or metadata.get('pix_fmt') != 'yuv420p'
            or (metadata.get('audio_codec') if audio_codec is None else audio_codec) != 'aac' or height <= 0):
        raise ValueError('original HLS requires supported H264 8-bit and AAC streams')
    if payload.get('profile_id') or payload.get('subtitle_id') or payload.get('subtitle'):
        raise ValueError('original HLS cannot transform quality or burn subtitles')
    if payload.get('subtitle_stream') not in (None, '', 'none', 'off'):
        raise ValueError('original HLS cannot burn subtitle streams')
    requested_height = payload.get('quality_height') or payload.get('height') or payload.get('quality')
    if requested_height and int(requested_height) != height:
        raise ValueError('original HLS cannot change source height')
    return True


def original_hls_command(executable: str, source: Path, directory: Path, segment_seconds: int,
                         *, audio_map: str = '0:a:0') -> list[str]:
    # Start at source zero: input seeking with stream copy retains an earlier
    # keyframe and would mislabel that frame with the requested source offset.
    # The existing HLS consumer seeks within this complete source timeline.
    return [executable, '-hide_banner', '-nostdin', '-y', '-i', str(source),
            '-map', '0:v:0', '-map', audio_map, '-sn', '-dn', '-c:v', 'copy', '-c:a', 'copy',
            # Open-GOP key packets need the source SPS/PPS even when the
            # automatic Annex-B conversion only repeats them at IDR packets.
            '-bsf:v', 'h264_mp4toannexb,dump_extra=freq=keyframe',
            '-max_muxing_queue_size', '2048', '-avoid_negative_ts', 'make_zero',
            '-f', 'hls', '-hls_time', str(segment_seconds), '-hls_list_size', '0',
            # Stream copy preserves the source GOP structure; open GOPs are
            # not independently decodable closed GOPs merely by adding headers.
            '-hls_playlist_type', 'event', '-hls_flags', 'temp_file',
            '-hls_segment_filename', str(directory/'seg_%05d.ts'), str(directory/'index.m3u8')]
