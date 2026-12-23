"""BackgroundJobService: owner of background-job lifecycle rules.

任务生命周期、可见性、公开字段过滤、清理与恢复规则全部在本服务内;
它只依赖任务存储接口与时钟/随机源等明确能力, 没有 Monitor、qB、NAS、
模型和兼容 HTTP 服务也能完整运行(独立测试见 tests/test_job_domain_service.py)。

迁移语义逐字对齐旧核心(ab_bangumi_monitor.py 10495-10784):
- 取消保护: 已 canceled 的任务拒绝一切更新(含迟到执行者的进度写回)。
- 执行权: claim 原子领取(queued->running + 执行令牌); 令牌失配的迟到
  写回被拒绝(requeue 后被新执行者领取的场景)。
- 读取路径零持久化: 用户列表不写库, 清理结果由后台单飞线程落库;
  删除/取消动作仍然同步持久化。
"""
from __future__ import annotations

import copy
import logging
import math
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from ..domain.pikpak_failures import project_pikpak_job
from ..i18n import DEFAULT_LOCALE as _UI_DEFAULT_LOCALE
from ..i18n import t as _ui_text
from ..i18n.catalog import PARAM_SPECS as _MESSAGE_PARAM_SPECS
from .contracts import (
    ACTIONABLE_STATUSES,
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    ClaimOutcome,
    DedupePolicy,
    DeleteOp,
    InsertOp,
    JobActor,
    JobOp,
    JobPredicate,
    JobSubmission,
    JobSubmitResult,
    UpdateOp,
    UpdateOutcome,
    now_iso,
    parse_iso_timestamp,
)
from .execution import JobExecutionContext, StopSignal, current_scope
from .presentation import public_deep, public_text
from .store import JobStore

if TYPE_CHECKING:
    from .ports import DomainJobCapabilities, JobCapabilities

LOG = logging.getLogger("ab_monitor.jobs")

RETENTION_SECONDS = 24 * 60 * 60
RETENTION_MAX_COMPLETED = 80
USER_LIST_LIMIT = 40
RECOVER_STALE_AFTER_SECONDS = 30 * 60
RECOVER_MAX_RECOVERIES = 2
_IDENTITY_CONTROL_FIELDS = frozenset({
    "id", "type", "owner_id", "owner_name", "system_task", "exec_token",
    "execution_lost", "lease_bound", "cancel_requested", "cancelable", "recovery_count",
    "created_at", "updated_at",
})
_SUBMISSION_OWNED_FIELDS = (_IDENTITY_CONTROL_FIELDS - {"system_task", "cancelable"}) | {
    "status", "title", "percent", "message", "payload", "action_key", "completed_at",
    "error", "result", "ai_error_summary", "ai_error_used", "ai_error_failed",
    "title_key", "title_params", "message_key", "message_params", "error_key", "error_params",
}
_REUSE_RESET_FIELDS = frozenset({
    "completed_at", "error", "ai_error_summary", "ai_error_used", "ai_error_failed",
    "result", "cancel_requested", "recovery_count",
})


def _reject_owned_fields(values: Mapping[str, Any], forbidden: frozenset[str] | set[str]) -> None:
    invalid = set(values) & forbidden
    if invalid:
        raise ValueError("service-owned job fields cannot be overridden: " + ", ".join(sorted(invalid)))


def _validate_submission(submission: JobSubmission) -> None:
    _reject_owned_fields(submission.extra, _SUBMISSION_OWNED_FIELDS)
    if "system_task" in submission.extra and bool(submission.extra["system_task"]) != (submission.actor.user_id == "system"):
        raise ValueError("service-owned system task identity does not match actor")


_PAIRED_TEXT_TRIPLES = (
    ("title", "title_key", "title_params"),
    ("message", "message_key", "message_params"),
    ("error", "error_key", "error_params"),
)


def _zh(key: str, **params: object) -> str:
    """任务规范文本恒为 zh-Hans(去重/追番写入/Android 展示依赖)。"""
    return _ui_text(key, _UI_DEFAULT_LOCALE, **params)


def _normalize_paired_text(values: Mapping[str, Any]) -> dict[str, Any]:
    """成对写入/清理(B1 全栈 i18n):设置规范文本时同时落/清对应键与参数,
    杜绝「已取消仍显示等待中」的残留键;孤键(有键无文本)丢弃。"""
    normalized = dict(values)
    for text_field, key_field, params_field in _PAIRED_TEXT_TRIPLES:
        text_present = text_field in normalized and normalized[text_field] is not None
        if text_present:
            normalized.setdefault(key_field, None)
            normalized.setdefault(params_field, None)
        elif key_field in normalized:
            normalized.pop(key_field, None)
            normalized.pop(params_field, None)
    return normalized


def _apply_submission_text(job: dict[str, Any], submission: JobSubmission) -> None:
    """创建时成对落 title/message 规范文本与展示键(B1)。"""
    if submission.message:
        job["message"] = submission.message
        if submission.message_key:
            job["message_key"] = submission.message_key
            job["message_params"] = copy.deepcopy(dict(submission.message_params or {}))
        else:
            job["message_key"] = None
            job["message_params"] = None
    if submission.title_key:
        job["title_key"] = submission.title_key
        job["title_params"] = copy.deepcopy(dict(submission.title_params or {}))


class JobsRuntime(Protocol):
    @property
    def jobs(self) -> JobCapabilities | None: ...


def resolve_job_capabilities(runtime: JobsRuntime) -> JobCapabilities:
    """Require role capability injection; never expose the engine or old core."""
    from .ports import JobCapabilities
    ports = getattr(runtime, "jobs", None)
    if not isinstance(ports, JobCapabilities):
        raise TypeError("runtime must expose job role capabilities")
    return ports


