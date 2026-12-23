from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXPORTS = (
    "transcode_profile_ladder", "resolve_transcode_profile", "profile_for_height",
    "transcode_multi_variant_tiers", "transcode_variant_prefix", "video_requires_compat_transcode",
    "normalize_transcode_height", "normalize_transcode_start", "quantize_transcode_start", "safe_hls_name",
)
CONSTANTS = ("TRANSCODE_PROFILES", "TRANSCODE_PROFILE_ORDER", "TRANSCODE_ENCODE_POLICY_VERSION", "INCOMPATIBLE_AUDIO_CODECS")


def test_159_actual_original_observations_cover_every_pure_rule():
    from ab_monitor.playback import transcode_rules as rules

    original = json.loads((ROOT / "tests/fixtures/transcode_rules_original.json").read_text())
    actual = []
    for row in original:
        value = {"name": row["name"], "args": row["args"]}
        try:
            value["value"] = getattr(rules, row["name"])(*row["args"])
        except Exception as error:
            value["error"] = {"type": type(error).__name__, "message": str(error)}
        actual.append(value)
    assert len(original) == 159
    assert json.loads(json.dumps(actual)) == original
    assert set(EXPORTS) == {row["name"] for row in original}


def test_independent_child_checks_actual_source_and_no_legacy_import():
    script = """import importlib.abc,json,sys
from pathlib import Path
class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self,name,*args):
        if name in {'ab_bangumi_monitor','ab_monitor_legacy_core'}:
            raise AssertionError('legacy import '+name)
sys.meta_path.insert(0,Refuse())
from ab_monitor.playback import transcode_rules as rules
assert Path(rules.__file__).resolve()==Path(sys.argv[1])/'backend/ab_monitor/playback/transcode_rules.py'
assert rules.transcode_variant_prefix(720,rules.TRANSCODE_PROFILES['p720'],'profile',[])==['h720','profp720','encv2']
assert rules.quantize_transcode_start(121.4,4)==120
assert rules.safe_hls_name('master.m3u8')=='master.m3u8'
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & sys.modules.keys()
print(json.dumps({'legacy_loaded':False,'actual_source':True}))
"""
    child = subprocess.run([sys.executable, "-c", script, str(ROOT)], cwd=ROOT,
                           env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
                           capture_output=True, text=True, timeout=30)
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout) == {"legacy_loaded": False, "actual_source": True}


def test_profiles_keep_shared_identity_and_ladder_only_copies_public_fields():
    from ab_monitor.playback import transcode_rules as rules

    profile = rules.TRANSCODE_PROFILES["p720"]
    assert rules.resolve_transcode_profile(" P720 ", 360) == (profile, "profile")
    assert rules.resolve_transcode_profile("p720")[0] is profile
    assert rules.profile_for_height(1080) is rules.TRANSCODE_PROFILES["p1080"]
    assert rules.transcode_multi_variant_tiers(1080)[0] is profile
    ladder = rules.transcode_profile_ladder(720)
    assert [row["id"] for row in ladder] == ["p360", "p480", "p720"]
    assert ladder[-1] is not profile and "maxrate_kbps" not in ladder[-1]


def test_seek_and_keys_do_not_replace_full_source_duration_with_segments():
    from ab_monitor.playback import transcode_rules as rules

    assert rules.normalize_transcode_start(1300, 1440) == 1300
    assert rules.quantize_transcode_start(1303.99, 4) == 1300
    assert rules.normalize_transcode_start(1440, 1440) == 1436
    assert rules.quantize_transcode_start(0.5, 4) == 0
    assert rules.normalize_transcode_start(float("nan"), 1440) == 0
    assert rules.normalize_transcode_start(float("inf"), 1440) == 0
    assert rules.transcode_variant_prefix(1080, None, "legacy", []) == ["h1080"]
    assert rules.transcode_variant_prefix(720, None, "auto", rules.transcode_multi_variant_tiers(1080)) == ["auto", "t720", "t360", "encv2"]


@pytest.mark.parametrize("name", ["status.json", "ffmpeg.log", "../seg.ts", "%2e%2e%2fseg.ts", "folder\\seg.ts", "seg%00.ts"])
def test_http_hls_names_do_not_expose_private_status_or_traverse(name):
    from ab_monitor.playback import transcode_rules as rules

    with pytest.raises(ValueError):
        rules.safe_hls_name(name)


def _checker():
    spec = importlib.util.spec_from_file_location("transcode_boundaries", ROOT / "tools/check_legacy_boundaries.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    return checker


@pytest.mark.parametrize("name", EXPORTS + CONSTANTS)
def test_gate_requires_every_fixed_export_and_rejects_duplicate_owner(tmp_path, name):
    checker = _checker()
    source = (ROOT / "ab_bangumi_monitor.py").read_text()
    assert checker.transcode_rules_ownership_violations(ROOT) == []
    path = tmp_path / "ab_bangumi_monitor.py"
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if name not in checker.bound_names(node)]
    path.write_text(ast.unparse(tree))
    assert any(name in message for message in checker.transcode_rules_ownership_violations(tmp_path))
    path.write_text(source + "\n" + name + " = None\n")
    assert any(name in message for message in checker.transcode_rules_ownership_violations(tmp_path))


@pytest.mark.parametrize("name", EXPORTS + CONSTANTS)
@pytest.mark.parametrize("pattern", ["legacy.{name}", "alias = legacy.{name}\nuse(alias)",
                                    "getattr(legacy, '{name}')", "operator.attrgetter('{name}')(legacy)"])
def test_gate_rejects_old_rule_and_constant_bindings_in_composition(tmp_path, name, pattern):
    checker = _checker()
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    expression = pattern.format(name=name)
    source = "def build_runtime():\n" + "\n".join("    " + line for line in expression.splitlines())
    violations = checker.find_violations(path, tmp_path, source)
    assert any("transcode rule binding" in message for message in violations), violations


def test_gate_rejects_wrong_signature_and_wrong_delegate_arguments(tmp_path):
    checker = _checker()
    source = (ROOT / "ab_bangumi_monitor.py").read_text()
    path = tmp_path / "ab_bangumi_monitor.py"
    for mutation in (source.replace("return _transcode_rules.normalize_transcode_start(value, duration)",
                                    "return _transcode_rules.normalize_transcode_start(value, None)", 1),
                     source.replace("def safe_hls_name(name: str)", "def safe_hls_name(name: str, extra=None)", 1)):
        assert mutation != source
        path.write_text(mutation)
        assert checker.transcode_rules_ownership_violations(tmp_path)


@pytest.mark.parametrize(("source", "heights"), [
    (2160, [2160, 1080]), (1600, [1600, 1080]), (1080, [1080, 720]),
    (1072, [1072, 720]), (720, [720, 480]), (576, [576, 576]), (480, [480, 480]),
])
def test_source_automatic_tiers_follow_the_native_ceiling(source, heights):
    from ab_monitor.playback.transcode_rules import source_height_variant_tiers

    high, low = source_height_variant_tiers(source)
    assert [high["height"], low["height"]] == heights
    assert high["video_kbps"] > low["video_kbps"]
