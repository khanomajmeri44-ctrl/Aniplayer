"""Opt-in real CUDA tests using only generated media and isolated cache paths.

ANIPLAYER_TEST_LIVE_GPU=1 is deliberately required. Never rebind a device or
borrow production media/state to satisfy these tests.
"""
import json
import os
import shutil
import subprocess
import time
from dataclasses import replace

import pytest
from ab_monitor.playback.hardware_probe import NativeHardwareProbe
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

pytestmark = pytest.mark.skipif(os.getenv('ANIPLAYER_TEST_LIVE_GPU') != '1', reason='explicit live GPU opt-in required')


def invoke(args):
    result = subprocess.run(args, capture_output=True, timeout=40, check=False)
    assert result.returncode == 0, result.stderr.decode('utf-8', 'replace')[-4000:]
    return result.stdout


def selected_plan(tmp_path):
    data = invoke(['nvidia-smi', '--query-gpu=pci.bus_id', '--format=csv,noheader']).decode().splitlines()[0].strip()
    domain, bus, slot = data.lower().split(':')
    selected = f'pci:{int(domain, 16):04x}:{bus}:{slot}'
    probe = NativeHardwareProbe(ffmpeg=lambda: shutil.which('ffmpeg'), directory=tmp_path / 'probe')
    try:
        devices = probe(selected)
        device = next(row for row in devices if row.id == selected)
        assert device.available, device.reason
        return device.plan()
    finally:
        probe.close()


def generated_media(tmp_path, codec):
    path = tmp_path / ('generated.webm' if codec == 'vp9' else 'generated.mkv')
    encoding = {'h264': ['-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p'],
                'hevc': ['-c:v', 'libx265', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p10le',
                         '-x265-params', 'pools=1:frame-threads=1'],
                'vp9': ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-pix_fmt', 'yuv420p']}[codec]
    invoke(['ffmpeg', '-hide_banner', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=24',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '8', '-threads', '2',
            *encoding, '-c:a', 'libopus' if codec == 'vp9' else 'aac', str(path)])
    return path


class SelectedHardware:
    def __init__(self, plan):
        self.selected, self.failures = plan, []

    def plan(self, capability=''):
        return self.selected

    def failed(self, *failure):
        self.failures.append(failure)


def service_for(tmp_path, source, plan):
    data = json.loads(invoke(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(source)]))
    metadata = next(row for row in data['streams'] if row['codec_type'] == 'video')
    metadata.update(audio_codec=next(row['codec_name'] for row in data['streams'] if row['codec_type'] == 'audio'))
    hardware = SelectedHardware(plan)
    settings = TranscodeConfiguration(transcode_dir=tmp_path / 'transcodes', static_dir=tmp_path / 'static',
        ffmpeg_path=shutil.which('ffmpeg'), transcode_segment_seconds=2, transcode_readrate=0)
    inputs = TranscodeInputs(video=lambda *_: {'file': {'path': str(source), 'name': source.name,
        'size': source.stat().st_size}}, metadata=lambda _: metadata,
        duration=lambda _: float(data['format']['duration']), resolve_subtitle=lambda *_: None,
        subtitle_streams=lambda _: [], font_bundle=lambda _: tmp_path / 'fonts', hardware=hardware)
    return TranscodeService(configuration=lambda: settings, inputs=inputs), hardware


def completed(service, request):
    result = service.start_transcode_payload(request)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        # Reaping the native child and publishing its watcher result are two
        # separate fences. Wait for the persisted terminal result as well.
        persisted = service.sessions.read_persisted_status(result['key'])
        if not service.processes.active_handles() and persisted.get('status') in {'ready', 'failed', 'stopped'}:
            break
        time.sleep(0.05)
        result = service.read_transcode_status(result['key'])
    assert not service.processes.active_handles(), 'native child exceeded live test budget'
    return service.read_transcode_status(result['key'])


def assert_real_av(service, key):
    directory, playlist, _, _ = service.transcode_paths(key)
    data = json.loads(invoke(['ffprobe', '-v', 'error', '-count_frames', '-show_streams', '-of', 'json', str(playlist)]))
    video = next(row for row in data['streams'] if row['codec_type'] == 'video')
    audio = next(row for row in data['streams'] if row['codec_type'] == 'audio')
    assert video['codec_name'] == 'h264' and int(video['nb_read_frames']) >= 180
    assert audio['codec_name'] == 'aac' and int(audio['nb_read_frames']) > 100
    assert sum(path.stat().st_size for path in directory.glob('*.ts')) > 1000


@pytest.mark.parametrize('codec', ['h264', 'hevc', 'vp9'])
def test_real_selected_gpu_or_classified_format_fallback_produces_hls(tmp_path, codec):
    plan = selected_plan(tmp_path)
    source = generated_media(tmp_path, codec)
    original = source.read_bytes()
    service, hardware = service_for(tmp_path, source, plan)
    request = {'bangumi_id': 7, 'episode': 1, 'profile_id': 'p720'}
    try:
        gpu = completed(service, request)
        if codec == 'vp9' and gpu['status'] == 'failed':
            # FFmpeg8 CUVID can return invalid GBR tags for NV12 VP9 frames.
            # This is a real GPU-path incompatibility, never GPU success.
            assert gpu.get('hardware_recovery') == 'software'
            assert len(hardware.failures) == 1 and hardware.failures[0][1] == 'unsupported_format'
        else:
            if gpu['status'] != 'ready':
                print('Generated-media GPU diagnostics:', service.cache.hardware_log(gpu['key']))
            assert gpu['status'] == 'ready', gpu
            assert_real_av(service, gpu['key'])
            assert hardware.failures == []
        cpu = completed(service, {**request, 'software_decode': True})
        assert cpu['status'] == 'ready' and cpu['key'] != gpu['key']
        assert_real_av(service, cpu['key'])
        assert source.read_bytes() == original
    finally:
        service.close()


def test_real_unavailable_uuid_hands_off_once_without_rebinding_gpu(tmp_path):
    plan = replace(selected_plan(tmp_path), uuid='GPU-00000000-0000-0000-0000-000000000000')
    source = generated_media(tmp_path, 'h264')
    service, hardware = service_for(tmp_path, source, plan)
    request = {'bangumi_id': 7, 'episode': 1, 'profile_id': 'p720'}
    try:
        failed = completed(service, request)
        assert failed['status'] == 'failed' and failed['hardware_recovery'] == 'software'
        assert len(hardware.failures) == 1
        cpu = completed(service, {**request, 'software_decode': True})
        assert cpu['status'] == 'ready' and cpu['key'] != failed['key']
        assert_real_av(service, cpu['key'])
    finally:
        service.close()
