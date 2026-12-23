"""Regression coverage for the legacy media forwarding contracts."""
import ast
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECK = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
CORE = "ab_bangumi_monitor.py"
SOURCE = (ROOT / CORE).read_text()


def rewrite(tmp_path: Path, name: str, *, move_to_module: bool = False) -> None:
    tree = ast.parse(SOURCE)
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Monitor")
    body, node = next(
        (body, statement)
        for body in (tree.body, owner.body)
        for statement in body
        if name in CHECK["bound_names"](statement)
    )
    body.remove(node)
    if move_to_module:
        assert body is owner.body
        tree.body.append(node)
    (tmp_path / CORE).write_text(ast.unparse(tree))


@pytest.mark.parametrize(
    ("group", "name"),
    [
        ("playback", "video_metadata"),
        ("playback", "video_cache_key"),
        ("font", "subtitle_font_entries"),
        ("font", "FONT_ARCHIVE_EXTENSIONS"),
        ("embedded", "embedded_font_attachments"),
        ("embedded", "subtitle_track_role"),
        ("embedded", "FONT_ATTACHMENT_CODECS"),
        ("embedded", "resolve_subtitle_for_transcode"),
        ("embedded", "download_opensubtitles_payload"),
        ("subtitle_rules", "ass_to_vtt"),
        ("transcode_rules", "TRANSCODE_PROFILES"),
    ],
)
def test_deleting_a_public_delegate_fails_its_domain_check(tmp_path, group, name):
    check = CHECK[f"{group}_ownership_violations"]
    assert check(ROOT) == []
    rewrite(tmp_path, name)
    assert any("missing" in msg and name in msg for msg in check(tmp_path))


@pytest.mark.parametrize(
    ("group", "name"),
    [
        ("transcode_store", "read_transcode_status"),
        ("transcode_write", "write_transcode_status"),
        ("transcode_lifecycle", "start_transcode_payload"),
        ("playback", "video_payload"),
    ],
)
def test_right_body_in_wrong_scope_cannot_satisfy_class_contract(tmp_path, group, name):
    rewrite(tmp_path, name, move_to_module=True)
    assert any(name in msg for msg in CHECK[f"{group}_ownership_violations"](tmp_path))


@pytest.mark.parametrize(
    ("group", "extra"),
    [
        ("playback", "del Monitor.video_metadata"),
        ("font", "Monitor.subtitle_font_entries += extension"),
        ("transcode_store", "Monitor.read_transcode_status = stub"),
        ("transcode_write", "setattr(Monitor, 'write_transcode_status', stub)"),
        ("embedded", "Monitor.embedded_subtitle_streams, other = values"),
        ("transcode_lifecycle", "delattr(Monitor, 'start_transcode_payload')"),
        ("playback", "def override():\n    setattr(Monitor, field, stub)"),
    ],
)
def test_out_of_class_changes_and_deletions_are_rejected(tmp_path, group, extra):
    (tmp_path / CORE).write_text(SOURCE + "\n" + extra + "\n")
    assert CHECK[f"{group}_ownership_violations"](tmp_path)


def test_unrelated_partial_fixture_and_local_names_stay_independent(tmp_path):
    (tmp_path / CORE).write_text("""
class Monitor:
    def other(self):
        video_metadata = "unrelated local"
        return video_metadata

class Another:
    def read_transcode_status(self):
        pass
setattr(Monitor, "unrelated", 1)
""")
    for group in ("playback", "font", "embedded", "subtitle_rules", "transcode_rules", "transcode_store",
                  "transcode_write", "transcode_lifecycle"):
        assert CHECK[f"{group}_ownership_violations"](tmp_path) == []


