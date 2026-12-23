"""Verify and release rolling PikPak downloads in the existing durable job pool.

Only a single, freshly identified video can be the target of a mutation. The
drive is never scanned for candidates. An interrupted mutation is reconciled
by reads, never blindly repeated. Recovery never depends on a job title.
"""
from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..domain.pikpak_failures import REASONS, reason_code
from ..i18n import DEFAULT_LOCALE, t
from ..jobs import DedupePolicy, JobActor, JobSubmission
from ..jobs.execution import ExecutionCanceled, ExecutionLost, JobExecutionContext
from .netdisk_locks import netdisk_output_lock
from .pikpak_verification import (
    KeepOriginal,
    Video,
    check_creation,
    drive_id,
    exact_size,
    in_rolling_window,
    matches_source,
    verified_local,
    videos_for_item,
)

if TYPE_CHECKING:
    from .pikpak import PikPakService

LOG = logging.getLogger("uvicorn.error.pikpak.cleanup")
JOB_TYPE = "pikpak_cleanup"
MAX_READ_ATTEMPTS = 3
_TRANSIENT = {"timeout", "unavailable", "network", "rate_limit", "busy"}
_PENDING = {"pending", "verifying", "intent", "confirm", "retry"}


def eligible(key: str, item: Mapping[str, Any]) -> bool:
    if item.get("phase") != "retrieved" or item.get("truncated") or item.get("retrieve_failed"):
        return False
    if not item.get("verified_sources") or item.get("retrieve") or item.get("retrieve_error"):
        return False
    if not (item.get("task_id") and item.get("file_id") and matches_source(key, item.get("magnet"))):
        return False
    try:
        if not 0 < float(item.get("submitted_at") or 0) <= float(item.get("retrieved_at") or 0):
            return False
    except (ValueError, TypeError):
        return False
    if not in_rolling_window(item, str(item.get("rolling_epoch") or "")):
        return False
    size = exact_size(item.get("retrieve_total"))
    return size > 0 and size == exact_size(item.get("retrieve_bytes"))


def retain_out_of_scope(item: dict[str, Any], window: str) -> None:
    if item.get("cleanup") not in _PENDING or (item.get("verified_sources") and in_rolling_window(item, window)):
        return
    if item.get("cleanup_intent"):
        item.update(cleanup="uncertain", cleanup_reason="unconfirmed")
    else:
        item.update(cleanup="retained", cleanup_reason="")


def queue_cleanup(service: PikPakService) -> None:
    """Queue at most one verification at a time. Never take a slot in the worker loop."""
    cfg = service.settings()
    if not (cfg.enabled and cfg.rolling_enabled and cfg.bound and service._proxy_ready()):
        return
    if service.jobs.queries.find(lambda row: row.get("type") == JOB_TYPE, statuses=frozenset({"queued", "running"})):
        return
    items = service._load_state()["items"]
    for key, item in sorted(items.items(), key=lambda x: float(x[1].get("updated_at") or 0)):
        if (not eligible(key, item) or not in_rolling_window(item, cfg.rolling_epoch)
                or item.get("cleanup") not in _PENDING):
            continue
        if float(item.get("cleanup_after") or 0) > service.clock():
            continue
        task_id = str(item["task_id"])
        previous = str(item.get("cleanup_job_id") or "")
        prior = service.jobs.queries.get(previous) if previous else None
        stop = previous and (not prior or prior.get("status") in {"canceling", "canceled"})
        job_id = secrets.token_hex(16)
        # Reserve this exact generation before submission. A queued cancel
        # is observable even if the worker handler never got to run.
        with service._state_lock:
            live = service._load_state()["items"].get(key)
            if live != item:
                return
            if stop and not item.get("cleanup_intent"):
                service._update_item(key, cleanup="retained")
                continue
            service._update_item(key, cleanup_job_id=job_id)
        created = False
        try:
            result = service.jobs.submission.submit(
                JobSubmission(
                    job_type=JOB_TYPE, job_id=job_id, actor=JobActor.system(),
                    title=t("pikpak.jobs.cleanup_title", DEFAULT_LOCALE), title_key="pikpak.jobs.cleanup_title",
                    message=t("pikpak.jobs.cleanup_queued", DEFAULT_LOCALE),
                    message_key="pikpak.jobs.cleanup_queued", percent=1,
                    payload={"torrent_hash": key, "task_id": task_id, "submitted_at": item.get("submitted_at")},
                    idempotency_key=f"pikpak-cleanup:{key}:{task_id}",
                ),
                dedupe=DedupePolicy(match=lambda job: job.get("type") == JOB_TYPE),
            )
            created = result.created
        finally:
            if not created:
                with service._state_lock:
                    live = service._load_state()["items"].get(key) or {}
                    if live.get("cleanup_job_id") == job_id:
                        service._update_item(key, cleanup_job_id=previous)
        return


