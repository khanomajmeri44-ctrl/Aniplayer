"""Compatibility facade: legacy Monitor job entry points delegate to the service.

规则的实际拥有者是 BackgroundJobService; 本模块只保留旧名字和旧返回形状,
让独立旧入口保留固定签名。组装必须在使用门面前显式设置 background_jobs。
"""
from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..uploads.conflicts import UploadConflictService

from ..uploads.ownership import qb_finalization_receipt
from .contracts import ACTIONABLE_STATUSES, TERMINAL_STATUSES, DedupePolicy, JobActor, JobSubmission
from .legacy_execution import LegacyJobExecutionAdapter
from .ports import DomainJobSubmission
from .service import BackgroundJobService
from .store import JobStore

ActorLike = Mapping[str, Any]


class MonitorJobsBridgeMixin:
    _job_execution: LegacyJobExecutionAdapter
    # The standalone composition explicitly owns these bindings. Modern
    # consumers receive role ports directly and never construct this facade.
    background_jobs: BackgroundJobService
    upload_conflicts: UploadConflictService
    # Whole-document access belongs only to the legacy compatibility facade.
    # Modern consumers receive background_jobs, never this storage capability.
    _background_job_store: JobStore
    _recover_jobs_on_restart: bool
    _standalone_jobs: bool = False
    # 旧核心基类提供的执行/领域能力(仅供兼容门面与执行适配器使用)。
    record_user_mikan_follow: Callable[..., Any]

    # ---- storage primitives (legacy names) ----

    def _background_jobs_unlocked(self) -> dict[str, Any]:
        return self._background_job_store.read()

    def _save_background_jobs_unlocked(self, jobs: dict[str, Any]) -> None:
        self._background_job_store.replace_all(jobs)

    def _public_job(self, job: dict[str, Any]) -> dict[str, Any]:
        return BackgroundJobService.public_projection(job)

    def _set_background_job(self, job_id: str, **updates: Any) -> dict[str, Any] | None:
        # The historical setter may update an unclaimed queued record. Claimed
        # records still require the execution token, through the service rule.
        # This hook is deliberately absent from the public service interface.
        return self.background_jobs._guarded_update(job_id, None, updates).job

    def _background_job_cancel_requested(self, job_id: str) -> bool:
        return self.background_jobs.cancel_requested(job_id)

    def _finish_canceled_background_job(self, job_id: str, message: str = "任务已取消。") -> None:
        self.background_jobs.finish_canceled(job_id, message)

    def cleanup_background_jobs_unlocked(self, jobs: dict[str, Any]) -> dict[str, Any]:
        return BackgroundJobService.cleanup(jobs)

    # ---- lifecycle ----

    def recover_stale_background_jobs(
        self,
        stale_after_seconds: float = 30 * 60,
        max_recoveries: int = 2,
    ) -> dict[str, int]:
        return self.background_jobs.recover_stale(
            stale_after_seconds=stale_after_seconds,
            max_recoveries=max_recoveries,
        )

    def mark_stale_background_jobs(self) -> None:
        if self._standalone_jobs:
            self.background_jobs.fail_after_standalone_restart()
            return
        self.background_jobs.recover_after_restart(requeue=self._recover_jobs_on_restart)

    def _schedule_background_jobs_cleanup_persist(self) -> None:
        self.background_jobs.schedule_cleanup_persist()

    @property
    def _jobs_cleanup_scheduled(self) -> bool:
        return self.background_jobs.cleanup_scheduled

    @_jobs_cleanup_scheduled.setter
    def _jobs_cleanup_scheduled(self, value: bool) -> None:
        self.background_jobs.set_cleanup_scheduled(bool(value))

    # ---- user-facing payloads ----

    def jobs_payload(self, user: dict[str, Any]) -> dict[str, Any]:
        return self.background_jobs.list_for_user(self._actor(user))

    def job_action_payload(self, payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        return self.background_jobs.job_action(payload, self._actor(user))

    def _actor(self, user: ActorLike) -> JobActor:
        # ModernMonitor 不注入 auth 属性; 与服务端语义一致: 有注入的认证对象
        # 用它判定管理员, 否则回退会话里的角色字段(修复过生产 500 的口径)。
        return JobActor.from_user(user, auth=getattr(self, "auth", None))

    # ---- job creation entry points (atomic in the service) ----

    def enqueue_subscribe_job(
        self,
        payload: dict[str, Any],
        user: dict[str, Any],
        start_thread: bool = True,
    ) -> dict[str, Any]:
        return submit_subscribe_job(
            self.background_jobs,
            payload,
            user,
            record_follow=self.record_user_mikan_follow,
            start_executor=self._spawn_subscribe_worker if start_thread else None,
        )

    def _spawn_subscribe_worker(self, job_id: str) -> None:
        threading.Thread(target=self._job_execution.run_subscribe_job, args=(job_id,), daemon=True).start()

    def _subscribe_job_worker(self, job_id: str) -> None:
        self._job_execution.run_subscribe_job(job_id)

    def enqueue_upload_finalize_job(
        self,
        torrent_hashes: Iterable[str],
        user: dict[str, Any],
        title: str,
        *,
        save_path: str = "",
        reannounce: bool = False,
        start_thread: bool = False,
        expected_tasks: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return submit_upload_finalize_job(
            self.background_jobs,
            torrent_hashes,
            user,
            title,
            save_path=save_path,
            reannounce=reannounce,
            expected_tasks=expected_tasks,
            start_executor=self._spawn_upload_finalize_worker if start_thread else None,
        )

    def _spawn_upload_finalize_worker(self, job_id: str) -> None:
        threading.Thread(target=self._job_execution.run_upload_finalize_job, args=(job_id,), daemon=True).start()

    def _upload_finalize_job_worker(self, job_id: str) -> None:
        self._job_execution.run_upload_finalize_job(job_id)

    def ensure_upload_targets_available(self, torrent_hashes: Iterable[str]) -> None:
        return self.upload_conflicts.ensure_available(torrent_hashes)


def _normalize_hashes(torrent_hashes: Iterable[str]) -> set[str]:
    return {
        str(value or "").lower().strip()
        for value in torrent_hashes
        if re.fullmatch(r"[a-f0-9]{40}", str(value or "").lower().strip())
    }


def submit_subscribe_job(
    service: BackgroundJobService | DomainJobSubmission,
    payload: Mapping[str, Any],
    user: ActorLike,
    *,
    record_follow: Callable[..., Any],
    start_executor: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Subscribe job creation: dedupe + follow recording; execution stays legacy."""
    action_key = str(payload.get("client_action_key") or "")[:240]
    actor = JobActor.from_user(user)
    owner_id = actor.user_id
    title = str(payload.get("display_title") or payload.get("title") or f"Mikan #{payload.get('mikan_bangumi_id') or '-'}")[:160]
    requested_mikan_id = str(payload.get("mikan_bangumi_id") or "")

    def same_subscription(job: Mapping[str, Any]) -> bool:
        if str(job.get("owner_id") or "") != owner_id:
            return False
        same_action = bool(action_key) and str(job.get("action_key") or "") == action_key
        same_target = (
            job.get("type") == "subscribe"
            and requested_mikan_id
            and str(job.get("mikan_bangumi_id") or "") == requested_mikan_id
        )
        return bool(same_action or same_target)

    result = service.submit(
        JobSubmission(
            job_type="subscribe",
            title=f"追番：{title}",
            # B1 全栈 i18n:规范文本 + 展示键成对(title/message 文本保持逐字
            # 不变——旧任务去重与追番写入依赖;展示键供 Web 查看时渲染)。
            title_key="jobs.subscribe.title",
            title_params={"title": title},
            actor=actor,
            message="已加入后台任务队列，可以继续使用页面。",
            message_key="jobs.subscribe.queued",
            payload=payload,
            idempotency_key=action_key,
            percent=4,
            extra={
                "mikan_bangumi_id": payload.get("mikan_bangumi_id"),
                "dry_run": bool(payload.get("dry_run")),
            },
        ),
        dedupe=DedupePolicy(match=same_subscription, active_statuses=frozenset({"queued", "running"})),
    )
    job = result.job
    if not payload.get("dry_run"):
        record_follow(
            dict(user),
            payload.get("mikan_bangumi_id"),
            title,
            source_job_id=str(job.get("id") or ""),
            overwrite=False,
        )
    if result.created and start_executor is not None:
        start_executor(str(job["id"]))
    public = BackgroundJobService.public_projection(job)
    if not result.created:
        return {"ok": True, "background": True, "existing": True, "job": public}
    return {"ok": True, "background": True, "job": public}


def submit_upload_finalize_job(
    service: BackgroundJobService | DomainJobSubmission,
    torrent_hashes: Iterable[str],
    user: ActorLike,
    title: str,
    *,
    save_path: str = "",
    reannounce: bool = False,
    upload_session_id: str = "",
    expected_tasks: dict[str, Any] | None = None,
    start_executor: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    hashes = sorted(_normalize_hashes(torrent_hashes))
    if not hashes:
        return {"ok": True, "background": False}
    actor = JobActor.from_user(user)
    action_key = "upload-finalize:" + ",".join(hashes)
    payload: dict[str, Any] = {
        "torrent_hashes": hashes, "save_path": str(save_path or "")[:1024], "reannounce": bool(reannounce),
    }
    if upload_session_id:
        payload["upload_session_id"] = upload_session_id
    if expected_tasks is not None:
        payload["expected_tasks"] = {
            digest: receipt for digest in hashes if (receipt := qb_finalization_receipt(expected_tasks.get(digest))) is not None
        }

    def same_finalization(job: Mapping[str, Any]) -> bool:
        if job.get("action_key") != action_key:
            return False
        previous = job.get("payload")
        if upload_session_id:
            return (
                job.get("owner_id") == actor.user_id and isinstance(previous, dict)
                and previous.get("upload_session_id") == upload_session_id
            )
        if expected_tasks is not None and (
            not isinstance(previous, dict) or previous.get("expected_tasks") != payload["expected_tasks"]
        ):
            return False
        return str(job.get("status") or "") in ACTIONABLE_STATUSES

    result = service.submit(
        JobSubmission(
            job_type="upload_finalize",
            title=f"上传处理：{str(title or '本地文件')[:120]}",
            actor=actor,
            message="文件已安全落盘，正在等待 qB 后台校验。",
            payload=payload,
            idempotency_key=action_key,
            percent=68,
            extra={"cancelable": False},
        ),
        dedupe=DedupePolicy(
            match=same_finalization,
            active_statuses=ACTIONABLE_STATUSES | TERMINAL_STATUSES if upload_session_id else ACTIONABLE_STATUSES,
        ),
    )
    if result.created and start_executor is not None:
        start_executor(str(result.job["id"]))
    public = BackgroundJobService.public_projection(result.job)
    if not result.created:
        return {"ok": True, "background": True, "existing": True, "job": public}
    return {"ok": True, "background": True, "job": public}
