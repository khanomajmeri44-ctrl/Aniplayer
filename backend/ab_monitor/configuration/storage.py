from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..persistence.files import atomic_write_json
from .ports import ConfigurationRepository


class FileConfigurationStorage:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> Any:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding='utf-8'))

    def write(self, value: dict[str, Any]) -> None:
        atomic_write_json(self.path, value, mode=0o600)


class SqliteConfigurationStorage:
    def __init__(self, repository: ConfigurationRepository) -> None:
        self.repository = repository

    def read(self) -> dict[str, Any] | None:
        return self.repository.load_settings()

    def write(self, value: dict[str, Any]) -> None:
        self.repository.save_settings(value)
