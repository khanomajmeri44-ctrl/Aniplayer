"""Capture original download behavior; reject a migrated compatibility facade."""

import hashlib
import importlib.util
import inspect
import json
import sys
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "backend"), str(root / "tests")]
from download_execution_parity_scenarios import observations  # noqa: E402

spec = importlib.util.spec_from_file_location("download_true_original", root / "ab_bangumi_monitor.py")
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)
assert Path(core.__file__).resolve() == root / "ab_bangumi_monitor.py"
assert "unique_sources" in inspect.getsource(core.Monitor.ensure_initial_downloads), "requires original owner"
patches = []


def factory(inputs):
    owner = core.Monitor.__new__(core.Monitor)
    (owner.qb, owner.rss) = (inputs.qb, inputs.rss)
    owner.default_downloader_path = inputs.path
    owner.start_background_refresh = inputs.refresh
    for name, value in [
        ("time", inputs.clock),
        ("_begin_domain_commit", inputs.begin),
        ("_check_domain_execution", inputs.checkpoint),
    ]:
        binding = patch.object(core, name, value)
        binding.start()
        patches.append(binding)
    return owner


try:
    result = observations(factory)
finally:
    for binding in reversed(patches):
        binding.stop()
out = Path(sys.argv[1])
out.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
print(
    json.dumps(
        {
            "observations": len(result),
            "source_sha256": hashlib.sha256((root / "ab_bangumi_monitor.py").read_bytes()).hexdigest(),
            "fixture_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        }
    )
)
