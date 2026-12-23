"""Discovery never grabs VFIO devices; selected native probes are bounded."""
import subprocess
import sys
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.hardware_policy import DecodePlan
from ab_monitor.playback.hardware_probe import NativeHardwareProbe
from ab_monitor.playback.quality_process import QualityProcessRunner

UUID = 'GPU-12345678-1234-1234-1234-123456789abc'


def pci(root, address, driver):
    p = root / address
    p.mkdir(parents=True)
    (p / 'vendor').write_text('0x10de')
    (p / 'class').write_text('0x030000')
    (p / 'device').write_text('0x2783')
    (p / 'driver').symlink_to(root / driver)


class Runner:
    def __init__(self):
        self.commands = []

    def run(self, command, **kwargs):
        self.commands.append((command, kwargs))
        if command[0] == 'nvidia-smi':
            return subprocess.CompletedProcess(command, 0, f'{UUID}, 00000000:01:00.0, Example GPU, 580.1\n'.encode(), b'')
        return subprocess.CompletedProcess(command, 0, b'', b'')


def test_no_device_or_vfio_bound_device_never_launches_native_probe(tmp_path):
    runner = Runner()
    probe = NativeHardwareProbe(ffmpeg=lambda: '/usr/bin/ffmpeg', directory=tmp_path / 'probe',
                                pci_root=tmp_path / 'pci', runner=runner)
    assert probe(None) == []
    pci(tmp_path / 'pci', '0000:01:00.0', 'vfio-pci')
    devices = probe('pci:0000:01:00.0')
    assert len(devices) == 1 and not devices[0].available
    assert devices[0].reason == 'device_assigned'
    assert runner.commands == []


def test_unselected_gpu_gets_real_decode_probe_and_uuid_pinning(tmp_path):
    runner = Runner()
    pci(tmp_path / 'pci', '0000:01:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: '/usr/bin/ffmpeg', directory=tmp_path / 'probe',
                                pci_root=tmp_path / 'pci', runner=runner)
    devices = probe(None)
    assert devices[0].available and devices[0].reason == 'available'
    assert len(runner.commands) == 2
    command, options = runner.commands[-1]
    assert command[0] == '/usr/bin/ffmpeg'
    assert options['decode'].uuid == UUID
    assert options['timeout'] <= NativeHardwareProbe.INITIALIZATION_SECONDS == 4
    assert runner.commands[0][1]['timeout'] == NativeHardwareProbe.INVENTORY_SECONDS == 3
    assert command[command.index('-c:v') + 1] == 'h264_cuvid'
    assert '-hwaccel' in command


def test_video_library_missing_is_distinct_from_cuda_and_preserves_other_devices(tmp_path):
    class MissingVideo(Runner):
        def run(self, command, **kwargs):
            result = super().run(command, **kwargs)
            if command[0] != 'nvidia-smi':
                return subprocess.CompletedProcess(command, 1, b'', b'Cannot load libnvcuvid.so.1; private /host/path')
            return result
    runner = MissingVideo()
    pci(tmp_path / 'pci', '0000:01:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: '/usr/bin/ffmpeg', directory=tmp_path / 'probe',
                                pci_root=tmp_path / 'pci', runner=runner)
    device = probe(None)[0]
    assert not device.available and device.reason == 'video_library_missing'
    assert '/host' not in str(device.public())


def test_actual_native_child_sees_only_the_selected_uuid(tmp_path):
    plan = DecodePlan('cuda', 'pci:0000:01:00.0', UUID)
    result = QualityProcessRunner().run([sys.executable, '-I', '-c',
        'import os;print(os.environ.get("CUDA_VISIBLE_DEVICES","missing"))'], cwd=Path(tmp_path),
        execution=ContextExternalExecution(), timeout=3, decode=plan)
    assert result.returncode == 0 and result.stdout.strip().decode() == UUID


