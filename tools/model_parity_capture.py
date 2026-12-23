"""Capture the real old model provider with explicit source and import guards."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = args.source_root.resolve()
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(source / 'backend'), str(root / 'tests')]
    from model_parity_scenarios import scenarios
    target = source / 'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('model_baseline_core', target)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target.resolve()
    if hasattr(core, '_ModelProviderClient'):
        raise RuntimeError('Select unchanged real model implementation')

    def factory(settings, transport):
        core._AI_MODEL_TRACE.model = ''
        client = core.OpenAICompatClient(settings)
        current = client
        while current is not None:
            current.opener = transport
            current = current.fallback
        return client

    result = scenarios(factory, core.current_model_trace)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'Captured {len(result)} model scenarios from {target}')


if __name__ == '__main__':
    main()
