from __future__ import annotations

import json
import os

from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime, probe_ai_configuration


def main() -> None:
    runtime = None
    if os.getenv("AI_DIAG_API_KEY"):
        report = probe_ai_configuration(AppConfig.from_env(), {
            "enabled": True,
            "base_url": os.getenv("AI_DIAG_BASE_URL", ""),
            "model": os.getenv("AI_DIAG_MODEL", ""),
            "api_key": os.environ["AI_DIAG_API_KEY"],
        }, os.getenv("AI_DIAG_PROXY") or None)
    else:
        runtime = build_runtime(AppConfig.from_env(), compatibility=False, recover_jobs=False)
        report = runtime.ai_admin.probe()
    try:
        print(json.dumps(report["metadata"], ensure_ascii=False))
        print(json.dumps({key: value for key, value in report.items() if key != "metadata"}, ensure_ascii=False))
    finally:
        if runtime is not None:
            runtime.close()


if __name__ == "__main__":
    main()