def test_all_visible_devices_are_checked_and_one_failure_does_not_hide_another(tmp_path):
    class TwoDevices(Runner):
        def run(self, command, **kwargs):
            result = super().run(command, **kwargs)
            if command[0] == 'nvidia-smi':
                extra = b'GPU-22345678-1234-1234-1234-123456789abc, 00000000:02:00.0, Other GPU, 580.1\n'
                return subprocess.CompletedProcess(command, 0, result.stdout + extra, b'')
            if kwargs['decode'].uuid == UUID:
                raise TimeoutError('bounded native timeout')
            return result
    runner = TwoDevices()
    for address in ['0000:01:00.0', '0000:02:00.0']:
        pci(tmp_path / 'pci', address, 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: 'ffmpeg', directory=tmp_path / 'probe', pci_root=tmp_path / 'pci', runner=runner)
    devices = probe(None)
    assert devices[0].reason == 'probe_timeout' and not devices[0].available
    assert devices[1].available and devices[1].reason == 'available'
    assert runner.commands[-1][1]['decode'].uuid != UUID


def test_probe_budget_defers_without_failure_and_rotates_next_round(tmp_path):
    now = [0.0]
    class BudgetRunner(Runner):
        def run(self, command, **kwargs):
            self.commands.append((command, kwargs))
            now[0] += kwargs['timeout']
            if command[0] == 'nvidia-smi':
                text = ''.join(f'GPU-{index:08x}-1234-1234-1234-123456789abc, 00000000:0{index}:00.0, GPU {index}, 580.1\n' for index in range(1, 5))
                return subprocess.CompletedProcess(command, 0, text.encode(), b'')
            return subprocess.CompletedProcess(command, 0, b'', b'')
    runner = BudgetRunner()
    for index in range(1, 5):
        pci(tmp_path / 'pci', f'0000:0{index}:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: 'ffmpeg', directory=tmp_path / 'probe', pci_root=tmp_path / 'pci', runner=runner, clock=lambda: now[0])
    first = probe(None)
    assert now[0] <= NativeHardwareProbe.TOTAL_SECONDS
    assert first[3].reason == 'probe_deferred'
    runner.commands.clear()
    second = probe(None)
    assert second[3].available
    assert runner.commands[1][1]['decode'].device_id == 'pci:0000:03:00.0'


def test_management_tool_missing_is_actionable_and_does_not_report_driver_missing(tmp_path):
    class MissingTool(Runner):
        def run(self, command, **kwargs):
            raise FileNotFoundError('private/path/nvidia-smi')
    pci(tmp_path / 'pci', '0000:01:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: 'ffmpeg', directory=tmp_path / 'probe', pci_root=tmp_path / 'pci', runner=MissingTool())
    assert probe(None)[0].reason == 'management_tool_missing'


@pytest.mark.parametrize(('stderr', 'reason'), [
    (b'Cannot load libcuda.so.1', 'cuda_library_missing'),
    (b'Cannot load libnvcuvid.so.1', 'video_library_missing'),
    (b'Unknown decoder h264_cuvid', 'decoder_unavailable'),
    (b'CUDA_ERROR_SYSTEM_DRIVER_MISMATCH', 'driver_mismatch'),
    (b'CUDA_ERROR_NO_DEVICE', 'device_unavailable'),
    (b'CUDA_ERROR_OUT_OF_MEMORY', 'capacity'),
    (b'private failure with /server/media/path', 'initialization_failed'),
])
def test_finite_decode_failure_reasons(tmp_path, stderr, reason):
    class Failure(Runner):
        def run(self, command, **kwargs):
            result = super().run(command, **kwargs)
            return result if command[0] == 'nvidia-smi' else subprocess.CompletedProcess(command, 1, b'', stderr)
    pci(tmp_path / 'pci', '0000:01:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: 'ffmpeg', directory=tmp_path / 'probe', pci_root=tmp_path / 'pci', runner=Failure())
    assert probe(None)[0].reason == reason


def test_fixed_baseline_sample_is_a_real_decodable_frame(tmp_path):
    import shutil

    from ab_monitor.playback.hardware_probe_sample import H264_SAMPLE
    executable = shutil.which('ffmpeg')
    if executable is None:
        pytest.skip('ffmpeg not available')
    assert len(H264_SAMPLE) <= 256
    sample = tmp_path / 'reference.h264'
    sample.write_bytes(H264_SAMPLE)
    result = subprocess.run([executable, '-hide_banner', '-v', 'error', '-i', str(sample), '-frames:v', '1', '-f', 'null', '-'], capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_three_gpu_budget_never_times_out_a_healthy_card_with_a_truncated_window(tmp_path):
    now = [0.0]
    class ThreeCards(Runner):
        def run(self, command, **kwargs):
            self.commands.append((command, kwargs))
            if command[0] == 'nvidia-smi':
                now[0] += 3
                text = ''.join(f'GPU-{index:08x}-1234-1234-1234-123456789abc, 00000000:0{index}:00.0, GPU {index}, 580.1\n' for index in range(1, 4))
                return subprocess.CompletedProcess(command, 0, text.encode(), b'')
            cost = 2.0 if kwargs['decode'].device_id.endswith('03:00.0') else 3.8
            now[0] += min(cost, kwargs['timeout'])
            if cost > kwargs['timeout']:
                raise TimeoutError('healthy device received too little total budget')
            return subprocess.CompletedProcess(command, 0, b'', b'')
    runner = ThreeCards()
    for index in range(1, 4):
        pci(tmp_path / 'pci', f'0000:0{index}:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: 'ffmpeg', directory=tmp_path / 'probe', pci_root=tmp_path / 'pci', runner=runner, clock=lambda: now[0])
    first = probe(None)
    assert first[2].reason == 'probe_deferred'
    second = probe(None)
    assert second[2].available


def test_foreground_activity_defers_native_work_and_interrupts_an_admitted_probe(tmp_path):
    active = [True]
    runner = Runner()
    pci(tmp_path / 'pci', '0000:01:00.0', 'nvidia')
    probe = NativeHardwareProbe(ffmpeg=lambda: '/usr/bin/ffmpeg', directory=tmp_path / 'probe',
        pci_root=tmp_path / 'pci', runner=runner, playback_active=lambda: active[0])
    from ab_monitor.playback.hardware_probe_diagnostics import HardwareProbeDeferred
    inventory = probe._pci
    probe._pci = lambda: pytest.fail('active playback must also skip PCI inventory')
    with pytest.raises(HardwareProbeDeferred):
        probe(None)
    assert runner.commands == []
    probe._pci = inventory
    active[0] = False
    class ForegroundArrives(Runner):
        def run(self, command, **kwargs):
            result = super().run(command, **kwargs)
            if command[0] != 'nvidia-smi':
                active[0] = True
                # The real process runner calls this while a native child runs.
                kwargs['execution'].checkpoint()
            return result
    late = ForegroundArrives()
    probe.runner = late
    with pytest.raises(HardwareProbeDeferred):
        probe(None)
    assert len(late.commands) == 2


def test_playback_preemption_reaps_a_running_native_child(tmp_path):
    import os
    import threading
    import time

    from ab_monitor.playback.hardware_probe import _ProbeExecution
    from ab_monitor.playback.hardware_probe_diagnostics import HardwareProbeDeferred
    active = threading.Event()
    marker = tmp_path / 'owned-pid'
    runner = QualityProcessRunner()
    timer = threading.Timer(0.15, active.set)
    timer.start()
    try:
        with pytest.raises(HardwareProbeDeferred):
            runner.run([sys.executable, '-I', '-c',
                'import os,time,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(10)',
                str(marker)], cwd=tmp_path, execution=_ProbeExecution(active.is_set), timeout=2)
        assert marker.exists()
        with pytest.raises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
        assert runner.close(time.monotonic() + 1)
    finally:
        timer.cancel()
        timer.join()
        runner.close(time.monotonic() + 1)
