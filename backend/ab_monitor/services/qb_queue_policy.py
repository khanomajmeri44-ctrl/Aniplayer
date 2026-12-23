"""Read and explicitly change qB's native queue policy; never control torrents."""
from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import Any, Protocol

QUEUE_FIELDS = (
    'queueing_enabled', 'dont_count_slow_torrents',
    'slow_torrent_dl_rate_threshold', 'slow_torrent_ul_rate_threshold',
    'slow_torrent_inactive_timer',
)
DEPRECATED_FIELDS = ('stalled_download_scheduler_enabled', 'stalled_download_timeout_hours')
BOOLEAN_FIELDS = frozenset(QUEUE_FIELDS[:2])
PAUSED_STATES = frozenset({'pausedDL', 'stoppedDL'})
RUNNING_STATES = frozenset({'downloading', 'forcedDL', 'stalledDL', 'metaDL', 'forcedMetaDL',
                            'queuedDL', 'checkingDL', 'allocating', 'checkingResumeData', 'moving'})


class HistoricalQueueRepository(Protocol):
    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None: ...


class QbQueuePolicyInvalid(ValueError):
    pass


class QbQueuePolicyUnavailable(RuntimeError):
    def __init__(self, message: str, legacy: dict[str, Any]) -> None:
        super().__init__(message)
        self.detail = {'message': message, **legacy}


def _valid_value(key: str, value: Any) -> bool:
    return type(value) is bool if key in BOOLEAN_FIELDS else type(value) is int and value > 0


def _supported_value(key: str, value: Any) -> bool:
    return type(value) is bool if key in BOOLEAN_FIELDS else type(value) is int and value >= 0


class QbQueuePolicyService:
    def __init__(self, read_preferences: Callable[[], Any],
                 write_preferences: Callable[[dict[str, Any]], None],
                 read_torrents: Callable[[], Any], repository: HistoricalQueueRepository) -> None:
        self._read_preferences = read_preferences
        self._write_preferences = write_preferences
        self._read_torrents = read_torrents
        self.repository = repository
        self._update_lock = threading.Lock()

    def legacy_report(self) -> dict[str, Any]:
        entry = self.repository.get_cache_entry('stalled_download_scheduler', 'state')
        value = entry.get('value') if isinstance(entry, dict) else None
        paused = value.get('paused') if isinstance(value, dict) else None
        owned = paused if isinstance(paused, dict) else {}
        rows = [{'hash': str(key).lower(), 'name': '', 'state': '', 'status': 'unknown'} for key in owned]
        try:
            torrents = self._read_torrents()
            if not isinstance(torrents, list) or any(not isinstance(item, dict) or not item.get('hash') for item in torrents):
                raise ValueError('invalid inventory')
        except Exception:
            return {'legacy_managed_paused': rows, 'legacy_query_status': 'unavailable'}
        by_hash = {str(item['hash']).lower(): item for item in torrents}
        result = []
        for row in rows:
            live = by_hash.get(row['hash'])
            if live is None:  # A valid complete inventory proves disappearance.
                continue
            progress = live.get('progress')
            numeric_progress = type(progress) in (int, float) and math.isfinite(progress)
            if numeric_progress and progress == 1:
                continue
            state = str(live.get('state') or '')
            status = 'unknown'
            if numeric_progress and 0 <= progress < 1:
                if state in PAUSED_STATES:
                    status = 'paused'
                elif state in RUNNING_STATES:
                    status = 'running'
            result.append({**row, 'name': str(live.get('name') or ''), 'state': state, 'status': status})
        return {'legacy_managed_paused': result, 'legacy_query_status': 'available'}

    def _preferences(self) -> dict[str, Any]:
        try:
            values = self._read_preferences()
            if not isinstance(values, dict):
                raise ValueError('invalid preferences')
        except Exception:
            raise QbQueuePolicyUnavailable('qB queue policy unavailable', self.legacy_report()) from None
        return {key: values[key] for key in QUEUE_FIELDS if key in values and _supported_value(key, values[key])}

    def _payload(self, preferences: dict[str, Any]) -> dict[str, Any]:
        return {'ok': True, 'supported_fields': list(preferences), 'preferences': preferences,
                'queue_enabled': preferences.get('queueing_enabled'), **self.legacy_report(),
                'deprecated_fields': list(DEPRECATED_FIELDS)}

    def read(self) -> dict[str, Any]:
        return self._payload(self._preferences())

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not patch or any(key not in QUEUE_FIELDS or not _valid_value(key, value) for key, value in patch.items()):
            raise QbQueuePolicyInvalid('submit only supported queue fields with strict boolean or positive integer values')
        with self._update_lock:
            before = self._preferences()
            if any(key not in before for key in patch):
                raise QbQueuePolicyInvalid('submitted queue field is unsupported by this qB version')
            changed = {key: value for key, value in patch.items() if before[key] != value}
            if not changed:
                raise QbQueuePolicyInvalid('queue policy contains no changes')
            try:
                self._write_preferences(changed)
            except Exception:
                raise QbQueuePolicyUnavailable('qB queue policy update failed', self.legacy_report()) from None
            after = self._preferences()
            if any(key not in after or type(after[key]) is not type(value) or after[key] != value for key, value in patch.items()):
                raise QbQueuePolicyUnavailable('qB queue policy verification failed', self.legacy_report())
            return self._payload(after)
