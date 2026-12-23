"""Capture qB provider behavior from explicitly selected unchanged source."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = args.source_root.resolve()
    sys.path[:0] = [str(source / 'backend'), str(root / 'tests')]
    from qb_parity_scenarios import Clock, scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('qb_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target.resolve()
    if hasattr(core, '_QbProviderClient'):
        raise RuntimeError('Select the unchanged old QbClient implementation')
    with tempfile.TemporaryDirectory(prefix='qb-parity-') as temp:
        def factory(config, transport):
            client = core.QbClient(config)
            client.opener = transport
            return client
        with patch.object(core.time, 'time', Clock().time), patch.object(core.secrets, 'token_hex', lambda size: 'fixture-boundary'):
            result = scenarios(factory, Path(temp))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'Captured {len(result)} qB scenarios from {target}')


if __name__ == '__main__':
    main()
