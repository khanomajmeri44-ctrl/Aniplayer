"""Real administrator-only settings API, persistence and origin guards."""
import time

from ab_monitor.playback.hardware_policy import HardwareDevice
from ab_monitor.playback.hardware_probe import NativeHardwareProbe
from fastapi.testclient import TestClient
from runtime_test_support import identity_for

from tests.test_proxy_settings_api import make_app

PATH = '/api/v1/settings/hardware'
DEVICE = HardwareDevice(id='pci:0000:01:00.0', label='Example GPU', available=True,
                        uuid='GPU-12345678-1234-1234-1234-123456789abc')


def snapshot(client):
    deadline = time.monotonic() + 2
    result = client.get(PATH)
    while result.json()['pending'] and time.monotonic() < deadline:
        time.sleep(0.005)
        result = client.get(PATH)
    assert result.status_code == 200 and not result.json()['pending']
    return result.json()


def test_admin_only_strict_save_and_real_persistence(tmp_path, monkeypatch):
    monkeypatch.setattr(NativeHardwareProbe, '__call__', lambda self, selected: [DEVICE])
    with TestClient(make_app(tmp_path)) as client:
        assert client.get(PATH).status_code == 401
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        off = snapshot(client)
        assert off['preferences'] == {'enabled': False, 'device_id': None}
        assert off['devices'][0]['available'] is True
        for body in ({'enabled': 1}, {'enabled': 'true'}, {'device_id': 'auto'}, {'unknown': False}, [], {}):
            assert client.put(PATH, json=body).status_code == 422
        assert client.put(PATH, json={'enabled': True}, headers={'origin': 'https://evil.example'}).status_code == 403
        before = client.app.state.runtime.repository.load_settings()['services']
        saved = client.put(PATH, json={'enabled': True, 'device_id': DEVICE.id})
        assert saved.status_code == 200
        assert snapshot(client)['preferences'] == {'enabled': True, 'device_id': DEVICE.id}
        after = client.app.state.runtime.repository.load_settings()['services']
        assert {k: v for k, v in after.items() if k != 'hardware_decode'} == before
        assert 'hardware_decode' not in client.get('/api/settings').json()['services']
        assert DEVICE.uuid not in client.get(PATH).text
        auth = identity_for(client.app.state.runtime)
        auth.create_user('manager', 'manager-password', ['settings.manage'])
        client.post('/api/auth/logout')
        client.post('/api/auth/login', json={'username': 'manager', 'password': 'manager-password'})
        assert client.get(PATH).status_code == 403
        assert client.put(PATH, json={'enabled': False}).status_code == 403
        assert client.post(PATH + '/refresh').status_code == 403
        assert 'hardware_decode' not in client.get('/api/settings').json()['services']
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/login', json={'username': 'owner', 'password': 'synthetic-password'})
        assert snapshot(client)['preferences'] == {'enabled': True, 'device_id': DEVICE.id}
        assert client.put(PATH, json={'enabled': False}).status_code == 200
        assert snapshot(client)['preferences']['enabled'] is False


def test_actual_runtime_defers_gpu_probe_while_foreground_is_active(tmp_path, monkeypatch):
    from dataclasses import replace

    from runtime_test_support import graph_for
    monkeypatch.setattr(NativeHardwareProbe, '_pci', lambda self: [replace(DEVICE, available=False, reason='not_checked')])
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        graph = graph_for(client.app.state.runtime)
        graph.playback_activity.touch()
        calls = []
        def forbidden_native(*args, **kwargs):
            calls.append(args)
            raise AssertionError('foreground must preempt native admission')
        monkeypatch.setattr(graph.hardware.probe.runner, 'run', forbidden_native)
        result = snapshot(client)
        assert result['status']['reason'] == 'playback_active'
        assert calls == []
        assert graph.hardware.probe.playback_active.__self__ is graph.playback_activity
