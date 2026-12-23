#!/usr/bin/env python3
"""Capture the pre-migration BangumiClient behavior transcript.

在迁移前的基线上运行: 把 metadata_parity_scenarios 的每个场景跑过旧
BangumiClient(opener 层桩), 记录请求序列/返回值/缓存落盘, 写入
tests/fixtures/metadata_parity_transcript.json 作为锁定基线。
迁移后的新服务必须逐字节复现这份清单(tests/test_metadata_domain.py 回放)。

旧实现被门面替换后本工具会拒绝运行 - 清单是基线快照, 不是可再生的当前态。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from metadata_parity_scenarios import (  # noqa: E402
    CACHE_TTL_SECONDS,
    RETRIES,
    RETRY_DELAY_SECONDS,
    ScenarioKit,
    scenarios,
)


def main() -> int:
    os.environ["AB_MONITOR_BGM_API"] = "https://api.bgm.tv"
    os.environ["AB_MONITOR_BGM_RETRIES"] = str(RETRIES)
    os.environ["AB_MONITOR_BGM_RETRY_DELAY"] = str(RETRY_DELAY_SECONDS)
    os.environ["AB_MONITOR_CACHE_TTL"] = str(CACHE_TTL_SECONDS)
    os.environ["AB_MONITOR_FETCH_EPISODE_DETAIL"] = "1"
    import ab_bangumi_monitor as core

    probe = core.BangumiClient(core.Settings.from_env(), core.JsonCache(Path(tempfile.mkdtemp()) / "probe.json"))
    if not hasattr(probe, "_swr_inflight"):
        print("legacy BangumiClient implementation is gone; transcript stays as the locked baseline")
        return 2

    transcript: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name, driver in scenarios():
            os.environ["AB_MONITOR_FETCH_EPISODE_DETAIL"] = "0" if name in {"episodes_fetch_disabled"} else "1"
            settings = core.Settings.from_env()
            cache = core.JsonCache(Path(tmp) / f"{name}.json")
            client = core.BangumiClient(settings, cache)
            kit = ScenarioKit(cache, client)
            outcome = driver(client, kit)
            transcript[name] = {"requests": kit.calls, "outcome": outcome}

    target = ROOT / "tests" / "fixtures" / "metadata_parity_transcript.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(transcript, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    print(f"captured {len(transcript)} scenarios -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