def _public_message_key(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value


def _public_message_params(key: Any, value: Any, *, diagnostic: bool) -> dict[str, Any] | None:
    """公共投影参数过滤:仅标量;按键声明的参数表白名单过滤未知参数;
    字符串参数沿用与文本字段同款脱敏(绝对路径/凭据替换)。"""
    if not isinstance(value, dict) or not isinstance(key, str) or not key:
        return None
    allowed = _MESSAGE_PARAM_SPECS.get(key)
    items: dict[str, Any] = {}
    for name, raw in value.items():
        if allowed is not None and str(name) not in allowed:
            continue
        if isinstance(raw, (bool, int, float)):
            items[str(name)] = raw
        elif isinstance(raw, str):
            items[str(name)] = public_text(raw, diagnostic=diagnostic)
    return items or None


class BackgroundJobService:
    def __init__(
        self,
        store: JobStore,
        *,
        clock_iso: Callable[[], str] = now_iso,
        id_factory: Callable[[], str] | None = None,
        token_factory: Callable[[], str] | None = None,
        lease_alive: Callable[[str], bool] | None = None,
    ) -> None:
        self._store = store
        self._now = clock_iso
        self._new_id = id_factory or (lambda: secrets.token_urlsafe(12))
        self._new_token = token_factory or (lambda: secrets.token_urlsafe(12))
        self._lease_alive = lease_alive
        self._cleanup_lock = threading.Lock()
        self._cleanup_scheduled = False

    def capabilities(self) -> JobCapabilities:
        from .ports import build_job_capabilities
        return build_job_capabilities(self)

    def domain_ports(self, job_types: frozenset[str], *, coordination: bool = False) -> DomainJobCapabilities:
        from .ports import build_domain_job_capabilities
        return build_domain_job_capabilities(self, job_types, coordination=coordination)

    # ------------------------------------------------------------ projections

    @staticmethod
    def public_projection(job: Mapping[str, Any], *, actor: JobActor | None = None) -> dict[str, Any]:
        """Public field whitelist: owner_id/payload/action_key/cancel_requested 等一律不出。"""
        raw_result = job.get("result")
        result: Mapping[str, Any] = raw_result if isinstance(raw_result, dict) else {}
        public = {
            "id": job.get("id"),
            "type": job.get("type"),
            "status": job.get("status"),
            "percent": max(0, min(100, int(job.get("percent") or 0))),
            "title": job.get("title"),
            "message": job.get("message"),
            "error": job.get("error"),
            "error_code": job.get("error_code"),
            # B1 全栈 i18n:展示键+参数与规范文本成对透出,查看端按界面语言渲染。
            "title_key": _public_message_key(job.get("title_key")),
            "title_params": _public_message_params(job.get("title_key"), job.get("title_params"), diagnostic=bool(actor and actor.is_admin)),
            "message_key": _public_message_key(job.get("message_key")),
            "message_params": _public_message_params(job.get("message_key"), job.get("message_params"), diagnostic=bool(actor and actor.is_admin)),
            "error_key": _public_message_key(job.get("error_key")),
            "error_params": _public_message_params(job.get("error_key"), job.get("error_params"), diagnostic=bool(actor and actor.is_admin)),
            "ai_error_summary": job.get("ai_error_summary"),
            "ai_error_used": bool(job.get("ai_error_used")),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "completed_at": job.get("completed_at"),
            "owner": job.get("owner_name"),
            "mikan_bangumi_id": job.get("mikan_bangumi_id"),
            "dry_run": bool(job.get("dry_run")),
            "result_message": result.get("message"),
            "result_steps": [
                {"title": str(step.get("title") or ""), "detail": str(step.get("detail") or "")}
                for step in (result.get("steps") or [])
                if isinstance(step, dict) and (step.get("title") or step.get("detail"))
            ][:8] or None,
            "waiting": bool(result.get("waiting")),
            "queued": bool(result.get("queued")),
            "cancelable": bool(job.get("cancelable", True)),
            "media_item_id": job.get("media_item_id"),
            "system_task": bool(job.get("system_task")),
            "series_pair": {key: public_text(job["series_pair"].get(key), diagnostic=bool(actor and actor.is_admin)) for key in ("key", "left_title", "right_title")} if isinstance(job.get("series_pair"), dict) else None,
            # AI 字幕任务的阶段/ETA/费用视图(仅该类型任务写入; 其余类型恒 None)。
            "aisubs": public_deep(job.get("aisubs"), diagnostic=bool(actor and actor.is_admin)) if isinstance(job.get("aisubs"), dict) else None,
            "aisubs_batch": public_deep(job.get("aisubs_batch"), diagnostic=bool(actor and actor.is_admin)) if isinstance(job.get("aisubs_batch"), dict) else None,
            **({"hardsub": public_deep(job["hardsub"], diagnostic=bool(actor and actor.is_admin))}
               if isinstance(job.get("hardsub"), dict) else {}),
            # 缺集自动补全的阶段/来源/重试视图(等待卡与后台小寻检索任务共用)。
            "backfill": public_deep(job.get("backfill"), diagnostic=bool(actor and actor.is_admin)) if isinstance(job.get("backfill"), dict) else None,
            # 网盘取回的实时字节/文件/速度/ETA(仅 quark_netdisk_fetch 写入)。
            "netdisk": public_deep(job.get("netdisk"), diagnostic=bool(actor and actor.is_admin)) if isinstance(job.get("netdisk"), dict) else None,
        }

        project_pikpak_job(public)
        for key in ("title", "message", "error", "ai_error_summary", "result_message", "owner"):
            public[key] = public_text(public[key], diagnostic=bool(actor and actor.is_admin))
        return public

    # --------------------------------------------------------------- queries


    def get(self, job_id: str) -> dict[str, Any] | None:
        job = self._store.read().get(str(job_id or ""))
        return copy.deepcopy(job) if isinstance(job, dict) else None

    def find(
        self,
        predicate: JobPredicate,
        *,
        statuses: frozenset[str] | None = None,
        cleaned: bool = True,
    ) -> list[dict[str, Any]]:
        """Read-only scan under the lock; business rules stay in the predicate."""
        with self._store.lock:
            jobs = self._store.read()
            if cleaned:
                jobs = self.cleanup(jobs)
            rows = [
                copy.deepcopy(job)
                for job in jobs.values()
                if isinstance(job, dict)
                and (statuses is None or str(job.get("status") or "") in statuses)
                and predicate(copy.deepcopy(job))
            ]
        rows.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
        return rows

    def queued_jobs(self) -> list[dict[str, Any]]:
        """Worker queue view; expose detached queued rows, never the store map."""
        return self.find(lambda _job: True, statuses=frozenset({"queued"}), cleaned=False)

    @staticmethod
    def cleanup(jobs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Retention: keep active + newest 80 terminal jobs within 24h."""
        now = time.time()
        kept: dict[str, dict[str, Any]] = {}
        completed: list[tuple[float, str, dict[str, Any]]] = []
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            status = str(job.get("status") or "")
            if status not in TERMINAL_STATUSES:
                kept[str(job_id)] = job
                continue
            completed_at = parse_iso_timestamp(str(job.get("completed_at") or job.get("updated_at") or "")) or 0
            if completed_at and now - completed_at <= RETENTION_SECONDS:
                completed.append((completed_at, str(job_id), job))
        for _ts, job_id, job in sorted(completed, reverse=True)[:RETENTION_MAX_COMPLETED]:
            kept[job_id] = job
        return kept

    # ---------------------------------------------------------------- listing

    def list_for_user(self, actor: JobActor) -> dict[str, Any]:
        # 读取路径零持久化: 任务页轮询/SSE 每 2s 一跳, 这里绝不写库; 清理结果
        # 由单飞后台线程按需落库(见 schedule_cleanup_persist)。
        with self._store.lock:
            jobs = self._store.read()
            cleaned = self.cleanup(jobs)
            if cleaned.keys() != jobs.keys():
                self.schedule_cleanup_persist()
            visible_jobs = sorted(
                (job for job in cleaned.values() if isinstance(job, dict)),
                key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""),
                reverse=True,
            )
            recurring_seen: set[tuple[str, str]] = set()
            public_jobs: list[dict[str, Any]] = []
            for job in visible_jobs:
                if str(job.get("owner_id") or "") != actor.user_id and not (actor.is_admin and job.get("system_task")):
                    continue
                if job.get("type") == "agent_download":
                    raw_payload = job.get("payload")
                    payload = raw_payload if isinstance(raw_payload, dict) else {}
                    follow_id = str(payload.get("follow_id") or "").strip()
                    fallback = re.sub(r"\s+", " ", str(job.get("title") or "")).strip().casefold()
                    recurring_key = (str(job.get("owner_id") or ""), follow_id or fallback)
                    if recurring_key in recurring_seen:
                        continue
                    recurring_seen.add(recurring_key)
                public_jobs.append(self.public_projection(job, actor=actor))
        return {
            "ok": True,
            "jobs": public_jobs[:USER_LIST_LIMIT],
            "active_count": sum(1 for item in public_jobs if item.get("status") in ACTIVE_STATUSES),
            "generated_at": self._now(),
        }

    @property
    def cleanup_scheduled(self) -> bool:
        with self._cleanup_lock:
            return self._cleanup_scheduled

    def set_cleanup_scheduled(self, value: bool) -> None:
        """Compat hook for the legacy facade's initialization writes."""
        with self._cleanup_lock:
            self._cleanup_scheduled = value


    def schedule_cleanup_persist(self) -> None:
        """后台单飞持久化清理结果; 失败静默, 下次读取发现脏数据再试。"""
        with self._cleanup_lock:
            if self._cleanup_scheduled:
                return
            self._cleanup_scheduled = True

        def worker() -> None:
            try:
                with self._store.lock:
                    jobs = self._store.read()
                    cleaned = self.cleanup(jobs)
                    if cleaned.keys() != jobs.keys():
                        self._store.replace_all(cleaned)
            except Exception:
                LOG.debug("background jobs cleanup persist failed", exc_info=True)
            finally:
                with self._cleanup_lock:
                    self._cleanup_scheduled = False

        threading.Thread(target=worker, daemon=True, name="bg-jobs-cleanup").start()

    # --------------------------------------------------------------- actions

    def job_action(self, payload: Mapping[str, Any], actor: JobActor) -> dict[str, Any]:
        """User cancel/delete with ownership + system-task permission rules."""
        job_id = str(payload.get("job_id") or "").strip()
        action = str(payload.get("action") or "").strip().lower()
        if not job_id:
            raise ValueError("job_id 不能为空")
        if action not in {"delete", "cancel"}:
            raise ValueError("action 必须是 delete 或 cancel")
        with self._store.lock:
            jobs = self.cleanup(self._store.read())
            job = jobs.get(job_id)
            # 与用户列表一致的可见性: 本人任务 + 管理员可见的系统任务。
            if not isinstance(job, dict) or (
                str(job.get("owner_id") or "") != actor.user_id and not (actor.is_admin and job.get("system_task"))
            ):
                raise ValueError("任务不存在或无权操作")
            status = str(job.get("status") or "")
            if action == "delete":
                if status in ACTIONABLE_STATUSES:
                    raise ValueError("任务尚未完成，请先取消任务")
                jobs.pop(job_id, None)
                self._store.replace_all(jobs, changed_job=job)
                return {"ok": True, "deleted": True, "jobs": self.list_for_user(actor)["jobs"]}
            if status not in {"queued", "running"}:
                return {
                    "ok": False,
                    "cancel_failed": True,
                    "error": "任务已经完成，无法取消",
                    "job": self.public_projection(job, actor=actor),
                }
            if not bool(job.get("cancelable", True)):
                raise ValueError(str(job.get("cancel_block_reason") or "文件已安全落盘，qB 校验阶段不可取消，以免任务停留在不一致状态"))
            now = self._now()
            job["cancel_requested"] = True
            if status == "queued":
                job["status"] = "canceled"
                job["percent"] = 100
                job["message"] = _zh("jobs.canceled")
                job["message_key"] = "jobs.canceled"
                job["message_params"] = {}
                job["completed_at"] = now
            else:
                job["status"] = "canceling"
                job["message"] = _zh("jobs.cancel_requested")
                job["message_key"] = "jobs.cancel_requested"
                job["message_params"] = {}
            job["updated_at"] = now
            jobs[job_id] = job
            self._store.replace_all(jobs, changed_job=job)
        return {"ok": True, "canceled": status == "queued", "cancel_requested": status == "running", "job": self.public_projection(job, actor=actor)}

    # ---------------------------------------------------------------- submit

    def submit(self, submission: JobSubmission, *, dedupe: DedupePolicy | None = None) -> JobSubmitResult:
        """Create a job; "check-then-create" is one atomic storage transaction."""
        _validate_submission(submission)
        if dedupe is not None:
            _reject_owned_fields(dedupe.reuse_updates, _IDENTITY_CONTROL_FIELDS | {"status", "completed_at"})
            if set(dedupe.reuse_reset_fields) - _REUSE_RESET_FIELDS:
                raise ValueError("service-owned fields cannot be reset by terminal reuse")
        job_type = str(submission.job_type or "").strip()
        if not job_type:
            raise ValueError("job type must not be empty")
        with self._store.lock:
            jobs = self.cleanup(self._store.read())
            matcher = dedupe.match if dedupe is not None else None
            existing = None
            if matcher is not None and dedupe is not None:
                candidates = [
                    job
                    for job in jobs.values()
                    if isinstance(job, dict)
                    and job.get("type") == job_type
                    and str(job.get("status") or "") in dedupe.active_statuses
                    and matcher(copy.deepcopy(job))
                ]
                candidates.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
                existing = candidates[0] if candidates else None
            if existing is not None:
                if dedupe is not None and dedupe.persist_on_existing:
                    self._store.replace_all(jobs)
                return JobSubmitResult(job=copy.deepcopy(existing), created=False)
            if dedupe is not None and dedupe.reuse_terminal and matcher is not None:
                terminal = [
                    job
                    for job in jobs.values()
                    if isinstance(job, dict) and job.get("type") == job_type
                    and str(job.get("owner_id") or "") == submission.actor.user_id
                    and job.get("status") in TERMINAL_STATUSES and matcher(copy.deepcopy(job))
                ]
                terminal.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
                if terminal:
                    reusable = terminal[0]
                    now = self._now()
                    reusable.update(_normalize_paired_text(copy.deepcopy(dict(dedupe.reuse_updates))))
                    if submission.actor.display_name:
                        reusable["owner_name"] = submission.actor.display_name
                    # The card may be months old. Only this attempt's time
                    # in the queue counts for FIFO and worker expiry.
                    reusable.update(status="queued", queued_at=now, updated_at=now)
                    # A prior attempt may have been deferred or already
                    # committing. Apply only the new submission's constraints.
                    for field in ("retry_not_before", "cancelable", "cancel_block_reason"):
                        if field in submission.extra:
                            reusable[field] = copy.deepcopy(submission.extra[field])
                        else:
                            reusable.pop(field, None)
                    for key in dedupe.reuse_reset_fields:
                        reusable.pop(key, None)
                    if "error" in dedupe.reuse_reset_fields:
                        reusable.pop("error_key", None)
                        reusable.pop("error_params", None)
                        reusable.pop("error_code", None)
                    if "ai_error_summary" in dedupe.reuse_reset_fields:
                        reusable.pop("ai_error_failed", None)
                    reusable["exec_token"] = self._new_token()
                    reusable.pop("execution_lost", None)
                    reusable.pop("lease_bound", None)
                    jobs[str(reusable.get("id") or "")] = reusable
                    self._store.replace_all(jobs)
                    return JobSubmitResult(job=copy.deepcopy(reusable), created=False, reused=True)
            job_id = submission.job_id or self._new_id()
            if job_id in jobs:
                raise ValueError("job id already exists")
            now = self._now()
            job: dict[str, Any] = {
                "id": job_id,
                "type": job_type,
                "status": "queued",
                "percent": int(submission.percent),
                "title": submission.title,
                "created_at": now,
                "updated_at": now,
                "owner_id": submission.actor.user_id,
                "owner_name": submission.actor.display_name,
            }
            _apply_submission_text(job, submission)
            if submission.idempotency_key:
                job["action_key"] = submission.idempotency_key
            if submission.payload is not None:
                job["payload"] = copy.deepcopy(dict(submission.payload))
            job.update(copy.deepcopy(dict(submission.extra)))
            jobs[job_id] = job
            self._store.replace_all(jobs)
            return JobSubmitResult(job=copy.deepcopy(job), created=True)

    def submit_atomic(
        self,
        job_type: str,
        planner: Callable[[Mapping[str, Mapping[str, Any]]], JobSubmission | dict[str, Any]],
    ) -> JobSubmitResult:
        """Planner-driven atomic submit for business-shaped dedupe rules.

        媒体扫描式规则: 请求的根集合要先扣除已有活动扫描的根, 才能确定
        最终入队内容——"计算+检查+创建"必须整体原子。planner 在锁内收到
        快照只读副本, 返回 JobSubmission(创建)或已有任务 dict(直接返回);
        只有实际创建新任务时才落库(与旧 enqueue_scan 行为一致)。
        """
        with self._store.lock:
            snapshot = self.cleanup(self._store.read())
            scoped = {key: row for key, row in snapshot.items() if isinstance(row, dict) and row.get("type") == job_type}
            choice = planner(copy.deepcopy(scoped))
            if isinstance(choice, dict):
                existing = scoped.get(str(choice.get("id") or ""))
                if existing is None:
                    raise ValueError("planner must return an existing job in its task type")
                return JobSubmitResult(job=copy.deepcopy(existing), created=False)
            assert isinstance(choice, JobSubmission)
            submission = choice
            _validate_submission(submission)
            if not job_type or submission.job_type != job_type:
                raise ValueError("planner submission must match its task type")
            job_id = submission.job_id or self._new_id()
            if job_id in snapshot:
                raise ValueError("job id already exists")
            now = self._now()
            job: dict[str, Any] = {
                "id": job_id,
                "type": job_type,
                "status": "queued",
                "percent": int(submission.percent),
                "title": submission.title,
                "created_at": now,
                "updated_at": now,
                "owner_id": submission.actor.user_id,
                "owner_name": submission.actor.display_name,
            }
            _apply_submission_text(job, submission)
            if submission.idempotency_key:
                job["action_key"] = submission.idempotency_key
            if submission.payload is not None:
                job["payload"] = copy.deepcopy(dict(submission.payload))
            job.update(copy.deepcopy(dict(submission.extra)))
            jobs = snapshot
            jobs[job_id] = job
            self._store.replace_all(jobs)
            return JobSubmitResult(job=copy.deepcopy(job), created=True)

    def reconcile(
        self,
        job_type: str,
        actor: JobActor,
        builder: Callable[[Mapping[str, Mapping[str, Any]]], list[JobOp]],
        *,
        cleanup_first: bool = False,
    ) -> int:
        """Apply a plan within one task type and owner; returns applied op count.

        业务同步器只拿到快照的只读副本; 服务在同一个锁事务里对最新存储
        应用全部操作(CAS 语义由 expect_status_in 保证), 有实际变更才落库。
        """
        with self._store.lock:
            snapshot = self._store.read()
            if cleanup_first:
                snapshot = self.cleanup(snapshot)
            def in_scope(row: Mapping[str, Any]) -> bool:
                return row.get("type") == job_type and str(row.get("owner_id") or "") == actor.user_id

            ops = builder(copy.deepcopy({key: row for key, row in snapshot.items() if isinstance(row, dict) and in_scope(row)}))
            jobs = self._store.read()
            if cleanup_first:
                jobs = self.cleanup(jobs)
            applied = 0
            for op in ops:
                if isinstance(op, InsertOp):
                    fields = copy.deepcopy(dict(op.fields))
                    job_id = str(fields.get("id") or "")
                    if not job_id:
                        continue
                    if not in_scope(fields) or fields.get("status") not in {"queued", "waiting_input"}:
                        continue
                    if any(key in fields for key in ("exec_token", "execution_lost", "lease_bound", "cancel_requested", "recovery_count", "completed_at")):
                        continue
                    existing = jobs.get(job_id)
                    if isinstance(existing, dict) and (not in_scope(existing) or str(existing.get("status") or "") in ACTIVE_STATUSES):
                        continue
                    if fields.get("status") in {"running", "canceling"}:
                        continue
                    fields["owner_name"] = actor.display_name
                    fields["created_at"] = self._now()
                    fields["updated_at"] = fields["created_at"]
                    fields["system_task"] = actor.user_id == "system"
                    jobs[job_id] = fields
                    applied += 1
                elif isinstance(op, UpdateOp):
                    job = jobs.get(op.job_id)
                    if not isinstance(job, dict) or not in_scope(job):
                        continue
                    if op.expect_status_in is not None and str(job.get("status") or "") not in op.expect_status_in:
                        continue
                    updates = copy.deepcopy(dict(op.updates))
                    if set(updates) & (_IDENTITY_CONTROL_FIELDS | {"payload", "action_key"}):
                        continue
                    if job.get("status") in {"running", "canceling", "canceled"} or ("status" in updates and updates["status"] not in {"queued", "waiting_input", "succeeded", "failed", "canceled"}):
                        continue
                    if updates.get("status") == "queued" and job.get("status") in TERMINAL_STATUSES:
                        updates["exec_token"] = self._new_token()
                        job.pop("completed_at", None)
                        job.pop("execution_lost", None)
                    updates["updated_at"] = self._now()
                    if updates.get("status") == "queued":
                        # Zombie expiry ages by queued_at or created_at; a
                        # requeued terminal row must not inherit its old age.
                        updates["queued_at"] = updates["updated_at"]
                    if updates.get("status") in TERMINAL_STATUSES:
                        updates["completed_at"] = updates["updated_at"]
                    job.update(updates)
                    jobs[op.job_id] = job
                    applied += 1
                elif isinstance(op, DeleteOp):
                    job = jobs.get(op.job_id)
                    if not isinstance(job, dict) or not in_scope(job):
                        continue
                    if isinstance(job, dict) and job.get("status") in {"running", "canceling"}:
                        continue
                    if jobs.pop(op.job_id, None) is not None:
                        applied += 1
            if applied:
                self._store.replace_all(jobs)
            return applied

    # ------------------------------------------------------------- execution

    def claim(
        self,
        job_id: str,
        expected_type: str | None = None,
        *,
        initial: Mapping[str, Any] | None = None,
    ) -> ClaimOutcome:
        """Atomically flip queued -> running and mint an execution token.

        失败者(任务不存在/类型不符/非 queued)拿不到 token, 不能执行处理器;
        token 失配的迟到写回会在 progress/complete/fail 处被拒绝。
        """
        if initial is not None:
            _reject_owned_fields(initial, _IDENTITY_CONTROL_FIELDS | {"status", "completed_at", "payload", "action_key"})
        with self._store.lock:
            scope = current_scope(job_id)
            if scope is not None and scope.stopped.is_set():
                return ClaimOutcome(ok=False, reason="execution-lost")
            jobs = self._store.read()
            job = jobs.get(str(job_id or ""))
            if not isinstance(job, dict):
                return ClaimOutcome(ok=False, reason="missing")
            if expected_type is not None and job.get("type") != expected_type:
                return ClaimOutcome(ok=False, reason="type-mismatch")
            if job.get("status") != "queued":
                return ClaimOutcome(ok=False, reason="not-queued")
            token = self._new_token()
            job["status"] = "running"
            job["exec_token"] = token
            job["lease_bound"] = scope is not None
            job.pop("execution_lost", None)
            if initial is not None:
                job.update(_normalize_paired_text(copy.deepcopy(dict(initial))))
            job["updated_at"] = self._now()
            jobs[str(job_id)] = job
            self._store.replace_all(jobs)
            if scope is not None:
                scope.bind(lambda: self.invalidate_execution(job_id, token))
                if scope.stopped.is_set():
                    return ClaimOutcome(ok=False, reason="execution-lost")
            return ClaimOutcome(ok=True, token=token, job=copy.deepcopy(job))

    def execution_context(self, job_id: str, token: str, stop: StopSignal | None = None) -> JobExecutionContext:
        return JobExecutionContext(
            job_id, token,
            lambda: self.execution_state(job_id, token),
            lambda: self.invalidate_execution(job_id, token),
            lambda callback: self.commit_execution(job_id, token=token, updates={}, commit=callback),
            stop,
        )

    def execution_state(self, job_id: str, token: str) -> str:
        with self._store.lock:
            scope = current_scope(job_id)
            if scope is not None and scope.stopped.is_set():
                return "lost"
            job = self._store.read().get(job_id)
            if not isinstance(job, dict) or not token or job.get("exec_token") != token:
                return "lost"
            if job.get("status") not in {"running", "canceling"} or job.get("execution_lost"):
                return "lost"
            return "cancel-requested" if job.get("cancel_requested") or job.get("status") == "canceling" else "active"

    def invalidate_execution(self, job_id: str, token: str) -> bool:
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(job_id)
            if not isinstance(job, dict) or not token or job.get("exec_token") != token:
                return False
            if job.get("status") not in {"running", "canceling"}:
                return False
            job["exec_token"] = self._new_token()
            job["execution_lost"] = True
            job["updated_at"] = self._now()
            self._store.replace_all(jobs)
            return True

    def defer_execution(self, job_id: str, *, token: str, delay_seconds: float,
                        message: str = "等待后台资源，稍后继续。",
                        message_key: str | None = "jobs.deferred") -> UpdateOutcome:
        """Yield a live claim; revoke its token before exposing queued work.

        Only this lifecycle owner may transition running back to queued. An
        accepted cancellation, terminal state or lost scope always wins.
        """
        if (isinstance(delay_seconds, bool) or not isinstance(delay_seconds, (int, float))
                or not math.isfinite(delay_seconds) or not 1 <= delay_seconds <= 3600):
            raise ValueError("invalid deferred execution delay")
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(job_id)
            if not isinstance(job, dict):
                return UpdateOutcome(ok=False, reason="missing")
            reason = self._update_rejection(job_id, job, token, {"status": "queued"})
            if reason or job.get("execution_lost"):
                return UpdateOutcome(ok=False, reason=reason or "execution-lost", job=copy.deepcopy(job))
            timestamp = self._now()
            deferred: dict[str, Any] = {"message": message}
            if message_key and message == _zh("jobs.deferred"):
                deferred["message_key"] = message_key
                deferred["message_params"] = {}
            job.update(_normalize_paired_text({
                **deferred,
                "status": "queued", "exec_token": self._new_token(), "updated_at": timestamp,
                "queued_at": timestamp, "retry_not_before": time.time() + delay_seconds,
            }))
            self._store.replace_all(jobs)
            return UpdateOutcome(ok=True, job=copy.deepcopy(job))

    def commit_execution(
        self,
        job_id: str,
        *,
        token: str,
        updates: Mapping[str, Any],
        commit: Callable[[], None],
    ) -> UpdateOutcome:
        """Validate ownership before a synchronous business decision is persisted."""
        _reject_owned_fields(updates, _IDENTITY_CONTROL_FIELDS)
        if "status" in updates and updates["status"] not in {"waiting_input", "succeeded", "failed", "canceled"}:
            raise ValueError("service-owned transition is invalid for business commit")
        updates = _normalize_paired_text(updates)
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(job_id)
            if not isinstance(job, dict):
                return UpdateOutcome(ok=False, reason="missing")
            reason = self._update_rejection(job_id, job, token, updates)
            if reason:
                return UpdateOutcome(ok=False, reason=reason, job=copy.deepcopy(job))
            if (job.get("cancel_requested") or job.get("status") == "canceling") and updates.get("status") != "canceled":
                return UpdateOutcome(ok=False, reason="cancel-requested", job=copy.deepcopy(job))
            commit()
            job.update(copy.deepcopy(dict(updates)))
            job["updated_at"] = self._now()
            self._store.replace_all(jobs, changed_job=job)
            return UpdateOutcome(ok=True, job=copy.deepcopy(job))


    def enter_uncancelable_phase(self, job_id: str, *, token: str, reason: str) -> UpdateOutcome:
        """Atomically reject accepted cancellation before an irreversible phase."""
        return self._guarded_update(job_id, token, {"status": "running", "cancelable": False, "cancel_block_reason": reason}, allow_cancelable=True)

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
        updates: dict[str, Any] = {}
        if percent is not None:
            updates["percent"] = int(percent)
        if message is not None:
            updates["message"] = message
            if message_key:
                updates["message_key"] = message_key
                updates["message_params"] = copy.deepcopy(dict(message_params or {}))
        if extra is not None:
            _reject_owned_fields(extra, _IDENTITY_CONTROL_FIELDS | {"completed_at", "payload", "action_key"})
            if "status" in extra and extra["status"] != "waiting_input":
                raise ValueError("service-owned progress transition must be waiting_input")
            updates.update(dict(extra))
        # 即便无字段变更也刷新 updated_at: 长任务保活写(维持在 30 分钟
        # stale 恢复阈值之外), 与旧 toucher 线程的语义一致。
        return self._guarded_update(job_id, token, updates, touch_always=True)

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
        updates: dict[str, Any] = {"status": "succeeded", "percent": 100, "completed_at": self._now()}
        if message is not None:
            updates["message"] = message
            if message_key:
                updates["message_key"] = message_key
                updates["message_params"] = copy.deepcopy(dict(message_params or {}))
        if result is not None:
            updates["result"] = copy.deepcopy(dict(result))
        if extra is not None:
            _reject_owned_fields(extra, _IDENTITY_CONTROL_FIELDS | {"status", "percent", "completed_at", "payload", "action_key"})
            updates.update(dict(extra))
        return self._guarded_update(job_id, token, updates)

    def record_post_completion_step(self, job_id: str, *, token: str, key: str,
                                    title: str, detail: str) -> bool:
        """Record one follow-up outcome for the claim that completed a job."""
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(job_id)
            if not job or job.get("status") != "succeeded" or not token or job.get("exec_token") != token:
                return False
            result = job.setdefault("result", {})
            steps = result.setdefault("steps", [])
            if any(isinstance(step, dict) and step.get("key") == key for step in steps):
                return False
            steps.append({"key": key, "title": title, "detail": detail})
            job["updated_at"] = self._now()
            self._store.replace_all(jobs)
            return True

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
        updates: dict[str, Any] = {"status": "failed", "percent": 100, "completed_at": self._now()}
        if error is not None:
            updates["error"] = error
            if error_key:
                updates["error_key"] = error_key
                updates["error_params"] = copy.deepcopy(dict(error_params or {}))
        if message is not None and message_key:
            updates["message_key"] = message_key
            updates["message_params"] = copy.deepcopy(dict(message_params or {}))
        if ai_error_summary is not None:
            updates["ai_error_summary"] = ai_error_summary
            updates["ai_error_used"] = ai_error_used
            if ai_error_failed is not None:
                updates["ai_error_failed"] = ai_error_failed
        if message is not None:
            updates["message"] = message
        if extra is not None:
            _reject_owned_fields(extra, _IDENTITY_CONTROL_FIELDS | {"status", "percent", "completed_at", "payload", "action_key"})
            updates.update(dict(extra))
        return self._guarded_update(job_id, token, updates)

    def finish_canceled(self, job_id: str, message: str = "任务已取消。", *, token: str = "",
                        commit: Callable[[], None] | None = None) -> UpdateOutcome:
        # B1:默认取消文案携带展示键;自定义文案按成对规则清键(无键文本兜底)。
        updates: dict[str, Any] = {"status": "canceled", "percent": 100, "message": message, "completed_at": self._now()}
        if message == _zh("jobs.canceled"):
            updates["message_key"] = "jobs.canceled"
            updates["message_params"] = {}
        if commit is not None:
            return self.commit_execution(job_id, token=token, updates=updates, commit=commit)
        return self._guarded_update(
            job_id,
            token,
            updates,
        )

    def cancel_requested(self, job_id: str) -> bool:
        with self._store.lock:
            job = self._store.read().get(str(job_id or ""))
            return bool(isinstance(job, dict) and (job.get("cancel_requested") or job.get("status") in {"canceled", "canceling"}))

    def _guarded_update(
        self,
        job_id: str,
        token: str | None,
        updates: Mapping[str, Any],
        *,
        touch_always: bool = False,
        allow_cancelable: bool = False,
    ) -> UpdateOutcome:
        forbidden = _IDENTITY_CONTROL_FIELDS - ({"cancelable"} if allow_cancelable else set())
        _reject_owned_fields(updates, forbidden)
        updates = _normalize_paired_text(updates)
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(str(job_id or ""))
            if not isinstance(job, dict):
                return UpdateOutcome(ok=False, reason="missing")
            reason = self._update_rejection(job_id, job, token, updates)
            if reason:
                return UpdateOutcome(ok=False, reason=reason, job=copy.deepcopy(job))
            if updates or touch_always:
                job.update(copy.deepcopy(dict(updates)))
                job["updated_at"] = self._now()
                jobs[str(job_id)] = job
                if updates.get("status") in TERMINAL_STATUSES:
                    self._store.replace_all(jobs, changed_job=job)
                else:
                    self._store.replace_all(jobs)
            return UpdateOutcome(ok=True, job=copy.deepcopy(job))

    @staticmethod
    def _update_rejection(job_id: str, job: Mapping[str, Any], token: str | None, updates: Mapping[str, Any]) -> str:
        if job.get("status") == "canceled":
            return "canceled"
        scope = current_scope(job_id)
        if scope is not None and scope.stopped.is_set():
            return "execution-lost"
        expected = str(job.get("exec_token") or "")
        if (expected and token != expected) or (token and token != expected):
            return "stale-token"
        status = str(job.get("status") or "")
        if status in TERMINAL_STATUSES:
            return "terminal"
        if token is not None:
            if not token:
                return "missing-token"
            if status not in {"running", "canceling"}:
                return "not-running"
        elif status in {"running", "canceling"} or updates.get("status") == "running":
            return "missing-token"
        target = updates.get("status")
        if (job.get("cancel_requested") or status == "canceling") and target not in {None, "canceled"}:
            return "cancel-requested"
        return ""

    # ------------------------------------------------------------- lifecycle

    def recover_stale(
        self,
        stale_after_seconds: float = RECOVER_STALE_AFTER_SECONDS,
        max_recoveries: int = RECOVER_MAX_RECOVERIES,
    ) -> dict[str, int]:
        """Requeue/cancel/fail orphaned running jobs whose executor went away."""
        now = time.time()
        recovered = 0
        canceled = 0
        failed = 0
        with self._store.lock:
            jobs = self._store.read()
            changed = False
            for job in jobs.values():
                if not isinstance(job, dict) or job.get("status") not in {"running", "canceling"}:
                    continue
                alive = self._lease_alive(str(job.get("id") or "")) if self._lease_alive is not None else False
                if alive and not job.get("execution_lost"):
                    continue
                lost = bool(job.get("execution_lost")) or bool(job.get("lease_bound") and self._lease_alive is not None and not alive)
                updated_at = parse_iso_timestamp(str(job.get("updated_at") or job.get("created_at") or ""))
                if not lost and updated_at and now - updated_at < max(float(stale_after_seconds), 60.0):
                    continue
                # Revoke immediately, including the interval before a new claim.
                job["exec_token"] = self._new_token()
                job.pop("execution_lost", None)
                timestamp = self._now()
                if job.get("cancel_requested") or job.get("status") == "canceling":
                    job.update(
                        status="canceled",
                        percent=100,
                        message=_zh("jobs.recovery.canceled_safe"),
                        message_key="jobs.recovery.canceled_safe",
                        message_params={},
                        completed_at=timestamp,
                        updated_at=timestamp,
                    )
                    canceled += 1
                    changed = True
                    continue
                recovery_count = int(job.get("recovery_count") or 0) + 1
                job["recovery_count"] = recovery_count
                if recovery_count > max(int(max_recoveries), 0):
                    job.update(
                        status="failed",
                        percent=100,
                        error=_zh("jobs.recovery.thread_lost"),
                        error_key="jobs.recovery.thread_lost",
                        message=_zh("jobs.recovery.stopped_retry"),
                        message_key="jobs.recovery.stopped_retry",
                        message_params={},
                        completed_at=timestamp,
                        updated_at=timestamp,
                    )
                    failed += 1
                else:
                    # Reset queued_at: zombie expiry ages by "queued_at or
                    # created_at" (worker._job_age_seconds). Without the reset a
                    # long task (quark 2h / pikpak 4h) recovered after a worker
                    # restart is immediately expired as a zombie on the next
                    # tick, defeating the whole recovery promise
                    # (audit 2026-10-11 BE-OPS-04; media_scan hit the same
                    # class of bug in production and was exempted instead).
                    job.update(
                        status="queued",
                        percent=max(4, min(10, int(job.get("percent") or 4))),
                        message=_zh("jobs.recovery.auto", count=recovery_count, max=max_recoveries),
                        message_key="jobs.recovery.auto",
                        message_params={"count": recovery_count, "max": int(max_recoveries)},
                        queued_at=timestamp,
                        updated_at=timestamp,
                    )
                    job.pop("completed_at", None)
                    recovered += 1
                changed = True
            if changed:
                self._store.replace_all(jobs)
        return {"recovered": recovered, "canceled": canceled, "failed": failed}

    def fail_after_standalone_restart(self) -> None:
        """Historical standalone startup policy; never used by modern Web/Worker.

        The standalone process also owns execution threads, so its queued and
        running tasks lose their executor on restart. Modern Web and Worker
        have separate lifetimes and keep their existing reconciliation policy.
        """
        with self._store.lock:
            jobs = self._store.read()
            changed = False
            for job in jobs.values():
                if not isinstance(job, dict) or job.get("status") not in {"queued", "running"}:
                    continue
                timestamp = self._now()
                job.update(_normalize_paired_text(
                    dict(
                        status="failed", percent=100, error="服务重启，后台任务未完成",
                        message="服务重启导致该后台任务中断，请确认状态后重新提交。",
                        completed_at=timestamp, updated_at=timestamp,
                    )
                ))
                changed = True
            cleaned = self.cleanup(jobs)
            if changed or cleaned.keys() != jobs.keys():
                self._store.replace_all(cleaned)

    def recover_after_restart(self, *, requeue: bool) -> dict[str, int]:
        """Startup reconciliation. requeue=True (worker): resume resumable jobs.

        requeue=False (web 进程)是刻意的 no-op: Web 启动绝不能重排或弄死
        Worker 正在执行的任务(独立部署下两者生命周期互不相关)。
        """
        if not requeue:
            return {"requeued": 0, "canceled": 0}
        failed = 0
        requeued = 0
        canceled = 0
        with self._store.lock:
            jobs = self._store.read()
            changed = False
            for job in jobs.values():
                if not isinstance(job, dict) or job.get("status") not in {"running", "canceling"}:
                    continue
                if self._lease_alive is not None and self._lease_alive(str(job.get("id") or "")):
                    # First-upgrade records may predate lease_bound. Keep their
                    # live claim intact, but recover promptly once its lease dies.
                    if not job.get("lease_bound"):
                        job["lease_bound"] = True
                        changed = True
                    continue
                job["exec_token"] = self._new_token()
                if job.get("cancel_requested") or job.get("status") == "canceling":
                    job.update(
                        status="canceled",
                        percent=100,
                        message=_zh("jobs.recovery.restart_canceled"),
                        message_key="jobs.recovery.restart_canceled",
                        message_params={},
                        completed_at=self._now(),
                        updated_at=self._now(),
                    )
                    canceled += 1
                else:
                    recovery_count = int(job.get("recovery_count") or 0) + 1
                    job["recovery_count"] = recovery_count
                    if recovery_count > RECOVER_MAX_RECOVERIES:
                        job.update(status="failed", percent=100, error=_zh("jobs.recovery.thread_lost"), error_key="jobs.recovery.thread_lost", message=_zh("jobs.recovery.stopped_retry"), message_key="jobs.recovery.stopped_retry", message_params={}, completed_at=self._now(), updated_at=self._now())
                        failed += 1
                        changed = True
                        continue
                    job.pop("completed_at", None)
                    job.pop("execution_lost", None)
                    # queued_at reset: see recover_stale -- the zombie age anchor
                    # must follow the requeue, not the original creation time.
                    job.update(
                        status="queued",
                        percent=max(4, min(10, int(job.get("percent") or 4))),
                        message=_zh("jobs.recovery.requeued"),
                        message_key="jobs.recovery.requeued",
                        message_params={},
                        queued_at=self._now(),
                        updated_at=self._now(),
                    )
                    requeued += 1
                changed = True
            if changed:
                self._store.replace_all(jobs)
        return {"requeued": requeued, "canceled": canceled, "failed": failed}

    def resolve_series_review(self, job_id: str, *, commit: Callable[[], None], message: str) -> bool:
        """Manual review owns the decision and revokes an outstanding LLM claim."""
        with self._store.lock:
            jobs = self._store.read()
            job = jobs.get(job_id)
            if isinstance(job, dict) and job.get("type") != "series_review":
                return False
            commit()
            if isinstance(job, dict):
                job.update(_normalize_paired_text(
                    dict(status="succeeded", percent=100, message=message, exec_token=self._new_token(), completed_at=self._now(), updated_at=self._now())
                ))
                job.pop("execution_lost", None)
                self._store.replace_all(jobs)
        return True

    def expire_queued(self, job_ids: Iterable[str], *, error: str, message: str,
                      error_key: str | None = None, message_key: str | None = None,
                      expected: Mapping[str, Mapping[str, Any]] | None = None) -> int:
        """Queue controller transition; never interfere with a claimed/waiting job."""
        expired = 0
        with self._store.lock:
            jobs = self._store.read()
            for job_id in job_ids:
                job = jobs.get(job_id)
                if not isinstance(job, dict) or job.get("status") != "queued":
                    continue
                # Queued -> terminal -> queued can reuse the same id between
                # the worker's age check and this transaction.
                if expected is not None and expected.get(job_id) != job:
                    continue
                job.update(_normalize_paired_text({
                    "status": "failed", "percent": 100, "error": error, "message": message,
                    **({"error_key": error_key} if error_key else {}),
                    **({"message_key": message_key} if message_key else {}),
                    "completed_at": self._now(), "updated_at": self._now(), "exec_token": self._new_token(),
                }))
                expired += 1
            if expired:
                self._store.replace_all(jobs)
        return expired
