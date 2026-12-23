"""Stable group authority captured from the native port's actual child."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

_GROUP = 1 << 2  # Linux PIDFD_SIGNAL_PROCESS_GROUP, supported since Linux 6.9.


class OwnedTranscodeProcessGroup:
    """Pin before any poll/reap of the private Popen child.

    The native producer owns this unreaped child exclusively; there is no
    cached-PID entry point. A custom SIGCHLD handler could steal that ownership,
    so such a process uses the conservative unpinned path instead. Signals
    target the original kernel group even after the parent has been reaped.
    """

    def __init__(self, process: subprocess.Popen[bytes], descriptor: int) -> None:
        self._process = process
        self._descriptor: int | None = descriptor

    @classmethod
    def capture(cls, process: subprocess.Popen[bytes]) -> OwnedTranscodeProcessGroup | None:
        if (
            sys.platform != "linux"
            or not hasattr(os, "pidfd_open")
            or not hasattr(signal, "pidfd_send_signal")
            or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL
        ):
            return None
        descriptor = None
        try:
            # This must run before the producer exposes a handle or invokes
            # Popen.poll. The actual child still reserves its original PID.
            descriptor = cast(Callable[[int], int], vars(os)["pidfd_open"])(process.pid)
            cls._send(descriptor, 0)
            return cls(process, descriptor)
        except OSError:
            if descriptor is not None:
                os.close(descriptor)
            return None

    @staticmethod
    def _send(descriptor: int, number: int) -> None:
        cast(Callable[[int, int, object, int], None], vars(signal)["pidfd_send_signal"])(
            descriptor, number, None, _GROUP
        )

    def signal(self, number: int) -> None:
        if self._descriptor is None:
            raise ValueError("transcode group handle already closed")
        self._send(self._descriptor, number)

    def alive(self, check: Callable[[], None]) -> bool:
        if self._descriptor is None:
            return False
        check()
        try:
            self._send(self._descriptor, 0)
        except ProcessLookupError:
            return False
        # proc supplies only liveness, never signal authority. Zombies retain
        # kernel identity but cannot consume an encoder slot indefinitely.
        with os.scandir("/proc") as entries:
            for count, entry in enumerate(entries):
                if count >= 10000:
                    return True
                if not entry.name.isdecimal():
                    continue
                check()
                try:
                    fields = Path(f"/proc/{entry.name}/stat").read_text().rsplit(") ", 1)[1].split()
                    if (
                        int(fields[2]) == self._process.pid
                        and int(fields[3]) == self._process.pid
                        and fields[0] not in {"Z", "X"}
                    ):
                        return True
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, IndexError):
                    return True
        check()
        return False

    def close(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)

    @property
    def closed(self) -> bool:
        return self._descriptor is None
