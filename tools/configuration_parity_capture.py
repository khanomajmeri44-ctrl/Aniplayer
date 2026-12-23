"""Capture only the untouched configuration owner, with explicit source provenance."""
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
    from configuration_parity_scenarios import scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('configuration_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target
    assert core.AppSettingsStore.update_from_payload.__module__ == spec.name, 'Select untouched configuration owner'
    with tempfile.TemporaryDirectory(prefix='configuration-parity-') as temporary:
        result = scenarios(core, core.AppSettingsStore, Path(temporary))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    print(f'Captured {len(result)} configuration observations from {target}')


if __name__ == '__main__':
    main()
