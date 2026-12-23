from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..persistence.files import atomic_write_json
from .ports import AuthRepository


class FileAuthStorage:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> Any:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding='utf-8'))

    def write(self, value: dict[str, Any]) -> None:
        atomic_write_json(self.path, value, mode=0o600)


class SqliteAuthStorage:
    def __init__(self, repository: AuthRepository, legacy_path: Path) -> None:
        self.repository = repository
        self.legacy_path = legacy_path

    def read(self) -> Any:
        value = self.repository.load_auth()
        if value is None and self.legacy_path.exists():
            return json.loads(self.legacy_path.read_text(encoding='utf-8'))
        return value

    def write(self, value: dict[str, Any]) -> None:
        self.repository.save_auth(value)
