"""Freeze actual unchanged legacy RSS behavior with source provenance checks."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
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
    from rss_parity_scenarios import Clock, scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('rss_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target.resolve()
    if hasattr(core, '_RssProviderClient'):
        raise RuntimeError('Select actual unchanged RSS implementation')

    def factory(config, cache, general, routed, waits):
        core._domain_retry_wait = waits.append
        core.build_purpose_opener = lambda settings, purpose: routed
        client = core.RssClient(config, cache)
        client.opener = general
        return client

    with patch.object(core.time, 'monotonic', Clock().monotonic):
        result = scenarios(factory)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'Captured {len(result)} RSS scenarios from {target}')


if __name__ == '__main__':
    main()