class CleanupRun:
    def __init__(self, service: PikPakService, context: JobExecutionContext, key: str, task: str,
                 submitted: object):
        self.service = service
        self.ctx = context
        self.key, self.task, self.submitted = key, task, submitted
        self.subject = ""
        self.root_id = ""
        self.done: list[str] = []
        self.intent = ""
        self.attempts = 0
        self.video_count = 0

    def current(self) -> dict[str, Any]:
        row = self.service._load_state()["items"].get(self.key)
        if (not isinstance(row, dict) or not eligible(self.key, row) or row.get("task_id") != self.task
                or row.get("submitted_at") != self.submitted or row.get("cleanup_job_id") != self.ctx.job_id
                or row.get("cleanup") not in _PENDING
                or (self.root_id and row.get("file_id") != self.root_id)):
            raise KeepOriginal()
        return row

    def mark(self, status: str, *, reason: str = "", delay: int = 0) -> None:
        def write() -> None:
            with self.service._state_lock:
                self.current()
                self.service._update_item(
                    self.key, cleanup=status, cleanup_reason=reason, cleanup_attempts=self.attempts,
                    cleanup_after=self.service.clock() + delay if delay else 0,
                    cleanup_intent=self.intent, cleanup_done=list(self.done), cleanup_total=self.video_count,
                )
        self.ctx.commit(write)

    def gate(self) -> None:
        self.ctx.checkpoint()
        row = self.current()
        self.service._check_cleanup_account(self.subject)
        if not in_rolling_window(row, self.service.settings().rolling_epoch):
            raise KeepOriginal("stopped")
        if self.subject != row["account_ref"]:
            raise KeepOriginal("auth")

    def verify_task(self) -> dict[str, Any]:
        self.gate()
        detail = self.service.task_detail(self.task)
        if (detail.get("id") != self.task or detail.get("phase") != "PHASE_TYPE_COMPLETE"
                or detail.get("file_id") != self.root_id):
            raise KeepOriginal()
        if detail.get("source_magnet") and not matches_source(self.key, detail["source_magnet"]):
            raise KeepOriginal()
        check_creation(self.current(), detail)
        self.gate()
        return detail

    def check_path(self, video: Video) -> None:
        for i, folder in enumerate(video.parents):
            self.gate()
            data = self.service._drive_entry(folder)
            if (data.get("id") != folder or data.get("kind") != "drive#folder" or data.get("trashed")
                    or (i and data.get("parent_id") != video.parents[i - 1])):
                raise KeepOriginal()
        self.gate()
        video.check_metadata(self.service._drive_entry(video.file_id))
        for other, row in self.service._load_state()["items"].items():
            if other == self.key:
                continue
            if row.get("file_id") in {video.file_id, self.root_id}:
                raise KeepOriginal()
            if any(isinstance(x, dict) and x.get("id") == video.file_id for x in (row.get("verified_sources") or [])):
                raise KeepOriginal()

    def confirmed(self, file_id: str) -> bool:
        self.gate()
        try:
            self.service._drive_entry(file_id)
        except Exception as exc:
            if not self.service._absent_file(exc):
                raise
            self.gate()
            return True
        return False

    def reconcile(self) -> bool:
        """The previous process may have stopped after the POST reached PikPak."""
        if not self.intent:
            return True
        if self.intent in self.done or self.video_count <= len(self.done):
            raise KeepOriginal()
        if not self.confirmed(drive_id(self.intent)):
            return False
        self.done.append(self.intent)
        self.intent = ""
        self.attempts = 0
        self.mark("verifying")
        return True

    def release(self, video: Video, recheck: Callable[[], None]) -> None:
        video.check_task_window(self.verify_task())
        self.check_path(video)
        self.gate()
        recheck()
        result = self.service.jobs.execution.enter_uncancelable_phase(
            self.ctx.job_id, token=self.ctx.token, reason="正在提交已校验视频的云端删除请求",
        )
        if not result.ok:
            self.ctx.checkpoint()
            raise KeepOriginal()
        self.intent = video.file_id
        self.mark("intent")
        self.service._audit("release_intent", {"item": self.key[:12], "bytes": video.size}, self.service.clock())

        dispatched = False

        def preflight() -> None:
            nonlocal dispatched
            self.gate()
            if self.current().get("cleanup_intent") != video.file_id:
                raise KeepOriginal()
            recheck()
            self.ctx.checkpoint()
            dispatched = True

        try:
            self.service._release_cloud_video(video.file_id, preflight=preflight)
        except Exception:
            if not dispatched:
                self.intent = ""
            raise
        if not self.reconcile():
            self.defer_confirmation()

    def defer_confirmation(self) -> None:
        self.attempts += 1
        if self.attempts >= MAX_READ_ATTEMPTS:
            raise KeepOriginal("unconfirmed")
        self.mark("confirm", delay=60)

    def process(self) -> str:
        row = self.current()
        self.root_id = drive_id(row.get("file_id"))
        drive_id(self.task)
        self.intent = str(row.get("cleanup_intent") or "")
        self.done = [drive_id(ident) for ident in (row.get("cleanup_done") or [])]
        self.video_count = int(row.get("cleanup_total") or 0)
        self.attempts = int(row.get("cleanup_attempts") or 0)
        self.subject = self.service._cleanup_account()
        self.gate()
        if self.intent and not self.reconcile():
            self.defer_confirmation()
            return "confirm"
        if self.done and self.video_count == len(self.done):
            return self.finish()
        self.mark("verifying")
        task = self.verify_task()
        videos = videos_for_item(row, Path(self.service._fetch_root()).resolve(strict=True))
        self.video_count = len(videos)
        if not set(self.done) <= {video.file_id for video in videos}:
            raise KeepOriginal()
        pending = [video for video in videos if video.file_id not in self.done]
        if self.video_count != len(pending) + len(self.done):
            raise KeepOriginal()
        # Acquire the same per-directory locks as intake. Verify the entire batch
        # before the first irreversible operation. Recheck immediately before each POST.
        with ExitStack() as stack:
            for folder in sorted({str(video.landed.parent) for video in pending}):
                stack.enter_context(netdisk_output_lock(self.service.repository, folder))
            checked = []
            for index, video in enumerate(pending):
                self.gate()
                self.service.jobs.execution.progress(
                    self.ctx.job_id, token=self.ctx.token, percent=5 + int(80 * index / len(pending)),
                    message=t("pikpak.jobs.cleanup_running", DEFAULT_LOCALE, index=index + 1, total=len(pending)),
                    message_key="pikpak.jobs.cleanup_running",
                    message_params={"index": index + 1, "total": len(pending)},
                )
                video.check_task_window(task)
                self.check_path(video)
                local = stack.enter_context(verified_local(video, self.service._fetch_directory, self.ctx.checkpoint))
                checked.append((video, local))
            for video, local in checked:
                self.release(video, local.recheck)
                if self.intent:
                    return "confirm"
        return self.finish()

    def finish(self) -> str:
        self.mark("done")
        self.service._audit("release_confirmed", {"item": self.key[:12], "videos": len(self.done)}, self.service.clock())
        return "done"

    def failed(self, code: str) -> str:
        self.attempts += 1
        recover = code in _TRANSIENT and self.attempts < MAX_READ_ATTEMPTS
        if self.intent:
            status = "confirm" if recover else "uncertain"
            code = "unconfirmed"
        else:
            status = "retry" if recover else "blocked"
        self.mark(status, reason=code, delay=300 if recover else 0)
        return code


