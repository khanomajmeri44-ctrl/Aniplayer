"""Worker maintenance operations; refresh locks and mutable status stay private."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .credits import CoverSource


class StatusRefreshControl(Protocol):
    def interval_seconds(self) -> int: ...
    def begin(self) -> bool | None: ...
    def run(self) -> None: ...
    def abandon(self) -> None: ...
    def error(self) -> str | None: ...


class JobExecution(Protocol):
    def run_subscribe_job(self, job_id: str) -> None: ...
    def run_upload_finalize_job(self, job_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class JobExecutionCapabilities:
    _subscribe: Callable[[str], None]
    _upload_finalize: Callable[[str], None]

    def run_subscribe_job(self, job_id: str) -> None:
        self._subscribe(job_id)

    def run_upload_finalize_job(self, job_id: str) -> None:
        self._upload_finalize(job_id)


@dataclass(frozen=True, slots=True)
class WorkerMaintenanceCapabilities:
    refresh: StatusRefreshControl
    covers: CoverSource
    prefetch_calendar: Callable[[], None]
    qb_configured: Callable[[], bool]
