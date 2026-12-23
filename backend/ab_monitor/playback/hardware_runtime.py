"""Cached selection and bounded single-flight native capability observation."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Protocol

from ..persistence.locks import ProcessFileRLock
from .hardware_policy import DecodePlan, HardwareDevice, HardwarePreferences
from .hardware_probe_diagnostics import HardwareProbeDeferred
from .quality_slot import analysis_slot


class HardwareSettings(Protocol):
    def private_payload(self) -> dict[str, Any]: ...
    def patch_services(self, values: dict[str, Any]) -> object: ...


class HardwareRuntime:
    COOLDOWN = 60.0

    def __init__(self, settings: HardwareSettings, *, probe: Callable[[str | None], list[HardwareDevice]],
                 state_root: Path, clock: Callable[[], float] = time.time) -> None:
        self.settings, self.probe, self.root, self.clock = settings, probe, state_root, clock
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._devices: list[HardwareDevice] = []
        self._pending = False
        self._next_probe = 0.0
        self._checked = 0.0
        self._preferences = HardwarePreferences()
        self._reason = 'not_checked'
        self._blocked: dict[str, float] = {}
        self._local_blocked: dict[str, float] = {}
        self._generation = 0
        self._observed_preferences: HardwarePreferences | None = None

    def preferences(self) -> HardwarePreferences:
        services = self.settings.private_payload().get('services')
        return HardwarePreferences.read(services.get('hardware_decode')) if isinstance(services, dict) else HardwarePreferences()

    def _load(self, preferences: HardwarePreferences, *, force: bool = False) -> None:
        # At most one shared cache observation per second, never a native call.
        now = self.clock()
        if not force and now - self._checked < 1:
            return
        self._checked = now
        try:
            path = self.root / 'capabilities.json'
            if path.stat().st_size > 64 * 1024:
                return
            value = json.loads(path.read_text())
            if (not isinstance(value, dict) or value.get('preferences') != asdict(preferences)
                    or not 0 <= now - value['at'] < self.COOLDOWN):
                return
            if not isinstance(value.get('devices'), list) or len(value['devices']) > 32:
                return
            devices = [HardwareDevice(**row) for row in value['devices']]
            if len({row.id for row in devices}) != len(devices):
                return
            # Old caches described only inventory while policy was off. Do not
            # mistake not_selected for a failed capability or wait its TTL.
            # Real failure/cooldown caches remain honored across rollout.
            if (value.get('probe_schema') != 2 and devices
                    and any(row.reason in {'not_selected', 'not_checked'} for row in devices)
                    and all(row.available or row.reason in {'not_selected', 'not_checked', 'device_assigned', 'driver_unavailable'} for row in devices)):
                return
            self._devices, self._next_probe = devices, value['at'] + self.COOLDOWN
            self._observed_preferences = preferences
            self._reason = str(value.get('reason', 'available'))[:80]
            blocked = value.get('blocked', {})
            if not isinstance(blocked, dict) or len(blocked) > 64:
                blocked = {}
            self._blocked = {str(k): float(v) for k, v in blocked.items()
                             if isinstance(k, str) and isinstance(v, (int, float)) and now < v <= now + self.COOLDOWN}
        except (OSError, KeyError, TypeError, ValueError):
            pass

    def cache_revision(self) -> str | None:
        try:
            path = self.root / 'capabilities.json'
            if path.stat().st_size > 64 * 1024:
                return None
            value = json.loads(path.read_text())
            revision = value.get('revision') if isinstance(value, dict) else None
            return revision if isinstance(revision, str) and len(revision) == 32 else None
        except (OSError, ValueError):
            return None

    def _save(self, preferences: HardwarePreferences) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        value = {'probe_schema': 2, 'revision': uuid.uuid4().hex, 'at': self.clock(), 'preferences': asdict(preferences), 'reason': self._reason,
                 'devices': [asdict(row) for row in self._devices], 'blocked': self._blocked}
        temporary = self.root / f'.capabilities-{os.getpid()}-{threading.get_ident()}.tmp'
        try:
            with temporary.open('w', encoding='utf-8') as stream:
                os.chmod(temporary, 0o600)
                json.dump(value, stream)
            temporary.replace(self.root / 'capabilities.json')
        finally:
            temporary.unlink(missing_ok=True)

    def refresh(self) -> None:
        preferences = self.preferences()
        with self._lock:
            if self._closed.is_set():
                return
            if preferences != self._preferences:
                # Capability evidence is independent of policy. Switching to a
                # GPU already verified in this inventory must not force CPU
                # solely because foreground playback defers re-observation.
                verified = self._observed_preferences is not None and any(
                    row.available and row.id == preferences.device_id for row in self._devices)
                self._preferences = preferences
                self._generation += 1
                self._observed_preferences = preferences if verified else None
                self._next_probe, self._checked = 0.0, 0.0
            self._load(preferences)
            if self._pending or self.clock() < self._next_probe:
                return
            self._pending = True
            self._thread = threading.Thread(target=self._refresh, args=(preferences, self._generation),
                                            name='ab-hardware-probe', daemon=True)
            self._thread.start()

    def _refresh(self, preferences: HardwarePreferences, generation: int) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            # Existing native runners inherit this slot descriptor, so an
            # orphan native probe retains capacity rather than spawning more.
            with analysis_slot(self.root / 'probe.lock'):
                with ProcessFileRLock(self.root / 'state.lock'):
                    revision = self.cache_revision()
                devices = self.probe(preferences.device_id if preferences.enabled else None)
                if len(devices) > 32 or any(not isinstance(row, HardwareDevice) for row in devices):
                    raise ValueError('invalid hardware inventory')
                with self._lock, ProcessFileRLock(self.root / 'state.lock'):
                    if self._closed.is_set() or self.preferences() != preferences or generation != self._generation:
                        return
                    if self.cache_revision() != revision:
                        # A different Web/Worker owner recorded failure while
                        # this native observation was in flight. Never erase it.
                        self._observed_preferences = None
                        self._load(preferences, force=True)
                        return
                    # A budget deferral is no evidence of failure. Keep the
                    # verified capability only for the same physical identity
                    # and driver; actual failure/generation fences still win.
                    previous = {row.id: row for row in self._devices if row.available}
                    devices = [previous[row.id] if row.reason == 'probe_deferred'
                               and row.id in previous and row.uuid == previous[row.id].uuid
                               and row.driver == previous[row.id].driver else row for row in devices]
                    self._devices = devices
                    self._observed_preferences = preferences
                    selected = next((row for row in devices if row.id == preferences.device_id), None)
                    if selected is not None:
                        self._reason = 'available' if selected.available else selected.reason
                    else:
                        self._reason = 'available' if any(row.available for row in devices) else (devices[0].reason if len(devices) == 1 else 'unavailable')
                    self._next_probe = self.clock() + self.COOLDOWN
                    self._save(preferences)
        except HardwareProbeDeferred:
            with self._lock:
                if generation == self._generation and self.preferences() == preferences and not self._closed.is_set():
                    # Demand-driven retry only; never sleep, invalidate a good
                    # cache, or publish this as hardware failure/cooldown.
                    self._reason = 'playback_active'
                    self._next_probe = self.clock() + 5
        except BlockingIOError:
            with self._lock:
                if generation == self._generation and self.preferences() == preferences and not self._closed.is_set():
                    self._next_probe = self.clock() + 1
        except (OSError, ValueError, RuntimeError):
            with self._lock:
                if generation == self._generation and self.preferences() == preferences and not self._closed.is_set():
                    self._reason = 'probe_failed'
                    self._next_probe = self.clock() + self.COOLDOWN
        finally:
            with self._lock:
                self._pending = False

    def plan(self, capability: str = '') -> DecodePlan:
        if not self.preferences().enabled:
            return DecodePlan()
        self.refresh()
        with self._lock:
            if (self._closed.is_set() or not self._preferences.enabled
                    or self._observed_preferences != self._preferences):
                return DecodePlan()
            plan = next((row.plan() for row in self._devices
                         if row.id == self._preferences.device_id and row.available), DecodePlan())
            if max(self._blocked.get(plan.fingerprint + ':' + capability, 0),
                   self._blocked.get(plan.fingerprint + ':', 0),
                   self._local_blocked.get(plan.fingerprint + ':' + capability, 0),
                   self._local_blocked.get(plan.fingerprint + ':', 0)) > self.clock():
                return DecodePlan()
            return plan

    def failed(self, plan: DecodePlan, reason: str, capability: str = '') -> None:
        if plan.backend != 'cuda':
            return
        with self._lock:
            try:
                with ProcessFileRLock(self.root / 'state.lock'):
                    self._load(self._preferences, force=True)
                    if self._record_failure(plan, reason, capability):
                        self._save(self._preferences)
            except OSError:
                # A missing/unwritable cache lock is as recoverable as a failed
                # cache write. Retain the local fence before handing off to CPU.
                if self._record_failure(plan, reason, capability):
                    self._reason = 'cache_unavailable'

    def _record_failure(self, plan: DecodePlan, reason: str, capability: str) -> bool:
        if plan.device_id != self._preferences.device_id or self.preferences() != self._preferences:
            return False
        current = next((row for row in self._devices if row.id == plan.device_id), None)
        if current is None or current.uuid != plan.uuid or current.driver != plan.driver:
            return False
        self._generation += 1
        scoped = reason in {'unsupported_format', 'decode_failed', 'progress_timeout'}
        self._local_blocked = self._block(self._local_blocked, plan, capability if scoped else '')
        if scoped:
            self._blocked = self._block(self._blocked, plan, capability)
        else:
            public_reason = {'device_lost': 'device_unavailable', 'capacity': 'capacity',
                             'driver_unavailable': 'driver_unavailable'}.get(reason, 'hardware_failed')
            self._devices = [replace(row, available=False, reason=public_reason)
                             if row.id == plan.device_id else row for row in self._devices]
            self._reason = public_reason
            self._next_probe = self.clock() + self.COOLDOWN
        return True

    def _block(self, blocked: dict[str, float], plan: DecodePlan, capability: str) -> dict[str, float]:
        # Only current device/driver identities can be selected. Discard stale
        # fingerprints, then coalesce per-device scopes when the shared budget
        # is full; dropping new failures would let sibling processes retry them.
        known = {plan.fingerprint}
        for row in self._devices:
            try:
                known.add(DecodePlan('cuda', row.id, row.uuid, row.driver).fingerprint)
            except ValueError:
                continue
        result = {key: until for key, until in blocked.items()
                  if until > self.clock() and key.partition(':')[0] in known}
        prefix = plan.fingerprint + ':'
        key = prefix if prefix in result else prefix + capability
        if key not in result and len(result) >= 64:
            collapsed: dict[str, float] = {}
            for old, until in result.items():
                device = old.partition(':')[0] + ':'
                collapsed[device] = max(collapsed.get(device, 0), until)
            result = collapsed
            key = prefix
        result[key] = self.clock() + self.COOLDOWN
        return result

    def public(self) -> dict[str, Any]:
        self.refresh()
        with self._lock:
            return {'preferences': asdict(self._preferences), 'devices': [row.public() for row in self._devices],
                    'pending': self._pending, 'status': {
                        'phase': 'checking' if self._pending else 'ready' if self._observed_preferences == self._preferences and any(row.available and row.id == self._preferences.device_id
                            for row in self._devices) and self._preferences.enabled else 'software',
                        'reason': self._reason, 'next_probe_in_ms': max(0, round((self._next_probe - self.clock()) * 1000))}}

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with ProcessFileRLock(self.root / 'preferences.lock'):
            current = self.preferences()
            target = current.patch(patch)
            with self._lock:
                known = {row.id for row in self._devices}
            if target.device_id is not None and target.device_id != current.device_id and target.device_id not in known:
                raise ValueError('select a discovered GPU')
            self.settings.patch_services({'hardware_decode': asdict(target)})
        self.refresh()
        return self.public()

    def close(self) -> None:
        self._closed.set()
        close = getattr(self.probe, 'close', None)
        if close is not None:
            close()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3)
            if thread.is_alive():
                raise RuntimeError('hardware probe cleanup is unfinished')
