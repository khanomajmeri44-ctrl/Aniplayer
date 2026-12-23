"""Process-control boundary used by the playback transcode supervisor."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class TranscodeCapabilities:
    directory: Callable[[], Path]
    active_keys: Callable[[], set[str]]
    read_status: Callable[[str], dict[str, Any]]
    write_status: Callable[[str, dict[str, Any]], None]
    process_running: Callable[[str, dict[str, Any]], bool]
    stop: Callable[[dict[str, Any]], dict[str, Any]]
    max_active: Callable[[], int]
