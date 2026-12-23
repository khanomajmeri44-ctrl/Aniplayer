"""Capture a genuine legacy whole-catalog build over controlled I/O."""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import sys
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    root = Path(args.source_root).resolve()
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]/'backend'),str(root/'backend'),str(Path(__file__).resolve().parents[1]/'tests')]
    from catalog_build_parity_scenarios import observations
    source = root/'ab_bangumi_monitor.py'
    spec = importlib.util.spec_from_file_location('catalog_build_baseline_core', source)
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == source
    # strangler 阶段 legacy Monitor.build 允许是一行转发门面; 真身
    # (catalog_builder.build) 必须含判定标记, 门面必须真的传导到真身。
    facade_source = inspect.getsource(core.Monitor.build)
    real_source = inspect.getsource(core._catalog_build.CatalogBuildService._build)
    assert 'detail_candidates' in facade_source or ('catalog_builder.build' in facade_source and 'detail_candidates' in real_source), 'Refuse migrated facade'
    with tempfile.TemporaryDirectory() as directory:
        # 与 test_build_replays 的重放路径完全一致: 必须传真身 factory, 否则
        # legacy 转发门面把 AttributeError 记进夹具(与重跑结果永远对不上)。
        def build_factory(env):
            env.core = core
            from test_catalog_build_domain import make_builder
            return make_builder(env).build
        result = observations(core, Path(directory), build_factory)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)+'\n')
    print(f'Captured {len(result)} genuine legacy build observations from {source}')


if __name__ == '__main__':
    main()
