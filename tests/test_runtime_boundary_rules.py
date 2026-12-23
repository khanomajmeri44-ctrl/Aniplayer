"""Prevent the old loader or generic compatibility executor returning."""
from __future__ import annotations

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATE = runpy.run_path(str(ROOT / 'tools/check_legacy_boundaries.py'))


@pytest.mark.parametrize('source', [
    'def load_legacy_module(path):\n return __import__(path)\n',
    'from importlib.util import spec_from_file_location\n',
    'class ModernMonitor:\n pass\n',
    'def build_runtime(config):\n return config.legacy_module\n',
])
def test_old_composition_can_only_reexport_fixed_new_symbols(tmp_path, source):
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    target.write_text(source)
    check = GATE.get('runtime_cutover_ownership_violations', lambda root: [])
    assert any('composition facade' in row for row in check(tmp_path))


@pytest.mark.parametrize('source', [
    'async def proxy_legacy(request):\n return await send(request)\n',
    'async def unknown_api(request):\n return await compatibility_contract(request)\n',
    'async def unknown_api(request):\n return await client.send(request)\n',
    'async def unknown_api(request):\n callback = compatibility_contract\n return await callback(request)\n',
])
def test_unknown_api_cannot_gain_execution_capability(tmp_path, source):
    target = tmp_path / 'backend/ab_monitor/main.py'
    target.parent.mkdir(parents=True)
    target.write_text(source)
    check = GATE.get('runtime_cutover_ownership_violations', lambda root: [])
    assert any('undeclared compatibility' in row for row in check(tmp_path))


def test_real_cutover_has_no_old_loader_or_generic_executor():
    check = GATE.get('runtime_cutover_ownership_violations')
    assert check is not None
    assert check(ROOT) == []