def test_cli_detects_total_loss_of_facades_even_with_imports_gone(tmp_path, capsys):
    (tmp_path / "backend/ab_monitor/playback").mkdir(parents=True)
    (tmp_path / CORE).write_text("class Monitor:\n    pass\n")
    assert CHECK["main"](["--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    for name in ("video_payload", "subtitle_font_entries", "embedded_subtitle_assets", "write_transcode_status"):
        assert name in out


@pytest.mark.parametrize(
    ("group", "extra", "name"),
    [
        ("transcode_lifecycle", "def start_transcode_payload(self, payload): pass", "start_transcode_payload"),
        ("transcode_store", "read_transcode_status = other", "read_transcode_status"),
        ("font", "class Monitor:\n    FONT_EXTENSIONS = {}", "FONT_EXTENSIONS"),
        ("playback", "class Monitor:\n    pass", "Monitor"),
        ("playback", "Monitor = replacement", "Monitor"),
    ],
)
def test_extra_shadow_bindings_do_not_hide_a_valid_declaration(tmp_path, group, extra, name):
    (tmp_path / CORE).write_text(SOURCE + "\n" + extra + "\n")
    assert any(name in msg for msg in CHECK[f"{group}_ownership_violations"](tmp_path))


def test_partial_module_checks_only_the_declared_domain(tmp_path):
    (tmp_path / CORE).write_text("from example import PlaybackSourcesService as _PlaybackSourcesService\n")
    assert CHECK["playback_ownership_violations"](tmp_path)
    assert CHECK["embedded_ownership_violations"](tmp_path) == []
    assert CHECK["transcode_store_ownership_violations"](tmp_path) == []


def test_complete_tree_fails_closed_for_missing_or_unparseable_legacy_file(tmp_path):
    (tmp_path / "backend/ab_monitor/playback").mkdir(parents=True)
    assert CHECK["playback_ownership_violations"](tmp_path)
    (tmp_path / CORE).write_text("class Monitor(:\n")
    assert any("syntax" in v for v in CHECK["playback_ownership_violations"](tmp_path))


def test_remote_gates_include_every_local_boundary_rule():
    archive = runpy.run_path(str(ROOT / "tools/run_remote_backend_tests.py"))
    inputs = set(archive["ARCHIVE_FILES"])
    required = {"tools/legacy_facade_checks.py"} | {
        str(p.relative_to(ROOT)) for p in (ROOT / "tools").glob("*_boundary_rules.py")
    }
    assert required <= inputs


@pytest.mark.parametrize(
    ("source", "names"),
    [
        ("left, obj.member, *rest = values", {"left", "rest"}),
        ("registry[video_metadata] = handler", set()),
        ("registry[key].target += value", set()),
        ("del a, obj.member, seq[index]", {"a"}),
        ("for name, row[slot] in items: pass", {"name"}),
    ],
)
def test_bindings_exclude_read_only_parts_of_targets(source, names):
    assert CHECK["bound_names"](ast.parse(source).body[0]) == names


@pytest.mark.parametrize("domain", ["FONT_METHODS", "PLAYBACK_METHODS", "EMBEDDED_METHODS"])
def test_subclass_violation_is_reported_once_per_definition(domain):
    method = min(CHECK[domain])
    source = f"class ModernMonitor:\n    def {method}(self): pass\n"
    problems = CHECK["find_violations"](ROOT / "backend/ab_monitor/subclass.py", ROOT, source)
    assert len(problems) == 1 and "legacy subclass" in problems[0]


@pytest.mark.parametrize(
    "extra",
    [
        "try: pass\nexcept Exception as Monitor: pass",
        "match value:\n    case {'owner': Monitor}: pass",
        "with provider() as Monitor: pass",
    ],
)
def test_replacing_monitor_in_control_flow_is_detected(tmp_path, extra):
    (tmp_path / CORE).write_text(SOURCE + "\n" + extra + "\n")
    assert any("Monitor binding" in v for v in CHECK["playback_ownership_violations"](tmp_path))


def test_comprehension_local_and_index_lookup_are_not_shadowing(tmp_path):
    (tmp_path / CORE).write_text(SOURCE + "\nitems = [Monitor for Monitor in names]\ntable[video_payload] = handler\n")
    assert CHECK["playback_ownership_violations"](tmp_path) == []
