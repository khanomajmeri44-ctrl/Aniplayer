from __future__ import annotations

import datetime as dt
import time


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")

def parse_iso_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None

class SystemClock:
    def time(self) -> float:
        return time.time()

    def iso(self) -> str:
        return now_iso()
