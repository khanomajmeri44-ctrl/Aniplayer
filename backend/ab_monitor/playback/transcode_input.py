"""Guard HLS output while its source file is still being consumed."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import Any

from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang
from .files import media_file_version


class TranscodeInputChanged(ValueError):
    def __init__(self, subtitle: bool = False) -> None:
        self.subtitle = subtitle
        super().__init__("外挂字幕已变化，请重新选择字幕" if subtitle else "播放源文件已变化，请重新打开播放")


class TranscodeInputUnavailable(ValueError):
    def __init__(self) -> None:
        super().__init__("暂时无法核对播放源，请稍后重试")


@dataclass(frozen=True)
class TranscodeFileBinding:
    path: Path
    version: tuple[int, int, int, int, int]

    def status_record(self) -> dict[str, Any]:
        return {"path": str(self.path), "version": self.version}


def checked_transcode_input(status: dict[str, Any]) -> os.stat_result | None:
    if status.get("_input_invalidated"):
        raise TranscodeInputChanged(subtitle=status["_input_invalidated"] == "subtitle")
    observed = _checked_input_record(status["_input_source"]) if "_input_source" in status else None
    subtitles = status.get("_input_subtitles", ())
    if not isinstance(subtitles, (list, tuple)):
        raise TranscodeInputUnavailable
    for subtitle in subtitles:
        _checked_input_record(subtitle, subtitle=True)
    return observed


def _checked_input_record(source: Any, *, subtitle: bool = False) -> os.stat_result:
    if not isinstance(source, dict):
        raise TranscodeInputUnavailable
    path, version = source.get("path"), source.get("version")
    if not isinstance(path, str) or not Path(path).is_absolute() or not isinstance(version, (tuple, list)):
        raise TranscodeInputUnavailable
    try:
        observed = MEDIA_STORAGE_GUARD.stat_path(Path(path), follow_symlinks=False)
    except InterruptedError:
        raise
    except (FileNotFoundError, NotADirectoryError):
        raise TranscodeInputChanged(subtitle=subtitle) from None
    except (OSError, MediaStorageBusy, MediaStorageHang):
        raise TranscodeInputUnavailable from None
    if not S_ISREG(observed.st_mode) or media_file_version(observed) != tuple(version):
        raise TranscodeInputChanged(subtitle=subtitle)
    return observed


def reject_transcode_input(
    status: dict[str, Any], error: TranscodeInputChanged | TranscodeInputUnavailable,
) -> None:
    changed = isinstance(error, TranscodeInputChanged)
    status.update(
        status="failed", ready=False, error=str(error),
        error_code="source_changed" if changed else "source_unavailable",
        transcoded_seconds=0, transcoded_until=0,
    )
    status.pop("variants", None)
    status.pop("log_tail", None)
    status.pop("hardware_recovery", None)
    if changed:
        status.pop("_input_source", None)
        status.pop("_input_subtitles", None)
        assert isinstance(error, TranscodeInputChanged)
        status["_input_invalidated"] = "subtitle" if error.subtitle else True
