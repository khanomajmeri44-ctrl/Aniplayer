"""One shutdown owner: close all producers before transcode/cache cleanup."""
from __future__ import annotations

import threading
from collections.abc import Callable

from ..playback.transcode_clients import TranscodePlaybackService


class RuntimeLifecycle:
    def __init__(self, playback: TranscodePlaybackService, *producers: Callable[[], None],
                 begin_shutdown: Callable[[], None] = lambda: None) -> None:
        self.playback = playback
        self.producers = producers
        self.begin_shutdown = begin_shutdown
        self._lock = threading.Lock()
        self._closed = False

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            errors: list[BaseException] = []
            for action in (self.begin_shutdown, self.playback.begin_shutdown, *self.producers, self.playback.close):
                try:
                    action()
                except BaseException as error:
                    errors.append(error)
            if errors:
                raise errors[0]
