"""Capture original replacement history rules; reject a migrated facade."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(author / "backend"), str(root / "backend"), str(author / "tests")]
    from replacement_history_parity_scenarios import observations

    source = root / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("replacement_history_original_core", source)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    assert "self.cache.set" in inspect.getsource(core.Monitor.record_replacement_history), "Refuse migrated facade"

    def make(cache, clock):
        core.now_iso = clock.iso
        owner = core.Monitor.__new__(core.Monitor)
        owner.cache = cache
        return owner

    result = observations(make)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} genuine history observations from {source}")


if __name__ == "__main__":
    main()
