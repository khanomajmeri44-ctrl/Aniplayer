"""Capture Mikan rules from an explicitly selected, unchanged old source tree."""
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
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = args.source_root.resolve()
    sys.path[:0] = [str(source / "backend"), str(root / "tests")]
    from mikan_parity_scenarios import Clock, scenarios

    target = source / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("mikan_baseline_core", target)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load the selected baseline")
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target.resolve(), "Wrong source loaded"
    if hasattr(core.MikanClient, "service"):
        raise RuntimeError("This tree already delegates catalog rules; select the unchanged 50ae4787 baseline")
    with tempfile.TemporaryDirectory(prefix="mikan-capture-") as temp:
        def factory(cache, transport, metadata):
            settings = core.Settings.from_env()
            settings.static_dir = Path(temp)
            settings.bgm_retries = 2
            settings.bgm_retry_delay_seconds = 0
            settings.bgm_timeout_seconds = 10
            settings.cache_ttl_seconds = 60
            settings.outbound_proxy = ""
            settings.proxy_config_provider = lambda: {}
            client = core.MikanClient(settings, cache, metadata)
            client.opener = transport
            client.request_gate.interval = 0
            return client

        with patch.object(core, "now_iso", Clock().iso), patch.object(core.time, "time", Clock().time):
            captured = scenarios(factory)
    args.output.write_text(json.dumps(captured, ensure_ascii=False, indent=2) + "\n")
    print(f"Captured {len(captured)} scenarios from {target}")


if __name__ == "__main__":
    main()
