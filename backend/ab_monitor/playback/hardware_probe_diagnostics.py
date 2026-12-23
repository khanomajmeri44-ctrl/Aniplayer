"""Finite public reason codes; never publish native stderr or server paths."""
from __future__ import annotations


class HardwareProbeDeferred(RuntimeError):
    """Foreground playback preempts optional native capability observation."""


def probe_failure(stderr: bytes, fallback: str = 'initialization_failed') -> str:
    value = stderr.decode('utf-8', errors='replace').lower()
    if 'driver/library version mismatch' in value or 'cuda_error_system_driver_mismatch' in value:
        return 'driver_mismatch'
    if any(item in value for item in ('cannot load libnvcuvid', 'failed loading nvcuvid')):
        return 'video_library_missing'
    if any(item in value for item in ('cannot load libcuda', 'could not dynamically load cuda')):
        return 'cuda_library_missing'
    if 'unknown decoder' in value and 'cuvid' in value:
        return 'decoder_unavailable'
    if any(item in value for item in ('cuda_error_out_of_memory', 'no free decode surfaces')):
        return 'capacity'
    if any(item in value for item in ('cuda_error_no_device', 'cuda_error_device_unavailable',
                                     'cuda_error_devices_unavailable', 'cuda_error_not_permitted',
                                     'no cuda-capable device', 'no device available for decoder')):
        return 'device_unavailable'
    return fallback
