"""Inert import compatibility for the retired download scheduler.

Historical cache/audit records belong to the read-only native queue policy
report. This facade deliberately never reads configuration, qB or storage.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any


class StalledDownloadScheduler:
    namespace = 'stalled_download_scheduler'
    state_key = 'state'

    def __init__(self, runtime: Any, *, clock: Callable[[], float] = time.time) -> None:
        pass

    def settings(self) -> tuple[bool, float]:
        return False, 0.0

    def run_once(self) -> dict[str, Any]:
        return {'status': 'retired', 'paused_now': 0, 'resumed_now': 0}
