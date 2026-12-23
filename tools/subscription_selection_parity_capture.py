"""Read the original implementation, verifying import source and non-facade ownership."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source-root", required=True)
    p.add_argument("--output", required=True)
    args = p.parse_args()
    root = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(author / "backend"), str(root / "backend"), str(author / "tests")]
    from subscription_selection_parity_scenarios import observations

    source = root / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("original_subscription_selection", source)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    assert "score +=" in inspect.getsource(core.Monitor.score_group_items), "Refuse migrated facade"

    def make(inputs):
        core.time = SimpleNamespace(time=inputs.epoch)
        owner = core.Monitor.__new__(core.Monitor)
        owner.app_settings = SimpleNamespace(private_payload=inputs.private)
        owner.settings = SimpleNamespace(ab_config=inputs.path, ab_db=inputs.path)
        owner.ab_read_model = SimpleNamespace(rss_items=inputs.rss, bangumi_items=inputs.bangumi)
        owner.rss = SimpleNamespace(feed_items=inputs.feed)
        owner.ai_client = lambda: inputs
        core.sqlite_rows = lambda path, query: inputs.rss() if "rssitem" in query else inputs.bangumi()
        return owner, core

    result = observations(make)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} old selection observations from {source}")


if __name__ == "__main__":
    main()
