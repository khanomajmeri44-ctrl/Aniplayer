"""Final Runtime lifetime and real Web compatibility wiring, with old code absent."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from test_runtime_factory_domain import _config

ROOT = Path(__file__).resolve().parents[1]


def _run(program, root):
    env = dict(os.environ, PYTHONPATH=str(ROOT / 'backend'))
    result = subprocess.run([sys.executable, '-c', program, str(root)], cwd=ROOT,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_true_runtime_builds_with_old_core_absent(tmp_path):
    _run('''
import importlib.abc, sys, urllib.request
from dataclasses import replace
from pathlib import Path
class RejectOldCore(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('old core import attempted: ' + fullname)
sys.meta_path.insert(0, RejectOldCore())
from ab_monitor.config import AppConfig
from ab_monitor.runtime.factory import build_runtime
root = Path(sys.argv[1])
config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                 legacy_module=root/'absent.py', upload_dir=root/'uploads', app_releases_dir=root/'releases')
runtime = build_runtime(config, compatibility=True)
try:
    assert runtime.compatibility_ready()
    assert runtime.transcode_supervisor is not None
    with urllib.request.urlopen(runtime.compatibility_url+'/api/auth/state', timeout=3) as response:
        assert response.status == 200
        assert b'"initialized":false' in response.read()
    runtime.refresh_clients()
    assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
finally:
    runtime.close()
assert not runtime.compatibility_ready()
assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
''', tmp_path)


def test_actual_web_uses_true_independent_runtime(tmp_path):
    _run('''
import importlib.abc, sys
from dataclasses import replace
from pathlib import Path
class RejectOldCore(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('old core import attempted: ' + fullname)
sys.meta_path.insert(0, RejectOldCore())
from fastapi.testclient import TestClient
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
root = Path(sys.argv[1])
config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                 legacy_module=root/'absent.py', upload_dir=root/'uploads', app_releases_dir=root/'releases', require_worker=False)
app = create_app(config)
with TestClient(app) as client:
    assert client.get('/health/ready').json() == {'ok': True}
    assert client.get('/api/auth/state').json()['initialized'] is False
    assert client.get('/api/users').status_code == 401
    assert client.post('/api/auth/setup', json={'username':'fixture-admin', 'password':'fixture-long-password'}).status_code == 200
    users = client.get('/api/users')
    assert users.status_code == 200 and len(users.json()['users']) == 1
    assert client.get('/api/v1/jobs').status_code == 200
    assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
    runtime = app.state.runtime
    runtime.refresh_clients()
assert not runtime.compatibility_ready()
assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
''', tmp_path)


def test_client_refresh_cannot_publish_after_runtime_close(tmp_path, monkeypatch):
    from ab_monitor.runtime import assembly
    from ab_monitor.runtime.factory import build_runtime

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    original = assembly.build_clients
    entered, release = threading.Event(), threading.Event()
    candidates, errors = [], []

    def build(*args):
        candidate = original(*args)
        candidates.append(candidate)
        entered.set()
        assert release.wait(3)
        return candidate

    monkeypatch.setattr(assembly, 'build_clients', build)

    def refresh():
        try:
            runtime.refresh_clients()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=refresh)
    worker.start()
    try:
        assert entered.wait(3)
        runtime.close()
    finally:
        release.set()
        worker.join(3)
        runtime.close()
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)
    assert len(candidates) == 1 and candidates[0].metadata._swr_closed


def test_web_unknown_paths_are_terminal_and_known_contracts_are_explicit(tmp_path):
    _run('''
from dataclasses import replace
from pathlib import Path
import sys
from fastapi.testclient import TestClient
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from ab_monitor.api.compatibility_routes import EXACT_PATHS, PATTERN_PATHS
config = replace(AppConfig.from_env(), root_dir=Path(sys.argv[1]), state_db=Path(sys.argv[1])/'state.db',
                 legacy_module=Path(sys.argv[1])/'absent.py', require_worker=False,
                 upload_dir=Path(sys.argv[1])/'uploads', app_releases_dir=Path(sys.argv[1])/'releases')
app = create_app(config)
# Included feature routers may be lazy containers without a path.
# This assertion concerns the explicit root compatibility contracts;
# native feature routes have real HTTP regressions in their own modules.
paths = {route.path for route in app.routes if hasattr(route, 'path')}
assert set(EXACT_PATHS + PATTERN_PATHS) <= paths
with TestClient(app, base_url='https://fixture') as client:
    setup = client.post('/api/auth/setup', json={'username':'fixture-admin', 'password':'fixture-long-password'})
    assert setup.status_code == 200, setup.text
    assert 'Secure' in setup.headers['set-cookie']
    assert client.get('/api/auth/state').json()['authenticated'] is True
    async def forbidden(*args, **kwargs):
        raise AssertionError('unknown path reached compatibility executor')
    app.state.compat_client.send = forbidden
    for path in ['/api/not-a-contract', '/api/mikan/bangumi/not-an-id']:
        for method in ['GET', 'POST']:
            result = client.request(method, path)
            assert result.status_code == 404 and result.text == 'not found', (method, path, result.text)
        head = client.head(path)
        assert head.status_code == 404 and head.content == b''
        for method in ['PUT', 'PATCH', 'DELETE']:
            result = client.request(method, path)
            assert result.status_code == 501 and "Unsupported method ('"+method+"')" in result.text
    rejected = client.post('/api/not-a-contract', headers={'referer':'https://elsewhere/form'})
    assert rejected.status_code == 403 and rejected.json()['error'] == 'cross-origin POST rejected'
    client.cookies.clear()
    for method in ['GET', 'POST']:
        result = client.request(method, '/api/not-a-contract')
        assert result.status_code == 401
        assert result.json() == {'ok':False, 'error':'authentication required', 'auth_required':True, 'initialized':True}
''', tmp_path)


def test_closed_runtime_rejects_identity_and_configuration_writes(tmp_path):
    import pytest
    from ab_monitor.runtime.factory import build_runtime
    from runtime_test_support import identity_for

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    identity = identity_for(runtime)
    settings_before = runtime.repository.load_settings()
    runtime.close()
    with pytest.raises(InterruptedError):
        runtime.web_auth.create_first_user('late-admin', 'controlled-password')
    with pytest.raises(InterruptedError):
        runtime.configuration.patch_services({'ab_url': 'http://late.example'})
    assert not identity.has_users()
    assert runtime.repository.load_settings() == settings_before


def test_held_model_cannot_start_network_after_runtime_close(tmp_path, monkeypatch):
    import pytest
    from ab_monitor.runtime import factory
    from ab_monitor.runtime.factory import build_runtime

    requests = []

    class Transport:
        def open(self, *args, **kwargs):
            requests.append('request')
            raise AssertionError('closed runtime entered network')

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    from runtime_test_support import graph_for

    graph_for(runtime).app_settings.update_from_payload({'ai': {'enabled': True, 'api_key': 'fixture-key',
        'model': 'fixture-model', 'base_url': 'https://fixture.invalid/v1'}})
    monkeypatch.setattr(factory, 'build_purpose_opener', lambda *a, **k: Transport())
    model = runtime.research.model()
    runtime.close()
    with pytest.raises(InterruptedError, match='runtime is closing'):
        model.chat_json([])
    assert requests == []
