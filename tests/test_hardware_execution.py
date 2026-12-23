"""Native service attempts, bounded diagnostics and CPU handoff contracts."""
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pytest
from ab_monitor.playback.hardware_execution import HardwareAttempt, hardware_retry
from ab_monitor.playback.hardware_policy import DecodePlan
from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

PLAN = DecodePlan('cuda', 'pci:0000:01:00.0', 'GPU-12345678-1234-1234-1234-123456789abc', '580.1')


class Hardware:
    def __init__(self):
        self.failures = []

    def plan(self, capability=''):
        return PLAN

    def failed(self, plan, reason, capability=''):
        self.failures.append((plan, reason, capability))


def test_frame_progress_not_log_chatter_controls_hardware_timeout():
    attempt = HardwareAttempt(PLAN, 'h264/yuv420p', timeout=3, started=100)
    assert not attempt.expired('frame= 1 fps=0', 102)
    assert not attempt.expired('frame= 2 fps=1', 104)
    assert not attempt.expired('frame= 2 fps=1\nrepeated warning', 106)
    assert attempt.expired('frame= 2 fps=1\nmore warning', 108)


@pytest.mark.parametrize('error', ['No space left on device', 'Permission denied', 'Input/output error'])
def test_timeout_cannot_override_authoritative_nonhardware_failure(error):
    status = {'status': 'running', '_hardware_decode': asdict(PLAN)}
    assert hardware_retry(status, error, forced='progress_timeout') is None


def test_failure_log_is_bounded_and_rejects_symlinks(tmp_path):
    key = 'a' * 64
    directory = tmp_path / key
    directory.mkdir()
    (directory / 'ffmpeg.log').write_bytes(b'x' * 100000 + b'CUDA_ERROR_NO_DEVICE')
    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path, static_dir=lambda: tmp_path)
    log = cache.hardware_log(key)
    assert len(log.encode()) <= 32768 and log.endswith('CUDA_ERROR_NO_DEVICE')
    (directory / 'ffmpeg.log').unlink()
    outside = tmp_path / 'outside'
    outside.write_text('preserved confidential data')
    (directory / 'ffmpeg.log').symlink_to(outside)
    with pytest.raises(OSError):
        cache.hardware_log(key)
    assert outside.read_text() == 'preserved confidential data'


