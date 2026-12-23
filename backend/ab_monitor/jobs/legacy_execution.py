"""Execute subscription/upload capabilities under modern job ownership."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..capabilities.external import external_execution
from .execution import ExecutionCanceled, ExecutionLost
from .service import BackgroundJobService


class LegacyExecutionCapabilities(Protocol):
    @property
    def background_jobs(self) -> BackgroundJobService: ...

    def subscribe_mikan_payload(self, payload: dict[str, Any], *, execution_check: Callable[[], None], begin_commit: Callable[[], None]) -> dict[str, Any]: ...
    def finalize_uploaded_qb_media(self, torrent_hashes: list[str], *, save_path: str, reannounce: bool, execution_check: Callable[[], None],
                                  expected_tasks: dict[str, Any] | None = None) -> list[str]: ...
    def start_background_refresh(self, *, force_refresh: bool) -> Any: ...
    def record_user_mikan_follow(self, user: str, mikan_id: Any, title: str, *, overwrite: bool) -> Any: ...
    def summarize_background_job_error(self, job: dict[str, Any], payload: dict[str, Any], error: str) -> dict[str, Any]: ...
    def remove_user_mikan_follow_if_job(self, user: str, mikan_id: Any, job_id: str) -> Any: ...


@dataclass(frozen=True)
class LegacyExecutionCallbacks:
    """Fixed callbacks assembled from independent owners, no Monitor bundle."""
    background_jobs: BackgroundJobService
    subscribe_mikan_payload: Callable[..., dict[str, Any]]
    finalize_uploaded_qb_media: Callable[..., list[str]]
    start_background_refresh: Callable[..., Any]
    record_user_mikan_follow: Callable[..., Any]
    summarize_background_job_error: Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any]]
    remove_user_mikan_follow_if_job: Callable[[str, Any, str], Any]


LOG = logging.getLogger("ab_monitor.legacy_execution")


class LegacyJobExecutionAdapter:
    def __init__(self, capabilities: LegacyExecutionCapabilities) -> None:
        self._engine = capabilities.background_jobs
        self._subscribe = capabilities.subscribe_mikan_payload
        self._finalize = capabilities.finalize_uploaded_qb_media
        self._refresh = capabilities.start_background_refresh
        self._record_follow = capabilities.record_user_mikan_follow
        self._explain = capabilities.summarize_background_job_error
        self._remove_follow = capabilities.remove_user_mikan_follow_if_job

    def run_subscribe_job(self, job_id: str) -> None:
        claim = self._engine.claim(job_id, "subscribe", initial={"percent": 12, "message": "正在整理番剧、字幕组和排除词参数...", "message_key": "jobs.subscribe.claim", "message_params": {}})
        if not claim.ok:
            return
        assert claim.job is not None
        job, token = claim.job, claim.token
        payload = dict(job.get("payload") or {})
        context = self._engine.execution_context(job_id, token)
        try:
            context.checkpoint()
            def begin_commit() -> None:
                phase = self._engine.enter_uncancelable_phase(
                    job_id, token=token, reason="正在保存订阅，请等待提交结果。"
                )
                if not phase.ok:
                    context.checkpoint()
                    raise ExecutionLost("订阅提交执行权已失效")
            with external_execution(context.checkpoint, context.commit):
                result = self._subscribe(payload, execution_check=context.checkpoint, begin_commit=begin_commit)
            context.checkpoint()
            if not payload.get("dry_run"):
                context.commit(lambda: self._record_follow(str(job.get("owner_id") or ""), payload.get("mikan_bangumi_id"), str(job.get("title") or payload.get("display_title") or ""), overwrite=True))
                context.checkpoint()
                self._refresh(force_refresh=False)
            context.checkpoint()
            message = str(result.get("message") or ("等待合格资源" if result.get("waiting") else "追番任务完成"))
            # 分段人话解释: 从响应既有信号派生(不改变 result 的既有键),
            # 前端任务卡展开「这条任务做了什么」。
            try:
                from ..subscriptions.service import explain_subscribe_steps

                steps = explain_subscribe_steps(result)
                if steps:
                    result = {**result, "steps": steps}
            except Exception:
                LOG.debug("subscribe steps derivation failed", exc_info=True)
            self._engine.complete(job_id, token=token, message=message, result=result)
        except ExecutionCanceled:
            self._engine.finish_canceled(job_id, token=token)
        except ExecutionLost:
            return
        except Exception as exc:
            try:
                context.checkpoint()
                error = f"{type(exc).__name__}: {exc}"
                with external_execution(context.checkpoint, context.commit):
                    explanation = self._explain(job, payload, error)
                context.checkpoint()
                if not payload.get("dry_run"):
                    context.commit(lambda: self._remove_follow(str(job.get("owner_id") or ""), payload.get("mikan_bangumi_id"), job_id))
                context.checkpoint()
                summary = str(explanation.get("summary") or error)
                self._engine.fail(job_id, token=token, error=error, message=f"追番提交失败：{summary}", message_key="jobs.subscribe.fail", message_params={"summary": summary}, ai_error_summary=summary, ai_error_used=bool(explanation.get("ai_used")), ai_error_failed=explanation.get("ai_error"))
            except ExecutionCanceled:
                self._engine.finish_canceled(job_id, token=token)
            except ExecutionLost:
                return

    def run_upload_finalize_job(self, job_id: str) -> None:
        claim = self._engine.claim(job_id, "upload_finalize", initial={"percent": 74, "message": "文件已安全落盘，qB 正在重新校验完整性..."})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        payload = dict(claim.job.get("payload") or {})
        context = self._engine.execution_context(job_id, token)
        try:
            context.checkpoint()
            if not self._engine.enter_uncancelable_phase(job_id, token=token, reason="文件已安全落盘，qB 校验阶段不可取消，以免任务停留在不一致状态").ok:
                context.checkpoint()
                return
            context.checkpoint()
            with external_execution(context.checkpoint, context.commit):
                expected = payload.get("expected_tasks")
                options = {"expected_tasks": expected if isinstance(expected, dict) else {}} if "expected_tasks" in payload else {}
                errors = self._finalize(
                    payload.get("torrent_hashes") or [], save_path=str(payload.get("save_path") or ""),
                    reannounce=bool(payload.get("reannounce")), execution_check=context.checkpoint, **options,
                )
            context.checkpoint()
            self._refresh(force_refresh=False)
            context.checkpoint()
            if errors:
                self._engine.fail(job_id, token=token, error="; ".join(errors), message="文件已安全落盘，但 qB 校验存在异常：" + "；".join(errors), extra={"result": {"message": "文件已保留，qB 任务保持安全状态。", "warnings": errors}})
            else:
                self._engine.complete(job_id, token=token, message="文件已落盘，qB 校验完成并恢复做种。", result={"message": "文件已落盘，qB 校验完成并恢复做种。"})
        except ExecutionCanceled:
            self._engine.finish_canceled(job_id, token=token)
        except ExecutionLost:
            return
        except Exception as exc:
            self._engine.fail(job_id, token=token, error=f"{type(exc).__name__}: {exc}", message=f"文件已安全落盘，但 qB 后台校验失败：{exc}")
