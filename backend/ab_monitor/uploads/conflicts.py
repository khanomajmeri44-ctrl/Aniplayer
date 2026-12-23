"""Upload conflicts over detached task lookups; task storage stays in jobs."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..jobs.contracts import ACTIONABLE_STATUSES

JobLookup = Callable[[Callable[[Mapping[str, Any]], bool]], list[dict[str, Any]]]


class UploadConflictService:
    def __init__(self, find: JobLookup, *, execution: ExecutionControl | None = None) -> None:
        self._find = find
        self.execution = execution if execution is not None else ContextExternalExecution()

    def ensure_available(self, torrent_hashes: Iterable[str]) -> None:
        self.execution.checkpoint()
        requested = {
            str(value or "").lower().strip()
            for value in torrent_hashes
            if re.fullmatch(r"[a-f0-9]{40}", str(value or "").lower().strip())
        }
        if not requested:
            return

        def occupies(job: Mapping[str, Any]) -> bool:
            if job.get("type") != "upload_finalize" or job.get("status") not in ACTIONABLE_STATUSES:
                return False
            raw_payload = job.get("payload")
            payload = raw_payload if isinstance(raw_payload, dict) else {}
            active = {str(value or "").lower().strip() for value in payload.get("torrent_hashes") or []}
            return bool(requested & active)

        try:
            matches = self._find(occupies)
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        if matches:
            raise ValueError("该剧集文件正在安全落盘或由 qB 校验，请等待当前上传任务完成后再试")
