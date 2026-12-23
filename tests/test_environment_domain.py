from __future__ import annotations

import json
from pathlib import Path

from runtime_test_support import graph_for


def test_environment_rules_match_untouched_owner() -> None:
    from ab_monitor.configuration import environment
    from environment_parity_scenarios import scenarios

    expected = json.loads((Path(__file__).parent / 'fixtures/environment_parity_transcript.json').read_text())
    assert scenarios(environment) == expected


def test_explicit_environment_port_is_independent_of_process_env(monkeypatch) -> None:
    from ab_monitor.configuration.environment import Settings

    monkeypatch.setenv('AB_MONITOR_PORT', '9999')

    class FixtureEnvironment:
        def get(self, name, default=None):
            return {'AB_MONITOR_PORT': '12334', 'AB_MONITOR_QB_PASSWORD': 'fixture-password'}.get(name, default)

    value = Settings.from_env(environment=FixtureEnvironment())
    assert value.port == 12334 and value.qb_password == 'fixture-password'


def test_environment_service_runs_without_old_imports_or_state_io(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.configuration.environment import Settings
folder, source = sys.argv[1:]
def refuse_io(*args, **kwargs):
    raise AssertionError('environment parsing must not access state')
Path.open = refuse_io
value = Settings.from_env()
assert value.port == 12334
assert Path(inspect.getfile(Settings)).resolve() == Path(source).resolve()
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert not list(Path(folder).iterdir())
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path),
                             str(root / 'backend/ab_monitor/configuration/environment.py')],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend'), AB_MONITOR_PORT='12334'),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_actual_runtime_uses_independent_environment_owner(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.configuration.environment import Settings
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(graph_for(runtime).settings, Settings)
        assert graph_for(runtime).settings.cache_path == tmp_path / 'cache.json'
        assert graph_for(runtime).settings.auth_path == tmp_path / 'auth.json'
    finally:
        runtime.close()
