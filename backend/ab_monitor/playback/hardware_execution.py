"""Attempt-local hardware progress and safe public CPU handoff classification."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .hardware_errors import hardware_failure, nonhardware_failure
from .hardware_policy import DecodePlan


def decode_capability(metadata: dict[str, Any]) -> str:
    return '/'.join(str(metadata.get(key) or '')[:40] for key in ('codec_name', 'pix_fmt', 'profile'))


@dataclass
class HardwareAttempt:
    plan: DecodePlan
    capability: str
    timeout: float
    started: float
    _frames: int = field(default=0, init=False)
    _progress_at: float = field(init=False)

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout) or not 0 < self.timeout <= 120:
            raise ValueError('invalid hardware progress budget')
        self._progress_at = self.started

    def expired(self, log: str, now: float) -> bool:
        frames = [int(v) for v in re.findall(r'(?:^|[\r\n])\s*frame=\s*(\d+)', log)]
        latest = max(frames, default=0)
        if latest > self._frames:
            self._frames, self._progress_at = latest, now
        return now - self._progress_at >= self.timeout


def attempt_from_status(value: dict[str, Any], timeout: float, now: float) -> HardwareAttempt | None:
    raw = value.get('_hardware_decode')
    if not isinstance(raw, dict):
        return None
    try:
        plan = DecodePlan(**raw)
    except (TypeError, ValueError):
        return None
    if plan.backend != 'cuda':
        return None
    return HardwareAttempt(plan, str(value.get('_hardware_capability') or '')[:128], timeout, now)


def hardware_retry(value: dict[str, Any], log: str, *, forced: str | None = None) -> tuple[DecodePlan, str, str] | None:
    if value.get('status') in {'stopped', 'stopping'} or value.get('stop_requested_at'):
        return None
    if forced is not None and nonhardware_failure(log):
        return None
    attempt = attempt_from_status(value, 12, 0)
    reason = forced or hardware_failure(log)
    return (attempt.plan, reason, attempt.capability) if attempt is not None and reason is not None else None
