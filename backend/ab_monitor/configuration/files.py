from __future__ import annotations

from collections.abc import Callable
from pathlib import Path


class FileConfigurationFacts:
    def __init__(self, downloads_root: Callable[[], Path]) -> None:
        self.downloads_root = downloads_root

    def journal_counts(self) -> tuple[int, int]:
        root = self.downloads_root().resolve()
        def count(name: str) -> int:
            path = root / name
            return len(list(path.glob('*.json'))) if path.is_dir() else 0
        return count('.ab-upload-journals'), count('.abopt-journals')
