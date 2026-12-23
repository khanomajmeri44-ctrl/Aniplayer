"""Catalog seed and subject-override reads, independent of the legacy runtime."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.external import ContextExternalExecution, ExecutionControl


class CatalogRows(Protocol):
    def catalog_rows(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]: ...


class SubjectOverrides(Protocol):
    def load(self) -> dict[str, Any]: ...


def load_overrides(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open('r', encoding='utf-8') as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except InterruptedError:
        raise
    except Exception:
        return {}


class FileSubjectOverrides:
    def __init__(self, path: Callable[[], Path]) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        return load_overrides(self.path())


class CatalogSeedService:
    def __init__(self, rows: CatalogRows, overrides: SubjectOverrides, *, execution: ExecutionControl | None = None) -> None:
        self.rows, self.subject_overrides = rows, overrides
        self.execution = execution if execution is not None else ContextExternalExecution()

    def load_ab(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        self.execution.checkpoint()
        try:
            result = self.rows.catalog_rows()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    def overrides(self) -> dict[str, Any]:
        self.execution.checkpoint()
        try:
            result = self.subject_overrides.load()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result