def run_cleanup(service: PikPakService, job_id: str) -> None:
    from .pikpak import _REQUEST_CONTEXT

    jobs = service.jobs.execution
    claim = jobs.claim(job_id, JOB_TYPE, initial={"percent": 3})
    if not claim.ok or not claim.job:
        return
    token = claim.token
    context = jobs.execution_context(job_id, token)
    payload = claim.job.get("payload") or {}
    run = CleanupRun(service, context, str(payload.get("torrent_hash") or ""),
                     str(payload.get("task_id") or ""), payload.get("submitted_at"))
    binding = _REQUEST_CONTEXT.set(context)
    try:
        try:
            status = run.process()
        except (ExecutionLost, ExecutionCanceled):
            raise
        except Exception as exc:
            code = exc.reason if isinstance(exc, KeepOriginal) else reason_code(exc)
            if isinstance(exc, TimeoutError) and "lock" in str(exc):
                code = "busy"
            try:
                code = run.failed(code)
            except KeepOriginal:
                code = "conflict"
            LOG.warning("PikPak verification stopped reason=%s pending_confirmation=%s", code, bool(run.intent))
            key = "pikpak.jobs.cleanup_confirm" if run.intent else "pikpak.jobs.cleanup_kept"
            jobs.fail(job_id, token=token, error=REASONS[code], error_key="pikpak.reason." + code,
                      message=t(key, DEFAULT_LOCALE), message_key=key)
            return
        key = "pikpak.jobs.cleanup_done" if status == "done" else "pikpak.jobs.cleanup_confirm"
        params = {"count": len(run.done)} if status == "done" else {}
        message = t(key, DEFAULT_LOCALE, **params)
        jobs.complete(job_id, token=token, message=message, message_key=key, message_params=params,
                      result={"message": message, "released": len(run.done)})
    except ExecutionCanceled:
        def stop() -> None:
            with service._state_lock:
                try:
                    row = run.current()
                except KeepOriginal:
                    return
                if not row.get("cleanup_intent"):
                    service._update_item(run.key, cleanup="retained")
        jobs.finish_canceled(job_id, token=token, commit=stop)
    except ExecutionLost:
        return
    finally:
        _REQUEST_CONTEXT.reset(binding)
