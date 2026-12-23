"""Container health probes. Never write to the application's database or print its contents."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def healthy(role: str) -> bool:
    if role == "web":
        port = int(os.environ.get("AB_MONITOR_PORT", "7894"))
        local = build_opener(ProxyHandler({}))
        with local.open(f"http://127.0.0.1:{port}/health/ready", timeout=4) as response:
            return response.status == 200 and json.load(response).get("ok") is True
    if role != "worker":
        return False
    database = Path(os.environ["AB_MONITOR_STATE_DB"]).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True, timeout=3)) as con:
        record = con.execute("SELECT value FROM meta_entries WHERE key='worker_heartbeat'").fetchone()
    return bool(record) and 0 <= time.time() - float(record[0]) <= 90


if __name__ == "__main__":
    try:
        raise SystemExit(0 if healthy(sys.argv[1]) else 1)
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, AttributeError):
        raise SystemExit(1) from None
