"""Behavior and ownership gates for the independently owned pure rules."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def test_pure_rules_replay_actual_legacy_behavior_without_loading_core(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ab_monitor.rules import episodes, installments, paths, sources
    from rules_parity_scenarios import RULE_NAMES, scenarios

    namespace = SimpleNamespace(**{name: getattr(module, name) for module in [episodes, installments, paths, sources]
                                   for name in RULE_NAMES if hasattr(module, name)})
    fixture = json.loads((Path(__file__).parent / 'fixtures/rules_parity_transcript.json').read_text())
    assert scenarios(namespace, tmp_path) == fixture


def test_rules_are_independent_in_clean_subprocess(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from test_pure_rules_domain import test_pure_rules_replay_actual_legacy_behavior_without_loading_core
test_pure_rules_replay_actual_legacy_behavior_without_loading_core(Path(sys.argv[1]))
from ab_monitor.rules import episodes
assert Path(inspect.getfile(episodes)).resolve() == Path(sys.argv[2]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
'''
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'backend'), str(root / 'tests')]))
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/rules/episodes.py')],
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_real_runtime_binds_pure_rules_directly(tmp_path: Path) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.rules import episodes, installments, sources
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert runtime.source_rules.rejections is sources.item_requirement_rejections
        assert runtime.source_rules.quality is sources.source_quality_score
        assert runtime.source_rules.episode is episodes.extract_episode_number
        assert runtime.duplicate_episodes.extract_episode is episodes.extract_episode_number
        assert runtime.media_catalog.provider_identity is installments.provider_installment_identity
        assert runtime.duplicate_episodes.extract_episode('Demo [12.5]') == 12.5
    finally:
        runtime.close()
