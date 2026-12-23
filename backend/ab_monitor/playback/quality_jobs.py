"""Persistent R-D job adapter; claims and public ownership stay in jobs/."""
from __future__ import annotations

import contextlib
import math
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.external import ContextExternalExecution, ExecutionControl, external_execution
from ..jobs import DedupePolicy, JobActor, JobSubmission, JobSubmitResult
from ..jobs.execution import ExecutionCanceled, ExecutionLost, StopSignal
from ..jobs.ports import DomainJobCapabilities
from ..media_storage import MediaStorageBusy, MediaStorageHang
from .quality_analysis import AnalysisRequest, QualityAnalysisDeferred, QualityAnalysisService
from .quality_process import QualityAnalysisBusy
from .quality_recipes import QualityRecipe
from .quality_slot import analysis_slot
from .quality_targets import QualityTarget as QualityTarget
from .quality_targets import scheduled_targets as scheduled_targets

_SCHEDULE_NAMESPACE = 'playback_measured_quality_schedule_v1'
_FAILURE_NAMESPACE = 'playback_measured_quality_failure_v1'


def safe_error_summary(error: BaseException) -> str:
    """失败摘要带进任务页: 类名 + 去路径、截断的消息。

    异常文本可能含媒体根绝对路径(服务器路径对普通用户私密), 统一剥除;
    只保留类名与首行摘要, 不引入堆栈。"""
    text = str(error).strip().splitlines()[0] if str(error).strip() else ''
    # Whitespace and non-ASCII names are legal path characters. Discard the
    # rest of this diagnostic instead of leaking a file name after a space.
    text = re.sub(r'(?:[A-Za-z]:[\\/]|[\\/]).*', '<路径>', text)
    text = text.replace('\x00', '')
    return f'{type(error).__name__}: {text}'[:160] if text else type(error).__name__
_FAILURE_COOLDOWN_SECONDS = 6 * 60 * 60
# Keep the explicit scheduler's historical upper bound. Periodic rotation
# follows the single device slot and does not pre-queue its successor.
_PENDING_JOB_LIMIT = 2
_ACTIVE = frozenset({"queued", "running", "canceling"})


