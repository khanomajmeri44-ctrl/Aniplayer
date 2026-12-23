#!/usr/bin/env python3
"""Capture the pre-migration image behavior transcript.

在迁移前的基线上运行: 把 tests/image_parity_scenarios.py 的每个场景跑过旧
实现(MikanClient 图片方法 / main.py feature_image / main.py bgm_image_proxy,
桩打在共享缝上), 记录请求序列/头/超时/重试/返回/落盘, 写入
tests/fixtures/image_parity_transcript.json 作为锁定基线。迁移后的门面与新
服务必须逐字节复现这份清单(tests/test_images_domain.py 回放)。

旧实现被门面替换后本工具拒绝运行 - 清单是基线快照, 不是可再生的当前态。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from image_parity_scenarios import install_deterministic_env  # noqa: E402


def main() -> int:
    install_deterministic_env()
    import ab_bangumi_monitor as core

    if hasattr(core.MikanClient, "images"):
        print("legacy MikanClient image implementation is gone; transcript stays as the locked baseline")
        return 2

    import tempfile
    from pathlib import Path as PathType

    from image_parity_scenarios import dump, run_all

    with tempfile.TemporaryDirectory(prefix="image-parity-") as tmp:
        transcript = run_all(PathType(tmp))
    target = ROOT / "tests" / "fixtures" / "image_parity_transcript.json"
    dump(transcript, target)
    print(f"captured {len(transcript)} scenarios -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
