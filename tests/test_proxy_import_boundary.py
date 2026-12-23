"""Web/Worker imports must not initialize optional proxy.py process resources."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('target', [
    'ab_monitor.services.builtin_proxy', 'ab_monitor.main', 'ab_monitor.worker', 'runtime',
])
def test_application_import_does_not_initialize_proxy_plugin(target):
    program = '''
import importlib, importlib.abc, sys
class RejectProxy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname == 'proxy' or fullname.startswith('proxy.'):
            raise AssertionError('proxy.py imported by application: ' + fullname)
sys.meta_path.insert(0, RejectProxy())
if sys.argv[1] == 'runtime':
    import tempfile
    from dataclasses import replace
    from pathlib import Path
    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                         legacy_module=Path(sys.argv[2])/'ab_bangumi_monitor.py',
                         upload_dir=root/'uploads', app_releases_dir=root/'app-releases')
        runtime = build_runtime(config, compatibility=False)
        runtime.close()
else:
    importlib.import_module(sys.argv[1])
assert not any(name == 'proxy' or name.startswith('proxy.') for name in sys.modules)
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'backend')
    completed = subprocess.run([sys.executable, '-c', program, target, str(ROOT)],
                               cwd=ROOT, env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_optional_proxy_child_retains_environment_contract():
    from ab_monitor import proxy_guard
    from ab_monitor.proxy_contract import BLOCK_PRIVATE_ENV, CREDFILE_ENV, FILTERED_HOSTS_ENV
    from ab_monitor.services import builtin_proxy
    assert CREDFILE_ENV == proxy_guard.CREDFILE_ENV == builtin_proxy.CREDFILE_ENV
    assert FILTERED_HOSTS_ENV == proxy_guard.FILTERED_HOSTS_ENV == builtin_proxy.FILTERED_HOSTS_ENV
    assert BLOCK_PRIVATE_ENV == proxy_guard.BLOCK_PRIVATE_ENV
