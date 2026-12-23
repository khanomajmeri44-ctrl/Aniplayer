"""Use the real selector with controlled native boundaries and a fake clock."""
import threading
import time
from dataclasses import replace

import pytest
from ab_monitor.playback.hardware_policy import HardwareDevice
from ab_monitor.playback.hardware_runtime import HardwareRuntime

DEVICE = HardwareDevice(id='pci:0000:01:00.0', label='Example GPU', available=True,
                        uuid='GPU-12345678-1234-1234-1234-123456789abc', driver='580.1')


def settle(owner):
    deadline = time.monotonic() + 2
    while owner.public()['pending'] and time.monotonic() < deadline:
        threading.Event().wait(0.005)
    assert not owner.public()['pending']


class Store:
    def __init__(self):
        self.services = {'unrelated': 'preserved'}

    def private_payload(self):
        return {'services': dict(self.services)}

    def patch_services(self, patch):
        self.services.update(patch)


def test_background_single_flight_never_blocks_plan_or_repeats_failed_probe(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def probe(selected):
        calls.append(selected)
        entered.set()
        assert release.wait(2)
        return [DEVICE]
    store = Store()
    owner = HardwareRuntime(store, probe=probe, state_root=tmp_path)
    try:
        owner.refresh()
        assert entered.wait(1)
        for _ in range(100):
            assert owner.plan().backend == 'software'
            owner.refresh()
        assert len(calls) == 1
        release.set()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        plan = owner.plan()
        assert plan.backend == 'cuda'
        owner.failed(plan, 'device_lost')
        for _ in range(100):
            assert owner.plan().backend == 'software'
            owner.refresh()
        assert len(calls) <= 2
        assert store.services['unrelated'] == 'preserved'
    finally:
        release.set()
        owner.close()


def test_only_selected_gpu_and_admin_save_validation(tmp_path):
    store = Store()
    other = HardwareDevice(id='pci:0000:02:00.0', label='Other GPU', available=True,
                           uuid='GPU-22345678-1234-1234-1234-123456789abc')
    owner = HardwareRuntime(store, probe=lambda selected: [DEVICE, other], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        with pytest.raises(ValueError):
            owner.update({'enabled': True, 'device_id': 'pci:0000:03:00.0'})
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        assert owner.plan().device_id == DEVICE.id
        owner.failed(owner.plan(), 'device_lost')
        assert owner.plan().backend == 'software'
        assert owner.public()['preferences'] == {'enabled': True, 'device_id': DEVICE.id}
        owner.update({'enabled': False})
        assert owner.plan().backend == 'software'
    finally:
        owner.close()


def test_late_success_cannot_erase_failure_cooldown(tmp_path):
    entered, release = threading.Event(), threading.Event()
    now = [100.0]
    blocking = [False]
    def probe(selected):
        if blocking[0]:
            entered.set()
            assert release.wait(2)
        return [DEVICE]
    store = Store()
    owner = HardwareRuntime(store, probe=probe, state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        plan = owner.plan()
        now[0] += 61
        blocking[0] = True
        owner.refresh()
        assert entered.wait(1)
        owner.failed(plan, 'device_lost')
        release.set()
        settle(owner)
        assert owner.plan().backend == 'software'
        assert owner.public()['status']['next_probe_in_ms'] > 0
    finally:
        release.set()
        owner.close()


@pytest.mark.parametrize('contents', ['[]', 'null', '{"devices":false}', 'not-json'])
def test_corrupt_shared_cache_keeps_cpu_available(tmp_path, contents):
    (tmp_path / 'capabilities.json').write_text(contents)
    owner = HardwareRuntime(Store(), probe=lambda selected: [], state_root=tmp_path)
    try:
        assert owner.plan().backend == 'software'
        settle(owner)
    finally:
        owner.close()


@pytest.mark.parametrize('reason', ['unsupported_format', 'decode_failed', 'progress_timeout'])
def test_unsupported_format_does_not_disable_other_hardware_capabilities(tmp_path, reason):
    store = Store()
    owner = HardwareRuntime(store, probe=lambda selected: [DEVICE], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        owner.failed(owner.plan('h264-high10'), reason, 'h264-high10')
        assert owner.plan('h264-high10').backend == 'software'
        assert owner.plan('hevc-main10').backend == 'cuda'
    finally:
        owner.close()


def test_capability_cooldown_does_not_follow_selection_to_another_gpu(tmp_path):
    other = HardwareDevice(id='pci:0000:02:00.0', label='Other GPU', available=True,
                           uuid='GPU-22345678-1234-1234-1234-123456789abc')
    owner = HardwareRuntime(Store(), probe=lambda selected: [DEVICE, other], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        owner.failed(owner.plan('h264'), 'unsupported_format', 'h264')
        owner.update({'device_id': other.id})
        settle(owner)
        assert owner.plan('h264').device_id == other.id
    finally:
        owner.close()


def test_other_runtime_late_probe_cannot_overwrite_shared_failure(tmp_path):
    entered, release = threading.Event(), threading.Event()
    now = [100.0]
    store = Store()
    first = HardwareRuntime(store, probe=lambda selected: [DEVICE], state_root=tmp_path, clock=lambda: now[0])
    def delayed(selected):
        entered.set()
        assert release.wait(2)
        return [DEVICE]
    second = HardwareRuntime(store, probe=delayed, state_root=tmp_path, clock=lambda: now[0])
    try:
        first.refresh()
        settle(first)
        first.update({'enabled': True, 'device_id': DEVICE.id})
        settle(first)
        plan = first.plan()
        now[0] += 61
        second.refresh()
        assert entered.wait(1)
        first.failed(plan, 'device_lost')
        release.set()
        settle(second)
        now[0] += 1.1
        assert second.plan().backend == first.plan().backend == 'software'
    finally:
        release.set()
        first.close()
        second.close()


def test_failed_cache_write_cannot_restore_stale_healthy_plan(tmp_path, monkeypatch):
    now = [100.0]
    owner = HardwareRuntime(Store(), probe=lambda selected: [DEVICE], state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        def cannot_save(preferences):
            raise OSError('read-only derived cache')
        monkeypatch.setattr(owner, '_save', cannot_save)
        owner.failed(owner.plan(), 'device_lost')
        now[0] += 1.1
        assert owner.plan().backend == 'software'
    finally:
        owner.close()


def test_old_driver_attempt_cannot_disable_a_new_observed_plan(tmp_path):
    now = [100.0]
    current = [DEVICE]
    owner = HardwareRuntime(Store(), probe=lambda selected: current, state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        old = owner.plan()
        current[0] = replace(DEVICE, driver='new-driver')
        now[0] += 61
        owner.refresh()
        settle(owner)
        assert owner.plan().driver == 'new-driver'
        owner.failed(old, 'device_lost')
        assert owner.plan().driver == 'new-driver'
    finally:
        owner.close()


def test_failed_cache_lock_keeps_cpu_handoff_available(tmp_path):
    owner = HardwareRuntime(Store(), probe=lambda selected: [DEVICE], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        plan = owner.plan()
        (tmp_path / 'state.lock').unlink()
        (tmp_path / 'state.lock').mkdir()
        owner.failed(plan, 'device_lost')
        assert owner.plan().backend == 'software'
        assert owner.public()['status']['reason'] == 'cache_unavailable'
    finally:
        owner.close()


def test_capability_cooldown_overflow_remains_shared_and_bounded(tmp_path):
    now = [100.0]
    store = Store()
    other = replace(DEVICE, id='pci:0000:02:00.0', uuid='GPU-22345678-1234-1234-1234-123456789abc')
    first = HardwareRuntime(store, probe=lambda selected: [DEVICE, other], state_root=tmp_path, clock=lambda: now[0])
    second = HardwareRuntime(store, probe=lambda selected: [DEVICE, other], state_root=tmp_path, clock=lambda: now[0])
    try:
        first.refresh()
        settle(first)
        first.update({'enabled': True, 'device_id': DEVICE.id})
        settle(first)
        plan = first.plan()
        for index in range(100):
            first.failed(plan, 'unsupported_format', f'format-{index}')
        assert len(first._blocked) <= 64 and len(first._local_blocked) <= 64
        second.refresh()
        settle(second)
        assert second.plan('format-99').backend == 'software'
        assert second.plan('format-0').backend == 'software'
        first.update({'device_id': other.id})
        settle(first)
        assert first.plan('format-99').device_id == other.id
        now[0] += 61
        first.update({'device_id': DEVICE.id})
        settle(first)
        assert first.plan('format-99').backend == 'cuda'
    finally:
        first.close()
        second.close()


def test_old_probe_exception_cannot_delay_new_selected_device(tmp_path):
    now = [100.0]
    entered, release = threading.Event(), threading.Event()
    failing = [False]
    calls = []
    other = replace(DEVICE, id='pci:0000:02:00.0', uuid='GPU-22345678-1234-1234-1234-123456789abc')
    def probe(selected):
        calls.append(selected)
        if failing[0]:
            entered.set()
            assert release.wait(2)
            failing[0] = False
            raise OSError('old device probe failed')
        return [DEVICE, other]
    owner = HardwareRuntime(Store(), probe=probe, state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        now[0] += 61
        failing[0] = True
        owner.refresh()
        assert entered.wait(1)
        owner.update({'device_id': other.id})
        release.set()
        settle(owner)
        assert owner.plan().device_id == other.id
        assert calls[-1] == other.id
    finally:
        release.set()
        owner.close()


def test_disabled_playback_does_not_probe_but_admin_inventory_reports_available(tmp_path):
    calls = []
    def probe(selected):
        calls.append(selected)
        return [DEVICE]
    owner = HardwareRuntime(Store(), probe=probe, state_root=tmp_path)
    try:
        for _ in range(100):
            assert owner.plan().backend == 'software'
        assert calls == []
        settle(owner)
        assert owner.public()['devices'][0]['available'] is True
        assert owner.public()['preferences'] == {'enabled': False, 'device_id': None}
    finally:
        owner.close()


def test_old_unselected_cache_cannot_suppress_policy_independent_admission(tmp_path):
    import json
    from dataclasses import asdict
    calls = []
    (tmp_path / 'capabilities.json').write_text(json.dumps({'at': 100, 'preferences': {'enabled': False, 'device_id': None},
        'devices': [asdict(replace(DEVICE, available=False, reason='not_selected'))], 'reason': 'unavailable'}))
    def probe(selected):
        calls.append(selected)
        return [DEVICE]
    owner = HardwareRuntime(Store(), probe=probe, state_root=tmp_path, clock=lambda: 100)
    try:
        settle(owner)
        assert calls == [None]
        assert owner.public()['devices'][0]['available'] is True
    finally:
        owner.close()


@pytest.mark.parametrize(('failure', 'public_reason'), [('capacity', 'capacity'), ('device_lost', 'device_unavailable'),
    ('driver_unavailable', 'driver_unavailable'), ('private /server/path', 'hardware_failed')])
def test_runtime_failure_preserves_a_finite_public_reason(tmp_path, failure, public_reason):
    owner = HardwareRuntime(Store(), probe=lambda selected: [DEVICE], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        owner.failed(owner.plan(), failure)
        assert owner.public()['devices'][0]['reason'] == public_reason
    finally:
        owner.close()


@pytest.mark.parametrize('companion', [replace(DEVICE, id='pci:0000:02:00.0', available=False, reason='device_assigned'),
    replace(DEVICE, id='pci:0000:02:00.0', available=True, reason='available')])
def test_legacy_unselected_inventory_with_other_device_still_gets_admission(tmp_path, companion):
    import json
    from dataclasses import asdict
    calls = []
    (tmp_path / 'capabilities.json').write_text(json.dumps({'at': 100, 'preferences': {'enabled': False, 'device_id': None},
        'devices': [asdict(replace(DEVICE, available=False, reason='not_selected')), asdict(companion)], 'reason': 'unavailable'}))
    def probe(selected):
        calls.append(selected)
        return [DEVICE, companion]
    owner = HardwareRuntime(Store(), probe=probe, state_root=tmp_path, clock=lambda: 100)
    try:
        settle(owner)
        assert calls == [None]
        assert owner.public()['devices'][0]['available']
    finally:
        owner.close()


def test_legacy_actual_failure_keeps_cooldown_even_with_unselected_companion(tmp_path):
    import json
    from dataclasses import asdict
    calls = []
    store = Store()
    store.services['hardware_decode'] = {'enabled': True, 'device_id': DEVICE.id}
    companion = replace(DEVICE, id='pci:0000:02:00.0', available=False, reason='not_selected')
    (tmp_path / 'capabilities.json').write_text(json.dumps({'at': 100, 'preferences': store.services['hardware_decode'],
        'devices': [asdict(replace(DEVICE, available=False, reason='hardware_failed')), asdict(companion)], 'reason': 'hardware_failed'}))
    def probe(selected):
        calls.append(selected)
        return [DEVICE]
    owner = HardwareRuntime(store, probe=probe, state_root=tmp_path, clock=lambda: 100)
    try:
        assert owner.plan().backend == 'software'
        settle(owner)
        assert calls == []
        assert owner.public()['status']['next_probe_in_ms'] > 0
    finally:
        owner.close()


def test_available_other_gpu_cannot_mask_selected_device_failure_reason(tmp_path):
    other = replace(DEVICE, id='pci:0000:02:00.0', uuid='GPU-22345678-1234-1234-1234-123456789abc', reason='available')
    failed = replace(DEVICE, available=False, reason='video_library_missing')
    owner = HardwareRuntime(Store(), probe=lambda selected: [failed, other], state_root=tmp_path)
    try:
        owner.refresh()
        settle(owner)
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        status = owner.public()
        assert status['status']['phase'] == 'software'
        assert status['status']['reason'] == 'video_library_missing'
        assert status['devices'][1]['available'] is True
        assert owner.plan().backend == 'software'
    finally:
        owner.close()


def test_budget_deferred_gpu_keeps_same_verified_identity_usable(tmp_path):
    now = [100.0]
    rows = [[DEVICE]]
    store = Store()
    store.services['hardware_decode'] = {'enabled': True, 'device_id': DEVICE.id}
    owner = HardwareRuntime(store, probe=lambda selected: rows[0], state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        assert owner.plan().backend == 'cuda'
        rows[0] = [replace(DEVICE, available=False, reason='probe_deferred')]
        now[0] += 61
        owner.refresh()
        settle(owner)
        assert owner.plan().backend == 'cuda'
        # A changed driver is a different capability; never carry it forward.
        rows[0] = [replace(rows[0][0], driver='581.2')]
        now[0] += 61
        owner.refresh()
        settle(owner)
        assert owner.plan().backend == 'software'
    finally:
        owner.close()


def test_playback_deferral_keeps_verified_gpu_and_does_not_restart_or_cool_it_down(tmp_path):
    from ab_monitor.playback.hardware_probe_diagnostics import HardwareProbeDeferred
    now = [100.0]
    active = [False]
    calls = []
    def probe(selected):
        calls.append(selected)
        if active[0]:
            raise HardwareProbeDeferred()
        return [DEVICE]
    store = Store()
    owner = HardwareRuntime(store, probe=probe, state_root=tmp_path, clock=lambda: now[0])
    try:
        owner.refresh()
        settle(owner)
        active[0] = True
        owner.update({'enabled': True, 'device_id': DEVICE.id})
        settle(owner)
        assert owner.plan().backend == 'cuda'
        assert owner.public()['status']['reason'] == 'playback_active'
        count = len(calls)
        for _ in range(1000):
            assert owner.plan().backend == 'cuda'
            owner.refresh()
        assert len(calls) == count
        assert 0 < owner.public()['status']['next_probe_in_ms'] <= 5000
        # A real device failure still wins while optional checking yields.
        owner.failed(owner.plan(), 'device_lost')
        assert owner.plan().backend == 'software'
        assert owner.public()['status']['next_probe_in_ms'] == 60_000
    finally:
        owner.close()
