"""Validated hardware-decode policy; software is the compatibility default."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from typing import Any

from .hardware_errors import HardwareDecodeError

_DEVICE = re.compile(r'pci:[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]')
_UUID = re.compile(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


@dataclass(frozen=True)
class HardwarePreferences:
    enabled: bool = False
    device_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or (self.device_id is not None
                and (not isinstance(self.device_id, str) or _DEVICE.fullmatch(self.device_id) is None)):
            raise ValueError('invalid hardware decoding preferences')
        if self.enabled and self.device_id is None:
            raise ValueError('select a GPU before enabling hardware decoding')

    def patch(self, patch: dict[str, Any]) -> HardwarePreferences:
        if not isinstance(patch, dict) or not patch or set(patch) - {'enabled', 'device_id'}:
            raise ValueError('only enabled and device_id may be changed')
        return replace(self, **patch)

    @classmethod
    def read(cls, value: Any) -> HardwarePreferences:
        try:
            return cls(**value) if isinstance(value, dict) else cls()
        except (TypeError, ValueError):
            return cls()


@dataclass(frozen=True)
class DecodePlan:
    backend: str = 'software'
    device_id: str | None = None
    uuid: str | None = None
    driver: str = ''

    def __post_init__(self) -> None:
        if self.backend == 'software' and self.device_id is None and self.uuid is None and self.driver == '':
            return
        if (self.backend != 'cuda' or self.device_id is None or _DEVICE.fullmatch(self.device_id) is None
                or self.uuid is None or _UUID.fullmatch(self.uuid) is None
                or not isinstance(self.driver, str) or len(self.driver) > 80):
            raise ValueError('unvalidated hardware decode plan')

    @property
    def input_args(self) -> tuple[str, ...]:
        # System-memory output intentionally preserves existing CPU filters and
        # libx264 encoding. UUID fencing avoids stale/reordered CUDA ordinals.
        return ('-hwaccel', 'cuda', '-hwaccel_device', '0') if self.backend == 'cuda' else ()

    @property
    def environment(self) -> dict[str, str]:
        return {'CUDA_VISIBLE_DEVICES': self.uuid} if self.uuid is not None else {}

    def decoder_args(self, codec: str) -> tuple[str, ...]:
        if self.backend == 'software':
            return ()
        names = {'av1', 'h264', 'hevc', 'mjpeg', 'mpeg1video', 'mpeg2video', 'mpeg4', 'vc1', 'vp8', 'vp9'}
        if codec not in names:
            raise HardwareDecodeError('unsupported_format')
        # A generic hwaccel request may silently choose a software decoder.
        # CUVID decoders have no software fallback, so this input binding is
        # positive execution identity while frames still return to CPU filters.
        return (*self.input_args, '-c:v', codec.replace('video', '') + '_cuvid')

    @property
    def fingerprint(self) -> str:
        if self.backend == 'software':
            return ''  # Preserve all existing software cache/quality identities.
        value = ['cuda-cuvid-system-frames-v2', asdict(self)]
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class HardwareDevice:
    id: str
    label: str
    available: bool = False
    reason: str = 'unavailable'
    uuid: str | None = None
    driver: str = ''
    backend: str = 'cuda'

    def __post_init__(self) -> None:
        if (not isinstance(self.id, str) or _DEVICE.fullmatch(self.id) is None
                or not isinstance(self.label, str) or not 1 <= len(self.label) <= 240
                or self.backend != 'cuda' or type(self.available) is not bool
                or not isinstance(self.reason, str) or len(self.reason) > 80):
            raise ValueError('invalid hardware device')
        if self.uuid is not None and _UUID.fullmatch(self.uuid) is None:
            raise ValueError('invalid GPU UUID')
        if self.available:
            DecodePlan('cuda', self.id, self.uuid, self.driver)

    def plan(self) -> DecodePlan:
        return DecodePlan('cuda', self.id, self.uuid, self.driver) if self.available else DecodePlan()

    def public(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if key not in {'uuid', 'driver'}}
