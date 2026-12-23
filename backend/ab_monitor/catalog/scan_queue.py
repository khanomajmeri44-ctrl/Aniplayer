"""Select compatible coverage and plan media scans inside the job-store transaction."""
from __future__ import annotations

import secrets
from collections.abc import Mapping
from typing import Any

from ..jobs.contracts import JobActor, JobSubmission

SCAN_INTENTS = "media_fetch_scan_pending"  # Keep existing durable requests.
ROOT_ACTIVATION_PREFIX = "root-activation:"
MISSING_CONFIRMATION_PREFIX = "missing-confirmation:"
MISSING_CONFIRMATION_DELAY_SECONDS = 60


def _job_roots(job: Mapping[str, Any], key: list[str]) -> set[int]:
    values = job.get("root_ids")
    if not isinstance(values, list):
        values = key[1].split(",") if len(key) == 3 and key[0] == "media-scan" else []
    return {int(value) for value in values if str(value).isascii() and str(value).isdecimal()}


def plan_media_scan(
    snapshot: Mapping[str, Mapping[str, Any]],
    root_ids: list[int],
    actor: JobActor,
    *,
    full: bool,
    system_task: bool,
    rescrape_only: bool,
    queue_after_active: bool,
    work_dirs: dict[str, list[str]] | None = None,
) -> JobSubmission | dict[str, Any]:
    requested = set(root_ids)
    covering_job: Mapping[str, Any] | None = None
    best_coverage = 0
    covered: set[int] = set()
    running: set[int] = set()
    for job in snapshot.values():
        status = job.get("status")
        if status not in {"queued", "running"}:
            continue
        key = str(job.get("dedupe_key") or "").split(":", 2)
        legacy_mode = key[-1] if len(key) == 3 and key[0] == "media-scan" else ""
        if (bool(job.get("rescrape_only", legacy_mode == "rescrape")) != rescrape_only
                or (full and not rescrape_only and not job.get("full", legacy_mode == "1"))):
            continue
        overlap = requested & _job_roots(job, key)
        existing_dirs = job.get("work_dirs") or {}
        overlap = {i for i in overlap if not existing_dirs.get(str(i)) or
                   ((work_dirs or {}).get(str(i)) and set((work_dirs or {})[str(i)]) <= set(existing_dirs[str(i)]))}
        if queue_after_active and status == "running":
            running.update(overlap)
            continue
        covered.update(overlap)
        if len(overlap) > best_coverage:
            covering_job, best_coverage = job, len(overlap)

    pending = [root_id for root_id in root_ids if root_id not in covered]
    if not pending and covering_job is not None:
        return dict(covering_job)
    mode = "rescrape" if rescrape_only else str(int(full))
    if running.intersection(pending):
        mode = f"followup:{secrets.token_hex(4)}"
    scopes = {str(i): work_dirs[str(i)] for i in pending if work_dirs and work_dirs.get(str(i))}
    if scopes:
        mode = f"import:{secrets.token_hex(8)}"
    dedupe_key = f"media-scan:{','.join(map(str, pending))}:{mode}"
    return JobSubmission(
        job_type="media_scan",
        job_id=f"media-{secrets.token_hex(12)}",
        title=("全部重新刮削媒体元数据" if rescrape_only else "全量扫描媒体目录" if full else "增量扫描媒体目录"),
        actor=actor,
        message="已加入后台刮削队列。" if rescrape_only else ("已安排下载目录扫描。" if scopes else "已加入低优先级扫描队列。"),
        percent=2,
        extra={
            "system_task": system_task,
            "cancelable": True,
            "root_ids": pending,
            **({"work_dirs":scopes} if scopes else {}),
            "import_priority": bool(scopes),
            "full": full,
            "rescrape_only": rescrape_only,
            "dedupe_key": dedupe_key,
        },
    )
