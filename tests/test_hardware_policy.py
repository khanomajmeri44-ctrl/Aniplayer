"""Reject unsafe device selections and preserve explicit software defaults."""
import pytest
from ab_monitor.playback.hardware_policy import DecodePlan, HardwareDevice, HardwarePreferences


def test_policy_requires_real_boolean_and_selected_stable_device():
    current = HardwarePreferences()
    assert current.patch({'enabled': True, 'device_id': 'pci:0000:01:00.0'}).enabled
    for patch in ({'enabled': 1}, {'enabled': 'false'}, {'device_id': '../driver'},
                  {'device_id': '-hwaccel evil'}, {'other': True}, {'enabled': True}):
        with pytest.raises(ValueError):
            current.patch(patch)
    selected = current.patch({'enabled': True, 'device_id': 'pci:0000:01:00.0'})
    assert selected.patch({'enabled': False}).device_id == 'pci:0000:01:00.0'
    assert selected.patch({'enabled': False, 'device_id': None}) == current


def test_device_plan_pins_actual_uuid_not_stale_cuda_ordinal():
    device = HardwareDevice(id='pci:0000:01:00.0', label='Example GPU', available=True,
                            uuid='GPU-12345678-1234-1234-1234-123456789abc', driver='580.1')
    plan = device.plan()
    assert plan.backend == 'cuda'
    assert plan.input_args == ('-hwaccel', 'cuda', '-hwaccel_device', '0')
    assert plan.environment == {'CUDA_VISIBLE_DEVICES': 'GPU-12345678-1234-1234-1234-123456789abc'}
    assert plan.fingerprint != DecodePlan().fingerprint
    assert DecodePlan().input_args == ()
    assert DecodePlan().environment == {}
    assert not HardwareDevice(id=device.id, label='Unavailable').plan().input_args


def test_hardware_identity_does_not_accept_executable_or_unvalidated_uuid():
    for identifier in ('/dev/nvidia0', 'pci:0000:01:00.0;shutdown', 'auto', ''):
        with pytest.raises(ValueError):
            HardwareDevice(id=identifier, label='Bad')
    with pytest.raises(ValueError):
        HardwareDevice(id='pci:0000:01:00.0', label='Bad', available=True, uuid='0,1')


@pytest.mark.parametrize('driver', ['unexpected', None, 5])
def test_software_plan_rejects_noncanonical_driver(driver):
    with pytest.raises(ValueError):
        DecodePlan(driver=driver)
