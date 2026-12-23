"""Actual MPEG-TS entry points must carry headers for a fresh decoder."""
import hashlib
import shutil
import subprocess

import pytest
from ab_monitor.playback.original_packaging import original_hls_command


@pytest.mark.parametrize('open_gop', [1, 0])
def test_real_midstream_original_hls_decodes_without_an_earlier_segment(tmp_path, open_gop):
    executable = shutil.which('ffmpeg')
    assert executable, 'real FFmpeg is required; no version shim or synthetic decoder'
    source = tmp_path/'source.mp4'

    def run(command):
        return subprocess.run(command, capture_output=True, text=True, timeout=30)

    generated = run([executable, '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i',
                     'testsrc2=size=320x180:rate=24', '-f', 'lavfi', '-i',
                     'sine=frequency=440:sample_rate=48000', '-t', '8', '-c:v', 'libx264',
                     '-threads', '1', '-x264-params',
                     f'open-gop={open_gop}:repeat-headers=0:keyint=48:min-keyint=48:scenecut=0',
                     '-c:a', 'aac', str(source)])
    assert generated.returncode == 0, generated.stderr
    original_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    directory = tmp_path/'hls'
    directory.mkdir()
    packaged = run(original_hls_command(executable, source, directory, 2))
    assert packaged.returncode == 0, packaged.stderr
    segments = sorted(directory.glob('seg_*.ts'))
    assert len(segments) >= 3
    for segment in segments:
        # A new subprocess has no SPS/PPS or reference state from segment zero.
        decoded = run([executable, '-v', 'error', '-xerror', '-i', str(segment),
                       '-map', '0:v:0', '-frames:v', '1', '-f', 'framemd5', '-'])
        frames = [line for line in decoded.stdout.splitlines() if line and not line.startswith('#')]
        assert decoded.returncode == 0 and len(frames) == 1, (segment.name, decoded.stderr)

    def hashes(path):
        decoded = run([executable, '-v', 'error', '-i', str(path), '-map', '0:v:0',
                       '-an', '-f', 'framemd5', '-'])
        assert decoded.returncode == 0, decoded.stderr
        return [line.split(',')[-1].strip() for line in decoded.stdout.splitlines()
                if line and not line.startswith('#')]

    original = hashes(source)
    assert len(original) == 192
    assert hashes(directory/'index.m3u8') == original
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_digest
    # Stream copy cannot promise closed GOPs for every input. Do not advertise
    # independent segments merely because individual key packets carry headers.
    assert '#EXT-X-INDEPENDENT-SEGMENTS' not in (directory/'index.m3u8').read_text()
