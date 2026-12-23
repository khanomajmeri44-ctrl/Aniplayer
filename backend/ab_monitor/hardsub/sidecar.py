"""Read and publish overlays through the same versioned sidecar owner as AI subtitles."""
from __future__ import annotations

import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..capabilities.external import ContextExternalExecution
from ..file_identity import FileVersion, media_file_version
from ..media_storage import MEDIA_STORAGE_GUARD
from ..playback.subtitle_files import GuardedSubtitleReads
from ..playback.subtitle_mutations import (
    GeneratedSubtitlePublication,
    GuardedSubtitleWrites,
    SubtitleWrites,
    authorize_subtitle_write,
)
from ..playback.subtitle_rules import generated_subtitle_names
from ..playback.subtitle_source import SubtitleVideoBinding


def overlay_path(video: Path) -> Path:
    siblings = GuardedSubtitleReads().paths(video.parent, execution=ContextExternalExecution())
    return video.with_name(generated_subtitle_names(video, siblings)[0])


@dataclass(frozen=True)
class Sidecar:
    path: Path
    text: str
    version: FileVersion | None

    def publish(self, text: str, *, binding: SubtitleVideoBinding | None = None,
                writer: SubtitleWrites | None = None, authorize: Callable[[], None] = authorize_subtitle_write) -> None:
        execution = ContextExternalExecution()
        writes = writer if writer is not None else GuardedSubtitleWrites()
        stage = writes.stage(self.path.parent, text.encode("utf-8"), self.path.suffix, execution=execution)
        try:
            writes.publish_new(stage, self.path, execution=execution, authorize=authorize,
                               binding=binding, generated=GeneratedSubtitlePublication(self.version))
        finally:
            writes.discard(stage)


def read_sidecar(path: Path) -> Sidecar:
    try:
        info = MEDIA_STORAGE_GUARD.stat_path(path, follow_symlinks=False)
    except FileNotFoundError:
        return Sidecar(path, "", None)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("外挂字幕不是普通文件，已停止合并")
    version = media_file_version(info)
    data = GuardedSubtitleReads().content(path, path.parent, version=version, execution=ContextExternalExecution())
    return Sidecar(path, data.decode("utf-8-sig"), version)
