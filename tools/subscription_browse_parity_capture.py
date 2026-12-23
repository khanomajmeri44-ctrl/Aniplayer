"""Freeze real original browse logic; refuse facade replay."""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
import threading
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
    from subscription_browse_parity_scenarios import observations

    source = root / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("original_subscription_browse", source)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    assert "rating_state" in inspect.getsource(core.Monitor.enrich_mikan_cards), "Refuse migrated facade"

    def make(inputs):
        class Thread:
            def __init__(self, target, args, daemon):
                assert daemon is True
                self.target, self.args = target, args

            def start(self):
                inputs.start(lambda: self.target(*self.args))

        core.threading = SimpleNamespace(Thread=Thread)
        owner = core.Monitor.__new__(core.Monitor)
        owner.mikan = SimpleNamespace(
            **{
                name: (lambda *a, _name=name, **k: inputs.call(_name, *a, **k))
                for name in [
                    "detail",
                    "calendar",
                    "search",
                    "hydrate_detail_bangumi_from_cache",
                    "prefetch_cards",
                    "prefetch_calendar_assets",
                ]
            }
        )
        owner.rss = SimpleNamespace(feed_items=lambda *a, **k: inputs.call("feed_items", *a, **k))
        owner.cache = inputs
        owner.subscription_selection = inputs.selection
        owner.prefetch_lock = threading.Lock()
        owner.prefetching_keys = set()
        return owner

    result = observations(make)
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} genuine old browse observations from {source}")


if __name__ == "__main__":
    main()
