"""Finite hardware-only failure reasons; never expose native stderr to users."""
from __future__ import annotations

import re


class HardwareDecodeError(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__('hardware decoding is unavailable')


def nonhardware_failure(log: str) -> bool:
    value = log.lower()
    return any(marker in value for marker in ('no space left on device', 'disk quota exceeded',
        'permission denied', 'input/output error', 'read-only file system', 'no such file or directory',
        'invalid data found when processing input', 'error reinitializing filters', 'operation canceled'))


def hardware_failure(log: str) -> str | None:
    value = log.lower()
    if any(marker in value for marker in ('cannot load libcuda', 'cannot load libnvcuvid',
                                           'failed loading nvcuvid', 'could not dynamically load cuda',
                                           'cuda_error_system_driver_mismatch')) or re.search(r"unknown decoder[^\n]*_cuvid", value):
        return 'driver_unavailable'
    if any(marker in value for marker in ('cuda_error_no_device', 'cuda_error_device_unavailable',
                                           'cuda_error_device_uninitialized', 'cuda_error_unknown',
                                           'no device available for decoder')):
        return 'device_lost'
    if any(marker in value for marker in ('cuda_error_out_of_memory', 'no free decode surfaces',
                                           'cuda_error_devices_unavailable')):
        return 'capacity'
    if any(marker in value for marker in ('hardware does not support', 'unsupported bit depth',
                                           'hardware is lacking required capabilities',
                                           'unsupported chroma format', 'codec not supported on this gpu')) or re.search(
            r'video (?:width|height) \d+ not within range|video macroblock count \d+ exceeds maximum|'
            r'codec \S+_cuvid is not supported|bit depth \d+ is not supported', value):
        return 'unsupported_format'
    if ('unsupported input (operation not supported)' in value and 'csp:gbr' in value
            and re.search(r'fmt:(?:nv12|p010le|p016le)\b', value)):
        # Some CUVID/FFmpeg combinations tag downloaded YUV frames as GBR.
        # The hardware path is unusable by CPU filters; retry the original
        # source with the software decoder, preserving its color metadata.
        return 'unsupported_format'
    if any(marker in value for marker in ('hardware accelerator failed to decode picture',
                                           'cuviddecodepicture failed', 'failed setup for format cuda', 'cuda_error_')):
        return 'decode_failed'
    return None
