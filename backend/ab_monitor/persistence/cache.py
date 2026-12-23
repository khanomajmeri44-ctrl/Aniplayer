"""SQLite cache port shared by independent runtime and compatibility callers."""
from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from typing import Any, cast

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, EXTERNAL_EXECUTION_COMMIT
from ..repositories.state import StateRepository
from .locks import ProcessFileRLock


class SqliteCacheAdapter:
    def __init__(self, repository: StateRepository):
        self.repository = repository
        self.lock = threading.RLock()
        self.process_lock = ProcessFileRLock(repository.path.with_name("cache.lock"))
        self.memory: dict[tuple[str, str], dict[str, Any]] = {}
        self.memory_ttl_seconds = 3.0
        self.memory_limit = 1024

    def load(self) -> None:
        return None

    def save(self) -> None:
        return None

    def get(self, section: str, key: str, ttl: float) -> Any | None:
        entry = self.get_entry(section, key)
        if not entry:
            return None
        age = time.time() - float(entry.get("ts", 0))
        if age < -300 or age > ttl:
            return None
        return copy.deepcopy(entry.get("value"))

    def get_any(self, section: str, key: str) -> Any | None:
        entry = self.get_entry(section, key)
        return copy.deepcopy(entry.get("value")) if entry else None

    def get_entry(self, section: str, key: str) -> dict[str, Any] | None:
        cache_key = (section, key)
        now = time.monotonic()
        with self.lock:
            cached = self.memory.get(cache_key)
            if cached and now - float(cached["loaded_at"]) <= self.memory_ttl_seconds:
                return cast(dict[str, Any], copy.deepcopy(cached["entry"]))
        entry = self.repository.get_cache_entry(section, key)
        if entry is not None:
            self._remember(cache_key, entry, now)
        return copy.deepcopy(entry) if entry else None

    def _remember(self, cache_key: tuple[str, str], entry: dict[str, Any], loaded_at: float | None = None) -> None:
        with self.lock:
            self.memory[cache_key] = {
                "loaded_at": loaded_at if loaded_at is not None else time.monotonic(),
                "entry": copy.deepcopy(entry),
            }
            while len(self.memory) > self.memory_limit:
                self.memory.pop(next(iter(self.memory)))

    def set(self, section: str, key: str, value: Any) -> None:
        def persist() -> None:
            with self.process_lock:
                self.repository.set_cache(section, key, value)
            self._remember((section, key), {"ts": time.time(), "expires_at": None, "value": value})
        check = EXTERNAL_EXECUTION_CHECK.get()
        commit = EXTERNAL_EXECUTION_COMMIT.get()
        if check is not None:
            check()
        if section != "background_jobs" and commit is not None:
            commit(persist)
        else:
            persist()

    def update(self, section: str, key: str, mutator: Callable[[Any], Any]) -> Any:
        with self.process_lock:
            entry = self.repository.get_cache_entry(section, key)
            current = copy.deepcopy(entry.get("value")) if entry else None
            updated = mutator(current)
            self.repository.set_cache(section, key, updated)
        self._remember((section, key), {"ts": time.time(), "expires_at": None, "value": updated})
        return copy.deepcopy(updated)

    def delete(self, section: str, key: str) -> None:
        with self.process_lock:
            self.repository.delete_cache_entry(section, key)
        with self.lock:
            self.memory.pop((section, key), None)
