"""Freeze catalog-scan rules at their migrated owner; reject a facade or an unexpected source revision.

2026-12-03 稳定性审查更新: 目录扫描域的绞杀迁移已收尾(测试只回放
ab_monitor.catalog.scanning 新 owner, 不再回放 legacy 核心), 但本工具仍把
AST 基线钉在 legacy ab_bangumi_monitor.py 的旧扫描函数上——SP/episode_kind
演进后指纹失配, 官方再生链路被拒, transcript 夹具冻结在 pre-SP 形状
('episode': 1 / 'kind': 'video'), 与新 owner('episode': 1.0 /
'episode_kind': 'tv')永久不一致。本版把基线改钉新 owner 的同名三函数,
保持相同的指纹防漂移语义。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import tempfile
from pathlib import Path

SCAN_NAMES = {'alternate_season_names', 'scan_path_candidates', 'scan_files'}
SCANNING_OWNER_AST_SHA256 = 'd4534c82035f99054228e2981733c7a1eca7bafcf9b207f44fb4455c6048a480'


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve()
    source = root / 'backend' / 'ab_monitor' / 'catalog' / 'scanning.py'
    tree = ast.parse(source.read_text())
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in SCAN_NAMES]
    fingerprint = hashlib.sha256(ast.dump(ast.Module(body=functions, type_ignores=[])).encode()).hexdigest()
    assert fingerprint == SCANNING_OWNER_AST_SHA256, 'Refuse migrated facade or different scan baseline'
    sys.path[:0] = [str(root / 'backend'), str(Path(__file__).resolve().parents[1] / 'tests')]
    from ab_monitor.catalog import scanning as core
    from catalog_scanning_parity_scenarios import observations
    assert Path(core.__file__).resolve() == source
    with tempfile.TemporaryDirectory() as directory:
        # macOS /var -> /private/var 符号链接会让 media-scan 的目录身份校验
        # (resolve(strict=True) != directory) 误判为扫描期间变更; 与回放测试
        # 的 pytest tmp_path(/private 前缀)保持同一解析形态。
        result = observations(core, Path(directory).resolve())
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + '\n')
    print(json.dumps({'cases': len(result), 'source': str(source),
                      'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                      'scan_ast_sha256': fingerprint}))


if __name__ == '__main__':
    main()
