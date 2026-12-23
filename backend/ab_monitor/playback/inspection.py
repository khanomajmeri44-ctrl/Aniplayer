"""One complete FFprobe request for concurrently preparing playback resources.

The storage guard coalesces identical commands for the same source. Keep both
consumers' fields here so metadata and embedded assets share that guarded flight
without sharing their conversion, persistence or execution ownership.
"""

import contextlib
import json
import logging
import os
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..file_identity import FileVersion, media_file_version
from ..media_input import MediaInputChanged
from ..media_storage import MediaStorageBusy, MediaStorageGuard
from .ports import MediaFiles
from .rules import media_cache_key

# The Web CLI configures Uvicorn's handler, while the root logger remains at
# WARNING. Route these safe cache observations through that existing handler;
# an empty default module log must not be mistaken for evidence of a cold cache.
_LOG = logging.getLogger("uvicorn.error.playback_inspection")


class InspectionProbe(Protocol):
    def run_probe(self, cmd: list[str], path: Path | str,
                  timeout: float | None = None) -> subprocess.CompletedProcess[bytes]: ...


@dataclass(frozen=True)
class InspectionSource:
    path: Path
    info: os.stat_result
    identity: str

    @property
    def version(self) -> FileVersion:
        return media_file_version(self.info)

    @classmethod
    def capture(cls, path: Path, files: MediaFiles) -> "InspectionSource":
        resolved = files.resolve(path)
        info = files.stat(resolved)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("播放源不是普通文件")
        return cls(resolved, info, media_cache_key(resolved, info))

    def verify(self, files: MediaFiles) -> None:
        try:
            observed = files.stat(self.path)
        except (FileNotFoundError, NotADirectoryError):
            raise MediaInputChanged from None
        if not stat.S_ISREG(observed.st_mode) or media_file_version(observed) != self.version:
            raise MediaInputChanged


_InspectionKey = tuple[str, str, str, int, FileVersion | None]


@dataclass
class _Result:
    probe: InspectionProbe
    expires: float = 0
    done: threading.Event = field(default_factory=threading.Event)
    value: subprocess.CompletedProcess[bytes] | None = None
    error: BaseException | None = None


class PlaybackInspection:
    """Short, bounded handoff of raw observations across guarded file validation.

    Each consumer still validates its path and obtains its own guarded stat key
    before calling read. Retaining the successful result briefly lets a consumer
    whose stat was queued behind the probe reuse it after that flight finishes.
    Failed results are never retained. No domain cache or execution context is
    owned here; the callers fence their own parsing and persistence as before.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._completed: OrderedDict[_InspectionKey, _Result] = OrderedDict()
        self._active: dict[_InspectionKey, _Result] = {}

    def read(self, ffprobe: str, path: Path, identity: str, *, probe: InspectionProbe,
             timeout: float, version: FileVersion | None = None) -> subprocess.CompletedProcess[bytes]:
        key = (ffprobe, str(path), identity, id(probe), version)
        with self._lock:
            now = self._clock()
            for stale in [k for k, v in self._completed.items() if v.expires <= now]:
                del self._completed[stale]
            cached = self._completed.get(key)
            if cached is not None and cached.probe is probe:
                self._completed.move_to_end(key)
                assert cached.value is not None
                _LOG.info("Playback inspection handoff hit key=%s", identity)
                return cached.value
            flight = self._active.get(key)
            owner = flight is None
            if flight is None:
                flight = _Result(probe)
                self._active[key] = flight
        if owner:
            try:
                _LOG.info("Playback inspection probe key=%s", identity)
                command = playback_inspection_command(ffprobe, path)
                if isinstance(probe, MediaStorageGuard):
                    flight.value = probe.run_playback_inspection(command, path, timeout=timeout, version=version)
                else:
                    flight.value = probe.run_probe(command, path, timeout=timeout)
            except BaseException as error:
                flight.error = error
            finally:
                with self._lock:
                    try:
                        self._active.pop(key, None)
                        usable = False
                        value = flight.value
                        if (value is not None and value.returncode == 0
                                and isinstance(value.stdout, bytes) and isinstance(value.stderr, bytes)
                                and len(value.stdout) + len(value.stderr) <= 512 * 1024):
                            with contextlib.suppress(ValueError, UnicodeError, RecursionError):
                                usable = isinstance(json.loads(value.stdout), dict)
                        if usable:
                            flight.expires = self._clock() + 30
                            self._completed[key] = flight
                            while len(self._completed) > 64:
                                self._completed.popitem(last=False)
                    finally:
                        flight.done.set()
        elif not flight.done.wait(timeout):
            raise MediaStorageBusy("媒体正在准备，请稍后重试")
        if flight.error is not None:
            raise flight.error
        assert flight.value is not None
        return flight.value


def playback_inspection_command(ffprobe: str, path: Path) -> list[str]:
    return [
        ffprobe, "-v", "error", "-show_entries",
        "format=duration:stream=index,codec_type,codec_name,pix_fmt,profile,width,height,extradata_size"
        ":stream_tags=language,title,filename,mimetype"
        ":stream_disposition=default,forced,hearing_impaired,visual_impaired,comment,descriptions",
        "-of", "json", str(path),
    ]
