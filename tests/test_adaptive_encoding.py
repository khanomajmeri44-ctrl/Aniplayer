"""Real HLS alignment/encode contract; fixture scores are not measurements."""
import hashlib
import json
import shutil
import subprocess
from dataclasses import replace

import pytest
from ab_monitor.playback.adaptive_encoding import PreparedVideoGraph, adaptive_tiers, aligned_variant_command
from ab_monitor.playback.quality_envelope import MeasuredRendition
from ab_monitor.playback.quality_recipes import EncoderSettings, QualityRecipe, RenditionEncoding, SourceIdentity


def fixture_recipe(path, *, has_audio=False):
    source = SourceIdentity.capture(path, width=1920, height=1080, duration=3,
                                   fps='60/1', bit_depth=8, has_audio=has_audio)
    settings = EncoderSettings(preset='ultrafast', threads=1, segment_seconds=1, runtime_build='f' * 64)
    reference = source.fingerprint + ':' + hashlib.sha256(b'controlled sample basis').hexdigest()
    points = [('hd_low', 1080, 900, 41), ('hd_high', 1080, 1500, 42), ('small_best', 720, 1800, 43)]
    rows = tuple(MeasuredRendition(name, height, float(rate), float(score), 'xpsnr-luma-7.1.5',
                                  reference, settings.fingerprint, ((0.0, 1.0),))
                 for name, height, rate, score in points)
    return QualityRecipe(source, settings, reference, rows,
        tuple(RenditionEncoding(name, height, rate) for name, height, rate, _ in points), ('a' * 64,))


def test_frontier_preserves_distinct_rates_at_same_height_and_lower_resolution_winner(tmp_path):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity fixture')
    row = fixture_recipe(path)
    tiers = adaptive_tiers(row, row.source)
    assert {tier.id for tier in tiers} == {'hd_low', 'hd_high', 'small_best'}
    assert len([tier for tier in tiers if tier.height == 1080]) == 2
    dominated = replace(row.candidates[0], measured_kbps=1900.0, quality=40.0)
    changed = replace(row, candidates=(dominated, *row.candidates[1:]))
    assert {tier.id for tier in adaptive_tiers(changed, changed.source)} == {'hd_high', 'small_best'}
    with pytest.raises(ValueError, match='source'):
        adaptive_tiers(row, replace(row.source, fingerprint='b' * 64))


