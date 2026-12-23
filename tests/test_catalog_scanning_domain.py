from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from catalog_scanning_parity_scenarios import observations

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = json.loads((ROOT / 'tests/fixtures/catalog_scanning_parity_transcript.json').read_text())


def test_catalog_scanning_has_an_independent_owner():
    assert importlib.util.find_spec('ab_monitor.catalog.scanning') is not None


@pytest.mark.parametrize('case', sorted(EXPECTED))
def test_scan_replays_original_behavior(tmp_path, case):
    from ab_monitor.catalog import scanning
    assert observations(scanning, tmp_path)[case] == EXPECTED[case]


def test_scan_reads_real_file_without_writes(tmp_path):
    from ab_monitor.catalog.scanning import scan_files
    media = tmp_path / 'Title' / 'Season 1' / 'Title [01].mkv'
    media.parent.mkdir(parents=True)
    media.write_bytes(b'original' * 300_000)
    original = media.stat()
    fingerprint = hashlib.sha256(media.read_bytes()).hexdigest()
    result = scan_files(media.parent, {})
    assert result['episodes'] == [1]
    assert result['completed_video_count'] == 1
    assert result['files'][0]['size'] == original.st_size
    assert result['files'][0]['mtime_ns'] == original.st_mtime_ns
    assert hashlib.sha256(media.read_bytes()).hexdigest() == fingerprint
    assert media.stat().st_mtime_ns == original.st_mtime_ns
    assert list(media.parent.iterdir()) == [media]


@pytest.mark.parametrize("state", ["moving", "checkingUP", "missingFiles"])
def test_full_size_qb_file_is_not_playable_before_processing_finishes(tmp_path, state):
    from ab_monitor.catalog.scanning import scan_files

    path = tmp_path / "Show [01].mkv"
    path.write_bytes(b"x" * 2_000_001)
    torrent = {"progress": 1, "state": state}
    result = scan_files(tmp_path, {str(path): torrent})
    assert result["files"][0]["qb_progress"] == 1
    assert result["completed_video_count"] == 0

    result = scan_files(tmp_path, {str(path): {**torrent, "state": "uploading"}})
    assert result["completed_video_count"] == 1


@pytest.mark.parametrize("suffix", [
    ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".m2p", ".vob", ".avi", ".divx",
    ".wmv", ".asf", ".flv", ".f4v", ".ogv", ".3gp", ".3g2", ".rm", ".rmvb", ".qt", ".mxf",
    ".MP4 ", ".mkv ",
])
def test_common_video_containers_enter_the_video_catalog(tmp_path, suffix):
    from ab_monitor.catalog.scanning import scan_files

    source = tmp_path / f"Title [01]{suffix}"
    source.write_bytes(b"x" * 2_000_001)
    result = scan_files(tmp_path, {})
    assert result["episodes"] == [1]
    assert result["completed_video_count"] == 1


