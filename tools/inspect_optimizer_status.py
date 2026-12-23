from __future__ import annotations

import json
import time

from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.repositories.state import StateRepository


def main() -> None:
    repository = StateRepository(AppConfig.from_env().state_db)
    last = repository.get_cache_entry("post_seed_transcode", "last") or {}
    heartbeat = float(repository.get_meta("worker_heartbeat", "0") or 0)
    runtime = build_runtime(AppConfig.from_env(), compatibility=False, recover_jobs=False)
    try:
        services = runtime.configuration.private_payload().get("services") or {}
        qb_torrents = runtime.download_status.torrents()
        payload = {
            "optimizer": last.get("value"),
            "worker_heartbeat_age": round(max(0.0, time.time() - heartbeat), 3),
            "enabled": services.get("post_seed_transcode_enabled"),
            "threshold": services.get("post_seed_transcode_ratio"),
            "qb_connected": isinstance(qb_torrents, list),
            "qb_torrents": len(qb_torrents),
        }
    finally:
        runtime.close()
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
