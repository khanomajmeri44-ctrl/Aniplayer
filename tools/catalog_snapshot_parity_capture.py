"""Capture the genuine pre-migration snapshot owner using controlled ports."""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = args.source_root.resolve()
    sys.path[:0] = [str(source / 'backend'), str(Path(__file__).resolve().parents[1] / 'tests')]
    from catalog_snapshot_parity_scenarios import legacy_factory, scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('catalog_snapshot_baseline_core', target)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target
    assert core.Monitor.status_snapshot.__module__ == spec.name
    assert 'copy.deepcopy' in inspect.getsource(core.Monitor.status_snapshot)
    result = scenarios(core, legacy_factory)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    print(f'Captured {len(result)} snapshot observations from {target}')


if __name__ == '__main__':
    main()
