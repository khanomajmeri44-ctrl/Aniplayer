from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..persistence.files import atomic_write_json


class FileSnapshotStore:
    def __init__(self, path: Callable[[], Path]) -> None:
        self.path = path

    def load(self) -> tuple[dict[str, Any] | None, float | None]:
        path = self.path()
        if not path.exists():
            return None, None
        try:
            with path.open('r', encoding='utf-8') as handle:
                value = json.load(handle)
            if isinstance(value, dict) and isinstance(value.get('payload'), dict):
                return value['payload'], float(value.get('ts') or 0)
            if isinstance(value, dict) and isinstance(value.get('items'), list):
                return value, path.stat().st_mtime
        except Exception:
            return None, None
        return None, None

    def save(self, payload: dict[str, Any], timestamp: float) -> None:
        atomic_write_json(self.path(), {'ts': timestamp, 'payload': payload})


class StatusRepository(Protocol):
    def load_status(self) -> tuple[dict[str, Any] | None, float]: ...
    def save_status(self, value: dict[str, Any], generated_at: float) -> None: ...


class SqliteSnapshotStore:
    def __init__(self, repository: StatusRepository) -> None:
        self.repository = repository

    def load(self) -> tuple[dict[str, Any] | None, float]:
        return self.repository.load_status()

    def save(self, payload: dict[str, Any], timestamp: float) -> None:
        self.repository.save_status(payload, timestamp)


class RefreshRepository(Protocol):
    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool: ...
    def status_refresh_owned(self, owner: str) -> bool: ...
    def commit_status_refresh(self, owner: str, callback: Callable[[], None]) -> bool: ...
    def release_lease(self, key: str, owner: str) -> None: ...


class SqliteRefreshLease:
    def __init__(self, repository: RefreshRepository, owner: str) -> None:
        self.repository, self.owner = repository, owner

    def checkpoint(self) -> None:
        if not self.repository.status_refresh_owned(self.owner):
            raise InterruptedError('catalog refresh lease lost')

    def commit(self, callback: Callable[[], None]) -> None:
        if not self.repository.commit_status_refresh(self.owner, callback):
            raise InterruptedError('catalog refresh lease lost')

    def close(self) -> None:
        self.repository.release_lease('status-refresh', self.owner)


class SqliteRefreshCoordinator:
    def __init__(self, repository: RefreshRepository) -> None:
        self.repository = repository

    def claim(self, seconds: float) -> SqliteRefreshLease | None:
        owner = 'catalog-refresh:' + secrets.token_urlsafe(18)
        if not self.repository.acquire_lease('status-refresh', owner, seconds):
            return None
        return SqliteRefreshLease(self.repository, owner)