class QualityAnalysisJobs:
    def __init__(self, *, jobs: DomainJobCapabilities, analyzer: QualityAnalysisService,
                 prepare: Callable[[QualityTarget, ExecutionControl], AnalysisRequest],
                 resolve: Callable[[QualityTarget], Path] | None = None,
                 schedule_source: Callable[[QualityTarget], tuple[QualityTarget, Path]] | None = None,
                 software_read_path: Callable[[Path], QualityRecipe | None] | None = None,
                 measurement_available: Callable[[], bool] | None = None) -> None:
        self.jobs, self.analyzer, self.prepare = jobs, analyzer, prepare
        self.resolve = resolve
        self.schedule_source = schedule_source
        self.software_read_path = software_read_path
        self.measurement_available = measurement_available
        self._closed = threading.Event()

    def read_recipe(self, target: QualityTarget) -> QualityRecipe | None:
        if self._closed.is_set() or self.resolve is None:
            return None
        # Same authorized media selection as preparation, but no FFprobe,
        # encoder prime or analysis enters the foreground read path.
        value = self.analyzer.read_path(self.resolve(target))
        return None if self._closed.is_set() else value

    def read_source_recipe(self, path: Path) -> QualityRecipe | None:
        return self._read_source_recipe(path, software=False)

    def read_software_source_recipe(self, path: Path) -> QualityRecipe | None:
        return self._read_source_recipe(path, software=True)

    def _read_source_recipe(self, path: Path, *, software: bool) -> QualityRecipe | None:
        """Internal port for an already authorized playback source, not an HTTP path API."""
        if self._closed.is_set():
            return None
        try:
            value = None if software else self.analyzer.read_path(path)
            if value is None and self.software_read_path is not None:
                value = self.software_read_path(path)
            elif software and self.software_read_path is None:
                candidate = self.analyzer.read_path(path)
                value = candidate if candidate is not None and candidate.settings.decode.backend == 'software' else None
        except InterruptedError:
            raise
        except (OSError, MediaStorageBusy, MediaStorageHang):
            # Recipe lookup is an optional optimization. A slow/stat-failing
            # store must fall back to the supported unmeasured playback path
            # instead of breaking a first frame that already resolved media.
            return None
        return None if self._closed.is_set() else value

    @staticmethod
    def _failure_key(target: QualityTarget) -> str:
        return target.key()

    def _pending_jobs(self) -> int | None:
        try:
            return len(self.jobs.queries.find(lambda _job: True, statuses=_ACTIVE))
        except Exception:
            # 存储故障时积压未知: 返回 None 让本轮直接跳过调度, 而不是把 0
            # 当空闲灌入任务(否则恰好重建该上限要防的积压, 2026-11-30 审查 C-1)。
            return None

    def periodic_ready(self) -> bool:
        """Do not even read the catalog while playback or a previous rotation owns the slot."""
        return (not self._closed.is_set() and self._pending_jobs() == 0
                and not self.analyzer.playback_active())

    def _failure_cooling(self, target: QualityTarget, now: float) -> bool:
        value = self.analyzer.cache.get_any(_FAILURE_NAMESPACE, self._failure_key(target))
        if not isinstance(value, dict):
            return False
        failed_at = value.get('failed_at')
        return (isinstance(failed_at, (int, float)) and not isinstance(failed_at, bool)
                and math.isfinite(failed_at) and 0 <= now - failed_at < _FAILURE_COOLDOWN_SECONDS)

    def _record_failure(self, target: QualityTarget) -> None:
        with contextlib.suppress(Exception):
            self.analyzer.cache.set(_FAILURE_NAMESPACE, self._failure_key(target), {'failed_at': time.time()})

    def _clear_failure(self, target: QualityTarget) -> None:
        with contextlib.suppress(Exception):
            self.analyzer.cache.set(_FAILURE_NAMESPACE, self._failure_key(target), {'failed_at': 0})

    def schedule(self, snapshot: dict[str, Any] | None, *, check_limit: int = 12,
                 enqueue_limit: int = 2, idle_only: bool = False) -> dict[str, int | str]:
        """Enqueue a bounded rotation of unmeasured catalogue videos.

        This runs in the Worker control loop, never on a click/first-frame
        path. At most ``enqueue_limit`` persistent jobs are created per call;
        the persisted cursor guarantees later titles are eventually reached.
        """
        if (type(check_limit) is not int or not 1 <= check_limit <= 256
                or type(enqueue_limit) is not int or not 0 <= enqueue_limit <= 16):
            raise ValueError('invalid quality schedule bound')
        result: dict[str, int | str] = {'checked': 0, 'measured': 0, 'cooling': 0, 'enqueued': 0}
        if self._closed.is_set() or self.resolve is None:
            return result
        settings = self.analyzer.settings()
        if self.analyzer.require_verified_runtime and (
                settings.runtime_build == 'unverified'
                or (self.measurement_available is not None and not self.measurement_available())):
            result['status'] = 'encoder-unverified'
            return result
        targets = scheduled_targets(snapshot)
        if not targets:
            result['status'] = 'empty'
            return result
        pending = self._pending_jobs()
        limit = 1 if idle_only else _PENDING_JOB_LIMIT
        if pending is None or pending >= limit:
            result['status'] = 'backlog'
            return result
        enqueue_limit = min(enqueue_limit, limit - pending)
        state = self.analyzer.cache.get_any(_SCHEDULE_NAMESPACE, 'cursor')
        cursor = 0
        if isinstance(state, dict) and type(state.get('cursor')) is int and state['cursor'] >= 0:
            cursor = state['cursor'] % len(targets)
        now = time.time()
        # A hanging media root must not turn one control-loop tick into an
        # unbounded scan; the persisted cursor resumes the rotation next time.
        budget_deadline = time.monotonic() + 5.0
        offset = 0
        while (offset < min(check_limit, len(targets)) and int(result['enqueued']) < enqueue_limit
               and time.monotonic() < budget_deadline):
            target = targets[(cursor + offset) % len(targets)]
            offset += 1
            result['checked'] = int(result['checked']) + 1
            try:
                # Pin the authorized source before looking up its failure state.
                # The scheduler never probes the media or signals playback.
                resolved = None
                if self.schedule_source is not None:
                    target, resolved = self.schedule_source(target)
                if self._failure_cooling(target, now):
                    result['cooling'] = int(result['cooling']) + 1
                    continue
                known = self.read_recipe(target) if resolved is None else self.analyzer.read_path(resolved)
                if known is not None:
                    result['measured'] = int(result['measured']) + 1
                    continue
            except InterruptedError:
                raise
            except (OSError, MediaStorageBusy, MediaStorageHang, ValueError):
                # Unplayable or temporarily unreadable right now; another
                # rotation will retry after the source settles.
                continue
            try:
                if idle_only and self.analyzer.playback_active():
                    result["status"] = "playback"
                    offset -= 1
                    break
                submission = self._submit(target, idle_only=idle_only)
            except InterruptedError:
                raise
            except ValueError:
                continue
            if not submission.created:
                if idle_only:
                    result["status"] = "backlog"
                    offset -= 1
                    break
                continue
            result['enqueued'] = int(result['enqueued']) + 1
        self.analyzer.cache.set(_SCHEDULE_NAMESPACE, 'cursor',
                                {'cursor': (cursor + offset) % len(targets), 'total': len(targets)})
        return result

    def enqueue(self, target: QualityTarget) -> dict[str, Any]:
        return self._submit(target, idle_only=False).job

    def _submit(self, target: QualityTarget, *, idle_only: bool) -> JobSubmitResult:
        # Dedupe applies under the job store lock and is scoped to the job
        # type. A second scheduler cannot race the earlier idle check.
        if self._closed.is_set():
            raise InterruptedError('quality analysis is stopping')
        payload = target.payload()
        return self.jobs.submission.submit(JobSubmission(
            'quality_analysis', '后台优化播放画质', JobActor.system(), payload=payload,
            message='已加入后台分析队列，播放期间自动让出资源。',
            extra={'system_task': True}),
            dedupe=DedupePolicy(match=lambda row: idle_only or target.matches(row.get("payload")),
                                active_statuses=_ACTIVE))

    def admissible(self, job: dict[str, Any]) -> bool:
        # Worker control-loop check is memory/clock only. Source resolution,
        # status scans and probes belong to the admitted background handler.
        retry = job.get('retry_not_before', 0)
        return (not self._closed.is_set() and isinstance(retry, (int, float))
                and not isinstance(retry, bool) and math.isfinite(retry) and retry <= time.time())

    def run_job(self, job_id: str, stop: StopSignal | None = None) -> None:
        if self._closed.is_set():
            return
        claim = self.jobs.execution.claim(job_id, 'quality_analysis', initial={'message': '正在分析合适的播放档位。'})
        if not claim.ok or claim.job is None:
            return
        context = self.jobs.execution.execution_context(job_id, claim.token, stop)
        def checkpoint() -> None:
            context.checkpoint()
            self.analyzer.checkpoint()
        target: QualityTarget | None = None
        try:
            with external_execution(checkpoint, context.commit):
                control = ContextExternalExecution()
                context.checkpoint()
                if self.analyzer.playback_active():
                    raise QualityAnalysisDeferred('foreground playback owns resources')
                target = QualityTarget.from_payload(claim.job.get('payload'))
                self.analyzer.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                # The same retained slot covers metadata probing and encodes.
                with analysis_slot(self.analyzer.directory / 'analysis.lock'):
                    request = self.prepare(target, control)
                    context.checkpoint()
                    result = self.analyzer.run_one(request, control)
                    context.checkpoint()
                    self.jobs.execution.complete(job_id, token=claim.token, message='播放档位分析完成。',
                                                 result={'candidates': len(result.frontier)})
                    self._clear_failure(target)
        except ExecutionCanceled:
            self.jobs.execution.finish_canceled(job_id, token=claim.token)
        except ExecutionLost:
            return
        except (QualityAnalysisDeferred, QualityAnalysisBusy, BlockingIOError):
            self.jobs.execution.defer(job_id, token=claim.token, delay_seconds=30,
                                      message='已让出播放资源，空闲后继续分析。')
        except InterruptedError:
            # Recheck cancellation/stop before writing an ordinary source error.
            try:
                context.checkpoint()
            except ExecutionCanceled:
                self.jobs.execution.finish_canceled(job_id, token=claim.token)
                return
            except ExecutionLost:
                return
            self.jobs.execution.fail(job_id, token=claim.token, error='媒体或运行状态已变化，分析未完成。')
        except Exception as error:
            if target is not None:
                self._record_failure(target)
            self.jobs.execution.fail(job_id, token=claim.token,
                                      error=f'画质分析未完成（{safe_error_summary(error)}）。')

    def close(self, deadline: float | None = None) -> None:
        self._closed.set()
        if not self.analyzer.close(time.monotonic() + 2 if deadline is None else deadline):
            raise RuntimeError('quality analysis native cleanup is still active')
