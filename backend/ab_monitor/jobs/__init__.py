"""Independent background job domain (任务域).

对外出口: 契约类型、任务存储、任务服务与旧入口兼容门面。本包不依赖旧
Monitor 核心; 独立构建方式见 integrations/legacy.py 的 build_runtime。
"""
from __future__ import annotations

from .contracts import (
    ACTIONABLE_STATUSES,
    ACTIVE_STATUSES,
    CLAIMABLE_STATUSES,
    TERMINAL_STATUSES,
    ClaimOutcome,
    DedupePolicy,
    DeleteOp,
    InsertOp,
    JobActor,
    JobOp,
    JobPredicate,
    JobStatus,
    JobSubmission,
    JobSubmitResult,
    UpdateOp,
    UpdateOutcome,
)
from .legacy_bridge import (
    MonitorJobsBridgeMixin,
    submit_subscribe_job,
    submit_upload_finalize_job,
)
from .legacy_execution import LegacyJobExecutionAdapter
from .registry import ExecutionSpec, JobExecutionRegistry, default_execution_specs
from .service import BackgroundJobService, JobsRuntime, resolve_job_capabilities
from .store import JOB_CACHE_KEY, JOB_NAMESPACE, JobStore, LifetimeJobStore, SqliteJobStore

__all__ = [
    "ACTIONABLE_STATUSES",
    "ACTIVE_STATUSES",
    "CLAIMABLE_STATUSES",
    "JOB_CACHE_KEY",
    "JOB_NAMESPACE",
    "TERMINAL_STATUSES",
    "BackgroundJobService",
    "ClaimOutcome",
    "DedupePolicy",
    "DeleteOp",
    "ExecutionSpec",
    "InsertOp",
    "JobActor",
    "JobExecutionRegistry",
    "JobOp",
    "JobPredicate",
    "JobStatus",
    "JobStore",
    "JobSubmission",
    "JobSubmitResult",
    "JobsRuntime",
    "LegacyJobExecutionAdapter",
    "LifetimeJobStore",
    "MonitorJobsBridgeMixin",
    "SqliteJobStore",
    "UpdateOp",
    "UpdateOutcome",
    "default_execution_specs",
    "resolve_job_capabilities",
    "submit_subscribe_job",
    "submit_upload_finalize_job",
]
