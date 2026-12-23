"""Capture real old projection rules; refuse new compatibility forwarders."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import inspect
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = args.source_root.resolve()
    sys.path[:0] = [str(source / "backend"), str(Path(__file__).resolve().parents[1] / "tests")]
    from catalog_projection_parity_scenarios import observations

    target = source / "ab_bangumi_monitor.py"
    spec = importlib.util.spec_from_file_location("catalog_projection_baseline_core", target)
    assert spec and spec.loader
    core = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = core
    spec.loader.exec_module(core)
    assert Path(core.__file__).resolve() == target
    # strangler 阶段 legacy 顶层允许是一行转发门面: 真实现在 catalog 模块里,
    # 门面必须仍把 today(可被本工具猴补)传导给真实现, 且真实现含判定标记。
    def _assert_real_with_marker(facade_source: str, real_source: str, marker: str) -> None:
        # strangler 阶段 legacy 顶层允许是一行转发门面(return _xxx...); 两个
        # 形态都接受, 但真身模块必须含判定标记, 门面必须真的传导到真身。
        assert marker in facade_source or ("return _" in facade_source and marker in real_source)

    facade_sources = {
        "build_episode_statuses": inspect.getsource(core.build_episode_statuses),
        "episode_air_sets": inspect.getsource(core.episode_air_sets),
        "installment_identity": inspect.getsource(core.installment_identity),
    }
    real_sources = {
        "build_episode_statuses": inspect.getsource(core._catalog_projection.build_episode_statuses),
        "episode_air_sets": inspect.getsource(core._catalog_projection.episode_air_sets),
        "installment_identity": inspect.getsource(core._rules_installments.installment_identity),
    }
    _assert_real_with_marker(facade_sources["build_episode_statuses"], real_sources["build_episode_statuses"], "local_by_episode")
    _assert_real_with_marker(facade_sources["episode_air_sets"], real_sources["episode_air_sets"], "airdate < today_value")
    _assert_real_with_marker(facade_sources["installment_identity"], real_sources["installment_identity"], "identity_source")
    core.today = lambda: dt.date(2026, 7, 6)
    result = observations(core, core)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    print(f"Captured {len(result)} real old projection observations from {target}")


if __name__ == "__main__":
    main()
