"""Fixed read-only process identity checks for cached transcode sessions."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from .transcode_files import GuardedTranscodeCacheFiles, TranscodeCacheFiles


class TranscodeProcessChecks(Protocol):
    def is_running(self, key: str, status: dict[str, Any]) -> bool: ...


class TranscodeRunningProcess(Protocol):
    def poll(self) -> int | None: ...


class SystemTranscodeProcessChecks:
    def __init__(self, *, files: TranscodeCacheFiles | None = None, execution: ExecutionControl | None = None) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.files = files if files is not None else GuardedTranscodeCacheFiles(execution=self.execution)

    def is_running(self, key: str, status: dict[str, Any]) -> bool:
        self.execution.checkpoint()
        try:
            pid = int(status.get('pid') or 0)
        except (TypeError, ValueError):
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except InterruptedError:
            raise
        except OSError:
            self.execution.checkpoint()
            return False
        self.execution.checkpoint()
        if os.name == 'posix':
            try:
                command = self.files.text(Path(f'/proc/{pid}/cmdline'), Path('/proc'))
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                # Preserve the standalone macOS/non-proc compatibility behavior.
                return True
            self.execution.checkpoint()
            return key in command and 'ffmpeg' in command.lower()
        return True
