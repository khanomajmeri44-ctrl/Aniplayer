"""Owned NVIDIA inventory and policy-independent, bounded NVDEC admission."""
from __future__ import annotations

import csv
import io
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from ..capabilities.external import ContextExternalExecution
from .hardware_policy import DecodePlan, HardwareDevice
from .hardware_probe_diagnostics import HardwareProbeDeferred, probe_failure
from .hardware_probe_sample import H264_SAMPLE
from .quality_process import QualityProcessRunner


class _ProbeExecution(ContextExternalExecution):
    def __init__(self, playback_active: Callable[[], bool]) -> None:
        self.playback_active = playback_active

    def checkpoint(self) -> None:
        super().checkpoint()
        if self.playback_active():
            raise HardwareProbeDeferred('foreground playback owns decoding resources')

    def wait(self, seconds: float) -> None:
        self.checkpoint()
        super().wait(seconds)
        self.checkpoint()


class NativeHardwareProbe:
    INVENTORY_SECONDS = 3.0
    INITIALIZATION_SECONDS = 4.0
    TOTAL_SECONDS = 12.0

    def __init__(self, *, ffmpeg: Callable[[], str], directory: Path,
                 pci_root: Path = Path('/sys/bus/pci/devices'), runner: QualityProcessRunner | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 playback_active: Callable[[], bool] = lambda: False) -> None:
        self.ffmpeg, self.directory, self.pci_root = ffmpeg, directory, pci_root
        self.runner = runner if runner is not None else QualityProcessRunner()
        self.clock, self._cursor = clock, 0
        self.playback_active = playback_active
        self._closed = threading.Event()

    def _pci(self) -> list[HardwareDevice]:
        devices: list[HardwareDevice] = []
        if not self.pci_root.is_dir():
            return devices
        for path in self.pci_root.iterdir():
            try:
                if (path.joinpath('vendor').read_text().strip() != '0x10de'
                        or not path.joinpath('class').read_text().strip().startswith('0x03')):
                    continue
                driver = path.joinpath('driver').resolve().name
                reason = 'device_assigned' if driver == 'vfio-pci' else 'not_checked' if driver == 'nvidia' else 'driver_unavailable'
                devices.append(HardwareDevice(id='pci:' + path.name, label=f'NVIDIA GPU ({path.name})', reason=reason))
                if len(devices) == 32:
                    break
            except (OSError, ValueError):
                continue
        return sorted(devices, key=lambda row: row.id)

    def __call__(self, selected: str | None) -> list[HardwareDevice]:
        # Selection controls actual playback, never the meaning of available.
        # Keep the argument for existing runtime/caller compatibility.
        execution = _ProbeExecution(self.playback_active)
        execution.checkpoint()
        devices = self._pci()
        managed = [row for row in devices if row.reason == 'not_checked']
        if not managed or self._closed.is_set():
            return devices
        self.directory.mkdir(parents=True, exist_ok=True)
        execution.checkpoint()
        deadline = self.clock() + self.TOTAL_SECONDS
        try:
            inventory = self.runner.run(['nvidia-smi', '--query-gpu=uuid,pci.bus_id,name,driver_version',
                                         '--format=csv,noheader,nounits'], cwd=self.directory,
                                        execution=execution, timeout=self.INVENTORY_SECONDS)
        except HardwareProbeDeferred:
            raise
        except FileNotFoundError:
            reason = 'management_tool_missing'
        except TimeoutError:
            reason = 'probe_timeout'
        except (OSError, ValueError, RuntimeError):
            reason = 'probe_failed'
        else:
            if inventory.returncode == 0:
                return self._decode_devices(devices, inventory.stdout, deadline, execution)
            reason = probe_failure(inventory.stderr, 'driver_unavailable')
        return [replace(row, reason=reason) if row.reason == 'not_checked' else row for row in devices]

    def _decode_devices(self, devices: list[HardwareDevice], stdout: bytes, deadline: float,
                        execution: ContextExternalExecution) -> list[HardwareDevice]:
        by_address: dict[str, tuple[str, str, str]] = {}
        for row in csv.reader(io.StringIO(stdout.decode('utf-8', errors='replace'))):
            if len(row) != 4:
                continue
            uuid, address, label, driver = (value.strip() for value in row)
            try:
                domain, bus, slot = address.lower().split(':')
                address_id = f'pci:{int(domain, 16):04x}:{bus}:{slot}'
                DecodePlan('cuda', address_id, uuid, driver)
            except ValueError:
                continue
            by_address[address_id] = uuid, ''.join(c for c in label if c.isprintable())[:240], driver
        result = [replace(row, reason='device_not_visible') if row.reason == 'not_checked'
                  and row.id not in by_address else row for row in devices]
        eligible = [index for index, row in enumerate(result) if row.reason == 'not_checked']
        if not eligible:
            return result
        offset = self._cursor % len(eligible)
        order = eligible[offset:] + eligible[:offset]
        with tempfile.TemporaryDirectory(prefix='.nvdec-', dir=self.directory) as temporary:
            sample = Path(temporary) / 'reference.h264'
            sample.write_bytes(H264_SAMPLE)
            sample.chmod(0o600)
            for position, index in enumerate(order):
                device = result[index]
                uuid, label, driver = by_address[device.id]
                observed = replace(device, label=label or device.label, uuid=uuid, driver=driver)
                remaining = deadline - self.clock()
                if remaining < self.INITIALIZATION_SECONDS or self._closed.is_set():
                    result[index] = replace(observed, reason='probe_deferred')
                    continue
                self._cursor = (offset + position + 1) % len(eligible)
                plan = DecodePlan('cuda', device.id, uuid, driver)
                try:
                    initialized = self.runner.run([self.ffmpeg(), '-hide_banner', '-nostdin', '-v', 'error',
                        *plan.decoder_args('h264'), '-i', str(sample), '-frames:v', '1', '-f', 'null', '-'],
                        cwd=self.directory, execution=execution,
                        timeout=min(self.INITIALIZATION_SECONDS, remaining), decode=plan)
                    reason = 'available' if initialized.returncode == 0 else probe_failure(initialized.stderr)
                except HardwareProbeDeferred:
                    raise
                except FileNotFoundError:
                    reason = 'decoder_unavailable'
                except TimeoutError:
                    reason = 'probe_timeout'
                except (OSError, ValueError, RuntimeError):
                    reason = 'probe_failed'
                result[index] = replace(observed, available=reason == 'available', reason=reason)
        return result

    def close(self) -> None:
        self._closed.set()
        if not self.runner.close(time.monotonic() + 2):
            raise RuntimeError('hardware native probe cleanup is unfinished')