@pytest.mark.parametrize('has_audio', [False, True])
def test_real_60fps_hls_has_unique_renditions_aligned_idr_and_correct_audio(tmp_path, has_audio):
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        pytest.skip('actual FFmpeg required for aligned HLS evidence')
    version = subprocess.run([ffmpeg, '-version'], capture_output=True, check=True).stdout
    if not version.startswith(b'ffmpeg version 7.1.5'):
        pytest.skip('production FFmpeg7.1.5 required')
    source = tmp_path / 'source.mkv'
    args = [ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            'color=black:size=1920x1080:rate=60:duration=3']
    if has_audio:
        args += ['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=3']
    args += ['-c:v', 'libx264', '-preset', 'ultrafast', '-threads', '1', '-pix_fmt', 'yuv420p']
    if has_audio:
        args += ['-c:a', 'flac']
    subprocess.run([*args, str(source)], check=True, capture_output=True, timeout=30)
    row = fixture_recipe(source, has_audio=has_audio)
    output = tmp_path / 'owned'
    output.mkdir()
    command = aligned_variant_command(ffmpeg, source, output, row, source=row.source)
    subprocess.run(command, capture_output=True, check=True, timeout=45)
    master = (output / 'index.m3u8').read_text()
    assert all('stream_' + name + '.m3u8' in master for name in ('hd_low', 'hd_high', 'small_best'))
    timelines = []
    for name in ('hd_low', 'hd_high', 'small_best'):
        playlist = output / ('stream_' + name + '.m3u8')
        assert '#EXT-X-ENDLIST' in playlist.read_text()
        probed = subprocess.run([ffprobe, '-v', 'error', '-show_streams', '-show_frames',
            '-show_entries', 'frame=media_type,key_frame,best_effort_timestamp_time:stream=codec_type,width,height,level,r_frame_rate',
            '-of', 'json', str(playlist)], capture_output=True, check=True, timeout=15)
        data = json.loads(probed.stdout)
        video = next(s for s in data['streams'] if s['codec_type'] == 'video')
        assert video['height'] == (720 if name == 'small_best' else 1080)
        assert video['r_frame_rate'] == '60/1'
        if video['height'] == 1080:
            assert video['level'] >= 42, '1080p60 must not falsely signal level4.1'
        assert any(s['codec_type'] == 'audio' for s in data['streams']) is has_audio
        frames = [f for f in data['frames'] if f.get('media_type') == 'video']
        assert len(frames) == 180
        timelines.append([float(f['best_effort_timestamp_time']) for f in frames if f['key_frame']])
        for segment in [s for s in playlist.read_text().splitlines() if s.endswith('.ts')]:
            first = subprocess.run([ffprobe, '-v', 'error', '-select_streams', 'v:0', '-read_intervals', '%+#1',
                '-show_packets', '-show_entries', 'packet=flags', '-of', 'json', str(output / segment)],
                capture_output=True, check=True, timeout=15)
            assert 'K' in json.loads(first.stdout)['packets'][0]['flags']
    assert timelines[0] == timelines[1] == timelines[2]
    assert len(timelines[0]) == 3
    if not has_audio:
        from ab_monitor.playback.subtitle_rules import ffmpeg_subtitle_timeline_chain, ffmpeg_text_subtitle_filter
        ass = tmp_path / 'timed.ass'
        ass.write_text('[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n'
            '[V4+ Styles]\n'
            'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
            'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, '
            'Alignment, MarginL, MarginR, MarginV, Encoding\n'
            'Style: Default,DejaVu Sans,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,'
            '0,0,0,0,100,100,0,0,1,2,0,2,20,20,30,1\n'
            '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
            'Dialogue: 0,0:00:01.10,0:00:01.80,Default,,0,0,0,,CAPTION\n')
        burn = ffmpeg_subtitle_timeline_chain(
            ffmpeg_text_subtitle_filter(ass, tmp_path, 'ass', 1920, 1080), 'null', 1.0)
        burned = tmp_path / 'burned'
        burned.mkdir()
        graph = PreparedVideoGraph('[0:v:0]' + burn + '[burned]', 'burned')
        subprocess.run(aligned_variant_command(ffmpeg, source, burned, row, source=row.source,
            start_time=1.0, video_graph=graph), capture_output=True, check=True, timeout=45)
        for name in ('hd_low', 'hd_high', 'small_best'):
            playlist = burned / ('stream_' + name + '.m3u8')
            def pixels(at, playlist=playlist):
                return subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-ss', str(at), '-i', str(playlist),
                    '-frames:v', '1', '-vf', 'crop=iw:ih/4:0:3*ih/4', '-pix_fmt', 'gray',
                    '-f', 'rawvideo', '-'], capture_output=True, check=True, timeout=15).stdout
            assert sum(p > 64 for p in pixels(0.2)) > 100, 'absolute1.2s cue missing after1s seek'
            assert sum(p > 64 for p in pixels(1.2)) < 10, 'expired cue survived beyond absolute2.2s'


def test_unknown_encoder_and_invalid_graph_cannot_build_a_measured_command(tmp_path):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity fixture')
    row = fixture_recipe(path)
    # A modified settings object must not re-label the existing measured rows.
    from dataclasses import asdict
    record = row.to_record()
    record['settings'] = asdict(replace(row.settings, runtime_build='unverified'))
    with pytest.raises(ValueError):
        QualityRecipe.from_record(record)
    with pytest.raises(ValueError):
        PreparedVideoGraph('[0:v]null[burned]', '../unsafe')
