"""Capture effective configuration from the actual untouched old owner."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = args.source_root.resolve()
    sys.path[:0] = [str(source / 'backend'), str(Path(__file__).resolve().parents[1] / 'tests')]
    from effective_configuration_parity_scenarios import (
        ai_probe_scenarios,
        legacy_factory,
        legacy_probe_factory,
        scenarios,
    )
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('effective_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target
    assert core.Monitor.apply_service_settings.__module__ == spec.name
    import inspect
    assert 'invalidate_proxy_config_cache' in inspect.getsource(core.Monitor.apply_service_settings), 'Select untouched rule owner'
    with tempfile.TemporaryDirectory() as folder:
        result = scenarios(core, legacy_factory(core), core.Settings, core.AppSettingsStore, Path(folder))
    result.update(ai_probe_scenarios(legacy_probe_factory(core)))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    print(f'Captured {len(result)} effective configuration observations from {target}')


if __name__ == '__main__':
    main()