def test_scanner_subprocess_rejects_legacy_imports(tmp_path):
    program = '''
import importlib.abc, sys
from pathlib import Path
class RejectLegacy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('legacy import attempted')
sys.meta_path.insert(0, RejectLegacy())
from ab_monitor.catalog.scanning import scan_files
root = Path(sys.argv[1])
path = root / 'Title [11.5].mkv'
path.write_bytes(b'x' * 2_000_001)
assert scan_files(root, {})['episodes'] == [11.5]
assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'backend')
    completed = subprocess.run([sys.executable, '-c', program, str(tmp_path)],
                               cwd=ROOT, env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_capture_pins_current_owner_and_refuses_drift(tmp_path):
    # 2026-12-03 审查更新: 扫描域绞杀迁移收尾后, capture 工具改钉新 owner
    # (ab_monitor.catalog.scanning) 的扫描函数 AST; 在库 transcript 必须与
    # 官方再生结果逐字节一致(不再有"再生被拒→夹具永久过期"的死锁),
    # 而扫描函数的任何未预期改动(指纹失配)仍然必须被拒绝。
    good = tmp_path / 'good.json'
    captured = subprocess.run([sys.executable, str(ROOT / 'tools/catalog_scanning_parity_capture.py'),
        '--source-root', str(ROOT), '--output', str(good)],
        capture_output=True, text=True)
    assert captured.returncode == 0, captured.stderr
    committed = ROOT / 'tests/fixtures/catalog_scanning_parity_transcript.json'
    assert good.read_text() == committed.read_text(), '再生 transcript 与在库夹具不一致'
    drifted_root = tmp_path / 'repo'
    (drifted_root / 'backend' / 'ab_monitor' / 'catalog').mkdir(parents=True)
    source = ROOT / 'backend' / 'ab_monitor' / 'catalog' / 'scanning.py'
    (drifted_root / 'backend' / 'ab_monitor' / 'catalog' / 'scanning.py').write_text(
        # 重命名一个被钉住的函数: AST 指纹失配必须在任何导入发生前被拒
        # (注释增删不影响指纹, 起不到篡改效果)。
        source.read_text().replace('def scan_files(', 'def drifted_scan_files('))
    bad = tmp_path / 'bad.json'
    tampered = subprocess.run([sys.executable, str(ROOT / 'tools/catalog_scanning_parity_capture.py'),
        '--source-root', str(drifted_root), '--output', str(bad)],
        capture_output=True, text=True)
    assert tampered.returncode != 0
    assert 'Refuse migrated facade' in tampered.stderr
    assert not bad.exists()
    spec = importlib.util.spec_from_file_location('scanning_archive', ROOT / 'tools/run_remote_backend_tests.py')
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    assert 'tools/catalog_scanning_parity_capture.py' in runner.ARCHIVE_FILES
    assert 'tools/catalog_scanning_boundary_rules.py' in runner.ARCHIVE_FILES


def test_legacy_scan_facade_and_runtime_bind_to_new_owner(tmp_path, monkeypatch):
    from ab_monitor.catalog import scanning
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    import ab_bangumi_monitor as core
    assert core.scan_files(None, {}) == scanning.scan_files(None, {})
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert runtime.catalog_builder.scan is scanning.scan_files
        runtime.refresh_clients()
        assert runtime.catalog_builder.scan is scanning.scan_files
    finally:
        runtime.close()


@pytest.mark.parametrize('rewrite', [
    lambda source: source.replace('return _catalog_scanning.scan_files(path, qb_by_host_path, manual_uploads)', 'return {}'),
    lambda source: source + '\nscan_files = lambda *args: {}\n',
    lambda source: source.replace('def scan_path_candidates(', 'def removed_scan_path_candidates('),
    lambda source: source + '\nif True:\n    alternate_season_names = lambda name: [name]\n',
])
def test_scanning_gate_rejects_duplicate_owner_and_raw_assembly(tmp_path, rewrite):
    sys.path.insert(0, str(ROOT / 'tools'))
    from catalog_scanning_boundary_rules import catalog_scanning_ownership_violations
    original = (ROOT / 'ab_bangumi_monitor.py').read_text()
    assert not catalog_scanning_ownership_violations(ROOT)
    assert rewrite(original) != original
    (tmp_path / 'ab_bangumi_monitor.py').write_text(rewrite(original))
    assert catalog_scanning_ownership_violations(tmp_path)


@pytest.mark.parametrize('binding', [
    'scanner = legacy.scan_files',
    'scanner = legacy.alternate_season_names',
    'scanner = legacy.scan_path_candidates',
    "scanner = getattr(legacy, 'scan_files')",
    'old = legacy\nscanner = old.scan_files',
    'def wrapped(path, rows):\n    return legacy.scan_files(path, rows)',
])
def test_modern_gate_rejects_scan_callback_escape(tmp_path, binding):
    sys.path.insert(0, str(ROOT / 'tools'))
    from check_legacy_boundaries import find_violations
    target = tmp_path / 'backend/ab_monitor/services/example.py'
    target.parent.mkdir(parents=True)
    target.write_text('import ab_bangumi_monitor as legacy\n' + binding)
    violations = find_violations(target, tmp_path)
    assert any('legacy pure rule binding' in item for item in violations), violations


def test_catalog_scan_keeps_same_title_remakes_separate(tmp_path):
    from ab_monitor.catalog.scanning import scan_path_candidates

    first = tmp_path / "Show (2003)" / "Season 1"
    second = tmp_path / "Show (2023)" / "Season 1"
    undated = tmp_path / "Show" / "Season 1"
    for folder in [first, second, undated]:
        folder.mkdir(parents=True)
    assert second not in scan_path_candidates(first)
    assert first not in scan_path_candidates(undated)
    assert second not in scan_path_candidates(undated)


def test_catalog_scan_ignores_linked_media_outside_season(tmp_path):
    from ab_monitor.catalog.scanning import scan_files

    season = tmp_path / "Library" / "Show" / "Season 1"
    season.mkdir(parents=True)
    external = tmp_path / "Private.mkv"
    external.write_bytes(b"x" * 2_000_001)
    (season / "Show E01.mkv").symlink_to(external)
    assert scan_files(season, {})["files"] == []


def test_catalog_scan_retains_a_single_unambiguous_dated_alias(tmp_path):
    from ab_monitor.catalog.scanning import scan_path_candidates

    dated = tmp_path / "Show (2023)" / "Season 1"
    undated = tmp_path / "Show" / "Season 1"
    dated.mkdir(parents=True)
    undated.mkdir(parents=True)
    assert dated in scan_path_candidates(undated)
    assert undated in scan_path_candidates(dated)
