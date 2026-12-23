"""Role-limited task capabilities; no storage, recovery or foreign-type execution."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .contracts import (
    ClaimOutcome,
    DedupePolicy,
    JobActor,
    JobOp,
    JobPredicate,
    JobSubmission,
    JobSubmitResult,
    UpdateOutcome,
)
from .execution import ExecutionLost, JobExecutionContext, StopSignal

if TYPE_CHECKING:
    from .service import BackgroundJobService


@dataclass(frozen=True, slots=True)
class _DomainRole:
    _service: BackgroundJobService
    _types: frozenset[str]

    def _owns(self, job_id: str) -> bool:
        row = self._service.get(job_id)
        return row is not None and row.get("type") in self._types

    def _require_type(self, job_type: str) -> None:
        if job_type not in self._types:
            raise ValueError("job type is outside this domain capability")


class DomainJobQueries(_DomainRole):
    __slots__ = ()

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self._service.get(job_id)
        return row if row is not None and row.get("type") in self._types else None

    def find(self, predicate: JobPredicate, *, statuses: frozenset[str] | None = None,
             cleaned: bool = True) -> list[dict[str, Any]]:
        return self._service.find(lambda row: row.get("type") in self._types and predicate(row),
                                  statuses=statuses, cleaned=cleaned)

    def public_projection(self, job: Mapping[str, Any], *, actor: JobActor | None = None) -> dict[str, Any]:
        self._require_type(str(job.get("type") or ""))
        return self._service.public_projection(job, actor=actor)

    def list_for_user(self, actor: JobActor) -> dict[str, Any]:
        # Public projections are already permission-filtered by the service.
        return self._service.list_for_user(actor)


class DomainJobSubmission(_DomainRole):
    __slots__ = ()

    def submit(self, submission: JobSubmission, *, dedupe: DedupePolicy | None = None) -> JobSubmitResult:
        self._require_type(submission.job_type)
        return self._service.submit(submission, dedupe=dedupe)

    def submit_atomic(self, job_type: str,
                      planner: Callable[[Mapping[str, Mapping[str, Any]]], JobSubmission | dict[str, Any]]) -> JobSubmitResult:
        self._require_type(job_type)
        return self._service.submit_atomic(job_type, planner)


class DomainJobExecution(_DomainRole):
    __slots__ = ()

    def defer(self, job_id: str, *, token: str, delay_seconds: float,
              message: str = "等待后台资源，稍后继续。",
              message_key: str | None = "jobs.deferred") -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.defer_execution(job_id, token=token, delay_seconds=delay_seconds, message=message, message_key=message_key)

    def claim(self, job_id: str, expected_type: str | None = None, *,
              initial: Mapping[str, Any] | None = None) -> ClaimOutcome:
        row = self._service.get(job_id)
        if row is None or row.get("type") not in self._types or (expected_type is not None and row.get("type") != expected_type):
            return ClaimOutcome(ok=False, reason="type-mismatch")
        return self._service.claim(job_id, expected_type=str(row["type"]), initial=initial)

    def execution_context(self, job_id: str, token: str, stop: StopSignal | None = None) -> JobExecutionContext:
        if not self._owns(job_id):
            raise ExecutionLost("task is outside this domain capability")
        return self._service.execution_context(job_id, token, stop)

    def execution_state(self, job_id: str, token: str) -> str:
        return self._service.execution_state(job_id, token) if self._owns(job_id) else "lost"

    def invalidate_execution(self, job_id: str, token: str) -> bool:
        return self._service.invalidate_execution(job_id, token) if self._owns(job_id) else False

    def cancel_requested(self, job_id: str) -> bool:
        return self._service.cancel_requested(job_id) if self._owns(job_id) else True

    def progress(
        self,
        job_id: str,
        *,
        token: str = "",
        percent: int | None = None,
        message: str | None = None,
        message_key: str | None = None,
        message_params: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.progress(job_id, token=token, percent=percent, message=message, message_key=message_key, message_params=message_params, extra=extra)

    def complete(
        self,
        job_id: str,
        *,
        token: str = "",
        message: str | None = None,
        message_key: str | None = None,
        message_params: Mapping[str, Any] | None = None,
        result: Mapping[str, Any] | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.complete(job_id, token=token, message=message, message_key=message_key, message_params=message_params, result=result, extra=extra)

    def record_post_completion_step(self, job_id: str, *, token: str, key: str,
                                    title: str, detail: str) -> bool:
        return self._owns(job_id) and self._service.record_post_completion_step(
            job_id, token=token, key=key, title=title, detail=detail)

    def fail(
        self,
        job_id: str,
        *,
        token: str = "",
        error: str | None = None,
        error_key: str | None = None,
        error_params: Mapping[str, Any] | None = None,
        message: str | None = None,
        message_key: str | None = None,
        message_params: Mapping[str, Any] | None = None,
        ai_error_summary: str | None = None,
        ai_error_used: bool = False,
        ai_error_failed: Any = None,
        extra: Mapping[str, Any] | None = None,
    ) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.fail(job_id, token=token, error=error, error_key=error_key, error_params=error_params, message=message, message_key=message_key, message_params=message_params, ai_error_summary=ai_error_summary, ai_error_used=ai_error_used, ai_error_failed=ai_error_failed, extra=extra)

    def finish_canceled(self, job_id: str, message: str = "任务已取消。", *, token: str = "",
                        commit: Callable[[], None] | None = None) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.finish_canceled(job_id, message, token=token, commit=commit)

    def commit_execution(
        self,
        job_id: str,
        *,
        token: str,
        updates: Mapping[str, Any],
        commit: Callable[[], None],
    ) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.commit_execution(job_id, token=token, updates=updates, commit=commit)

    def enter_uncancelable_phase(self, job_id: str, *, token: str, reason: str) -> UpdateOutcome:
        if not self._owns(job_id):
            return UpdateOutcome(ok=False, reason="type-mismatch")
        return self._service.enter_uncancelable_phase(job_id, token=token, reason=reason)


class DomainJobCoordination(_DomainRole):
    __slots__ = ()

    def reconcile(self, job_type: str, actor: JobActor,
                  builder: Callable[[Mapping[str, Mapping[str, Any]]], list[JobOp]], *, cleanup_first: bool = False) -> int:
        self._require_type(job_type)
        return self._service.reconcile(job_type, actor, builder, cleanup_first=cleanup_first)

    def resolve_series_review(self, job_id: str, *, commit: Callable[[], None], message: str) -> bool:
        self._require_type("series_review")
        return self._service.resolve_series_review(job_id, commit=commit, message=message)


@dataclass(frozen=True, slots=True)
class DomainJobCapabilities:
    queries: DomainJobQueries
    submission: DomainJobSubmission
    execution: DomainJobExecution
    coordination: DomainJobCoordination | None = None


def build_domain_job_capabilities(service: BackgroundJobService, job_types: frozenset[str], *,
                                  coordination: bool = False) -> DomainJobCapabilities:
    if not job_types:
        raise ValueError("job type capability cannot be empty")
    job_types = frozenset(job_types)
    coordination_types = job_types & {"series_review", "scrape_review", "backfill_notice", "acoustic_scan"}
    if coordination and not coordination_types:
        raise ValueError("job type capability has no review coordination")
    return DomainJobCapabilities(
        DomainJobQueries(service, job_types), DomainJobSubmission(service, job_types),
        DomainJobExecution(service, job_types),
        DomainJobCoordination(service, frozenset(coordination_types)) if coordination else None,
    )


@dataclass(frozen=True, slots=True)
class PublicJobQueries:
    _service: BackgroundJobService

    def list_for_user(self, actor: JobActor) -> dict[str, Any]:
        return self._service.list_for_user(actor)


@dataclass(frozen=True, slots=True)
class PublicJobControl:
    _service: BackgroundJobService

    def job_action(self, payload: Mapping[str, Any], actor: JobActor) -> dict[str, Any]:
        return self._service.job_action(dict(payload), actor)


@dataclass(frozen=True, slots=True)
class WorkerJobMaintenance:
    _service: BackgroundJobService

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self._service.get(job_id)

    def queued_jobs(self) -> list[dict[str, Any]]:
        return self._service.queued_jobs()

    def recover_stale(self, stale_after_seconds: float = 30 * 60,
                      max_recoveries: int = 2) -> dict[str, int]:
        return self._service.recover_stale(stale_after_seconds, max_recoveries)

    def expire_queued(self, job_ids: Iterable[str], *, error: str, message: str,
                      error_key: str | None = None, message_key: str | None = None,
                      expected: Mapping[str, Mapping[str, Any]] | None = None) -> int:
        return self._service.expire_queued(
            job_ids, error=error, message=message, error_key=error_key, message_key=message_key, expected=expected,
        )


@dataclass(frozen=True, slots=True)
class WebJobCapabilities:
    queries: PublicJobQueries
    control: PublicJobControl
    submission: DomainJobSubmission


@dataclass(frozen=True, slots=True)
class MediaJobCapabilities:
    queries: DomainJobQueries
    submission: DomainJobSubmission
    execution: DomainJobExecution
    coordination: DomainJobCoordination


@dataclass(frozen=True, slots=True)
class JobCapabilities:
    web: WebJobCapabilities
    maintenance: WorkerJobMaintenance
    agent: DomainJobCapabilities
    media: MediaJobCapabilities
    backfill: DomainJobCapabilities
    quark: DomainJobCapabilities
    pikpak: DomainJobCapabilities
    legacy: DomainJobCapabilities
    aisubs: DomainJobCapabilities
    hardsub: DomainJobCapabilities


def build_job_capabilities(service: BackgroundJobService) -> JobCapabilities:
    legacy = build_domain_job_capabilities(service, frozenset({"subscribe", "upload_finalize"}))
    media = build_domain_job_capabilities(service, frozenset({"media_scan", "acoustic_scan", "series_review", "scrape_review"}), coordination=True)
    assert media.coordination is not None
    backfill = build_domain_job_capabilities(service, frozenset({"backfill_notice"}), coordination=True)
    assert backfill.coordination is not None
    return JobCapabilities(
        WebJobCapabilities(PublicJobQueries(service), PublicJobControl(service), legacy.submission),
        WorkerJobMaintenance(service),
        build_domain_job_capabilities(service, frozenset({"agent_search", "agent_download"})),
        MediaJobCapabilities(media.queries, media.submission, media.execution, media.coordination),
        backfill,
        build_domain_job_capabilities(service, frozenset({"quark_fetch", "quark_netdisk_fetch"})),
        build_domain_job_capabilities(service, frozenset({"pikpak_retrieve", "pikpak_cleanup"})),
        legacy,
        build_domain_job_capabilities(service, frozenset({"ai_subtitle", "ai_subtitle_batch"})),
        build_domain_job_capabilities(service, frozenset({"hardsub"})),
    )