def kit(tmp_path, error='CUDA_ERROR_NO_DEVICE', sleep=False, error_code=1, codec='h264'):
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserved media')
    config = TranscodeConfiguration(transcode_dir=tmp_path / 'cache', static_dir=tmp_path / 'static',
        ffmpeg_path=sys.executable, transcode_segment_seconds=2, hardware_progress_seconds=0.1)
    commands = []
    class Native(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            commands.append((list(command), kwargs.get('decode')))
            directory = config.transcode_dir / key
            output = ('import pathlib;d=pathlib.Path(' + repr(str(directory)) + ');'
                      '(d/"seg_00000.ts").write_bytes(b"x"*1024);'
                      '(d/"index.m3u8").write_text("#EXTM3U\\n#EXTINF:4,\\nseg_00000.ts\\n#EXT-X-ENDLIST\\n")')
            if kwargs.get('decode') is not None:
                code = ('import time;time.sleep(30)' if sleep else
                        (output + ';' if error_code == 0 else '') + f'import sys;print({error!r},flush=True);sys.exit({error_code})')
            else:
                code = output
            return super().spawn(key, [sys.executable, '-c', code, '-hls_segment_filename',
                str(directory / 'seg_%05d.ts'), str(directory / 'index.m3u8')], **kwargs)
    hardware = Hardware()
    inputs = TranscodeInputs(video=lambda *args: {'file': {'path': source, 'name': source.name, 'size': source.stat().st_size}},
        metadata=lambda path: {'height': 1080, 'width': 1920, 'codec_name': codec, 'pix_fmt': 'yuv420p'},
        duration=lambda path: 1200, resolve_subtitle=lambda *args: ('file', source, 'srt'),
        subtitle_streams=lambda path: [], font_bundle=lambda path: tmp_path / 'fonts', hardware=hardware)
    control = Native(executable=lambda: sys.executable, directory=lambda: config.transcode_dir)
    service = TranscodeService(configuration=lambda: config, inputs=inputs, processes=control)
    return service, hardware, commands, source


@pytest.mark.parametrize('sleep', [False, True])
def test_real_owned_child_failure_hands_off_to_distinct_cpu_session_once(tmp_path, sleep):
    service, hardware, commands, source = kit(tmp_path, sleep=sleep)
    request = {'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080', 'start_time': 99}
    try:
        failed = service.start_transcode_payload(request)
        deadline = time.monotonic() + 3
        while failed['status'] != 'failed' and time.monotonic() < deadline:
            time.sleep(0.02)
            failed = service.read_transcode_status(failed['key'])
        assert failed['status'] == 'failed' and failed['hardware_recovery'] == 'software'
        assert PLAN.uuid not in str(failed)
        assert len(hardware.failures) == 1
        assert service.processes.active_handles() == ()
        cpu = service.start_transcode_payload({**request, 'software_decode': True})
        assert cpu['key'] != failed['key']
        assert cpu['source']['start_time'] == 98
        assert len(commands) == 2 and commands[0][1] == PLAN and commands[1][1] is None
        gpu_command = commands[0][0]
        assert gpu_command.index('-hwaccel') < gpu_command.index('-i')
        assert gpu_command[gpu_command.index('-c:v') + 1] == 'h264_cuvid'
        assert '-hwaccel' not in commands[1][0]
        assert source.read_bytes() == b'preserved media'
    finally:
        service.close()


def test_media_failure_does_not_authorize_cpu_retry(tmp_path):
    service, hardware, commands, _ = kit(tmp_path, error='No space left on device')
    try:
        failed = service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
        assert failed['status'] == 'failed'
        assert 'hardware_recovery' not in failed and hardware.failures == []
        assert len(commands) == 1
    finally:
        service.close()


def test_hardware_public_response_does_not_disclose_raw_native_diagnostics(tmp_path):
    secret = 'CUDA_ERROR_NO_DEVICE /private/nas/title.mkv ' + PLAN.uuid
    service, _, _, _ = kit(tmp_path, error=secret)
    try:
        failed = service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
        assert failed['status'] == 'failed'
        assert secret not in str(failed)
        assert PLAN.uuid not in str(failed)
        assert '/private/nas' not in str(failed)
    finally:
        service.close()


def test_even_success_exit_with_gpu_error_requires_cpu_handoff(tmp_path):
    service, hardware, _, _ = kit(tmp_path, error_code=0)
    try:
        failed = service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
        deadline = time.monotonic() + 2
        while service.sessions.read_persisted_status(failed['key']).get('status') == 'running' and time.monotonic() < deadline:
            time.sleep(0.01)
        failed = service.read_transcode_status(failed['key'])
        assert failed['status'] == 'failed' and failed['hardware_recovery'] == 'software'
        assert len(hardware.failures) == 1
    finally:
        service.close()


def test_codec_without_cuvid_decoder_uses_cpu_without_starting_gpu(tmp_path):
    service, hardware, commands, _ = kit(tmp_path, codec='ffv1')
    try:
        service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
        assert len(commands) == 1 and commands[0][1] is None
        assert hardware.failures == []
    finally:
        service.close()


def test_status_cannot_publish_generic_failure_before_owned_hardware_finalizer(tmp_path, monkeypatch):
    service, _, _, _ = kit(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = service._finish_watch
    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(service, '_finish_watch', delayed)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            start = executor.submit(service.start_transcode_payload,
                {'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
            try:
                assert entered.wait(2)
                key = next(path.name for path in service.settings.transcode_dir.iterdir() if path.is_dir())
                pending = service.read_transcode_status(key)
                assert pending['status'] == 'running' and 'error' not in pending
            finally:
                release.set()
            result = start.result(timeout=3)
            assert result.get('hardware_recovery') == 'software'
    finally:
        release.set()
        service.close()


def test_stale_session_snapshot_cannot_hide_already_published_recovery(tmp_path, monkeypatch):
    service, _, _, _ = kit(tmp_path)
    entered, release = threading.Event(), threading.Event()
    finish = service._finish_watch
    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return finish(*args, **kwargs)
    monkeypatch.setattr(service, '_finish_watch', delayed)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            start = executor.submit(service.start_transcode_payload,
                {'bangumi_id': 7, 'episode': 1, 'profile_id': 'p1080'})
            try:
                assert entered.wait(2)
                key = next(path.name for path in service.settings.transcode_dir.iterdir() if path.is_dir())
                stale = service.sessions.read_transcode_status(key)
                assert stale['status'] == 'failed' and 'hardware_recovery' not in stale
            finally:
                release.set()
            assert start.result(timeout=3)['hardware_recovery'] == 'software'
        deadline = time.monotonic() + 1
        while key in service._generations and time.monotonic() < deadline:
            time.sleep(0.01)
        with monkeypatch.context() as patch:
            patch.setattr(service.sessions, 'read_transcode_status', lambda _: dict(stale))
            assert service.read_transcode_status(key)['hardware_recovery'] == 'software'
    finally:
        release.set()
        service.close()
