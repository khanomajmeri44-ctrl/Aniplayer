"""Capture identity behavior from unchanged source, never the migrated facade."""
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
    from identity_parity_scenarios import scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('identity_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target
    assert core.AuthStore.__module__ == spec.name, 'Select unchanged identity implementation'
    with tempfile.TemporaryDirectory(prefix='identity-parity-') as temporary:
        result = scenarios(core, core.AuthStore, Path(temporary))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'Captured {len(result)} identity observations from {target}')


if __name__ == '__main__':
    main()
