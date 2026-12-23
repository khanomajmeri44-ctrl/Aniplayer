"""Capture genuine legacy mapping behavior; reject migrated facade sources."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve()
    sys.path[:0] = [str(root / "backend"), str(Path(__file__).resolve().parents[1] / "tests")]
    from catalog_mapping_parity_scenarios import observations

    source = root / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("catalog_mapping_baseline_core", source)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    assert "mapped_by_name" in inspect.getsource(core.Monitor.resolve_low_confidence_episode_mappings), (
        "Refuse migrated facade"
    )

    def make(cache, settings, factory):
        monitor = core.Monitor.__new__(core.Monitor)
        monitor.cache = cache
        monitor.app_settings = SimpleNamespace(private_payload=settings)
        monitor.ai_client = factory
        monitor.ai_episode_mapping_lock = threading.Lock()
        return monitor.resolve_low_confidence_episode_mappings

    result = observations(make)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} genuine old mapping observations from {source}")


if __name__ == "__main__":
    main()
