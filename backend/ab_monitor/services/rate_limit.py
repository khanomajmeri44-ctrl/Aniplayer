from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque


class SlidingWindowLimiter:
    # Longest window used by callers is 5 minutes; anything idle for an hour is
    # guaranteed to be expired for every key and can be dropped.
    STALE_AFTER_SECONDS = 3600.0
    SWEEP_THRESHOLD = 1024
    MAX_KEYS = 4096

    def __init__(self) -> None:
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: float, now: float | None = None) -> tuple[bool, int]:
        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds
        with self._lock:
            if len(self._events) > self.SWEEP_THRESHOLD:
                self._sweep_locked(current, key)
            events = self._events.get(key)
            if events is None:
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= limit:
                retry_after = max(1, int(events[0] + window_seconds - current) + 1)
                return False, retry_after
            events.append(current)
            while len(self._events) > self.MAX_KEYS:
                self._events.popitem(last=False)
            return True, 0

    def count(self, key: str, window_seconds: float, now: float | None = None) -> int:
        """Number of recorded hits for key inside the window (records nothing)."""
        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds
        with self._lock:
            events = self._events.get(key)
            if not events:
                return 0
            while events and events[0] <= cutoff:
                events.popleft()
            return len(events)

    def hit(self, key: str) -> None:
        """Record one hit for key (used for failure-only counters)."""
        with self._lock:
            events = self._events.get(key)
            if events is None:
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            events.append(time.monotonic())
            while len(self._events) > self.MAX_KEYS:
                self._events.popitem(last=False)

    def _sweep_locked(self, current: float, active_key: str) -> None:
        stale_cutoff = current - self.STALE_AFTER_SECONDS
        stale = [
            key
            for key, events in self._events.items()
            if key != active_key and (not events or events[-1] <= stale_cutoff)
        ]
        for key in stale:
            del self._events[key]
        while len(self._events) > self.MAX_KEYS:
            self._events.popitem(last=False)
