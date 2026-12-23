"""Read-only playback capabilities required by metadata services."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .configuration import ConfigurationRead


class VideoSelection(Protocol):
    def __call__(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv",
                 /) -> dict[str, Any]: ...


class VideoCandidates(Protocol):
    def __call__(self, item: dict[str, Any], episode: float, episode_kind: str = "tv",
                 /) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class DanmakuCapabilities:
    configuration: ConfigurationRead
    video: VideoSelection
    downloads_root: Callable[[], Path]
    catalog_item: Callable[[int], dict[str, Any] | None]
    duration: Callable[[Path], float | None]
    # Runtime assembly supplies the same guarded media authorization as video
    # and subtitles. Optional only for existing primary-root integrations.
    ensure_media_file_path: Callable[[Path], Path] | None = None
    video_candidates_for_item: VideoCandidates | None = None
