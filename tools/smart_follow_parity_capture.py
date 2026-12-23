"""Capture actual original wait queue behavior, refusing migrated forwarders."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(author / "backend"), str(root / "backend"), str(author / "tests")]
    from smart_follow_parity_scenarios import observations

    source = root / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("original_smart_follow_core", source)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    assert "self.save_smart_follow_queue" in inspect.getsource(core.Monitor.process_smart_follow_queue), (
        "Refuse migrated facade"
    )

    def make(cache, clock, subscribe, requirements, filters, begin):
        core.now_iso = clock.iso
        core.time = SimpleNamespace(time=clock.epoch)
        core._begin_domain_commit = begin
        owner = core.Monitor.__new__(core.Monitor)
        owner.cache = cache
        owner.subscribe_mikan_payload = subscribe
        owner.follow_requirements_default = requirements
        owner.default_rss_filters = filters
        return owner

    result = observations(make)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} original queue observations from {source}")


if __name__ == "__main__":
    main()
