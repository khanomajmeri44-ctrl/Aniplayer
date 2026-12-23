from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .capabilities.external import external_execution
from .config import AppConfig
from .jobs import TERMINAL_STATUSES, JobExecutionRegistry, default_execution_specs
from .jobs.execution import ExecutionScope, dispatch_scope
from .jobs.ports import WorkerJobMaintenance
from .migrate import migrate
from .persistence.execution import check_background_write
from .proxy_core.manager import ProxyCoreManager
from .runtime.factory import build_runtime
from .services.agent import AgentService
from .services.credits import BangumiCreditsService
from .services.danmaku import SOFT_TTL_SECONDS as DANMAKU_REFRESH_INTERVAL
from .services.duplicate_episodes import DuplicateEpisodeCleaner
from .services.episode_queue import EpisodeQueuePrioritizer
from .services.fetch_scan_recovery import fetch_scan_root_ids, retry_fetch_scans, run_fetch_for_scan, scan_pending
from .services.job_dispatch import ThreadedJobDispatcher, claim_dispatch_lease
from .services.media_scan_recovery import (
    QB_COMPLETION_INTENT,
    SCAN_INTENTS,
    WATCHER_SCAN_INTENT,
    enqueue_scan_request,
    stored_watch_observations,
)
from .services.media_watch import MediaChangeWatcher, WatchObservation
from .services.pikpak import PikPakService
from .services.pikpak_retry import retry_requested_since
from .services.qb_scan_bridge import CompletionScanTracker, active_writer_roots
from .services.quark import QuarkCliService
from .services.seeded_media import SeededMediaOptimizer
from .worker_scheduling import MaintenanceLane, PeriodicSpec, RefreshController


def _timestamp_sort_key(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OSError):
        return 0.0


LOG = logging.getLogger("ab_monitor.worker")


def _job_age_seconds(job: dict[str, Any], now: float) -> float:
    """Age of a queued job; timestamps may be epoch floats or ISO strings.

    无法解析时间戳的任务返回 -1: 宁可保守保留, 也不误清未知状态。
    """
    raw = str(job.get("queued_at") or job.get("created_at") or "")
    created: float
    try:
        created = float(raw)
    except (TypeError, ValueError):
        try:
            created = datetime.fromisoformat(raw).timestamp()
        except (TypeError, ValueError):
            return -1.0
    return now - created if created > 0 else -1.0


class Worker:
    CREDITS_IDLE_COOLDOWN_SECONDS = 15 * 60
    # 交互式 agent 对话不能排在成小时的批量任务后面等并发窗口: 用户盯着
    # 「正在检索与核验」转圈时, 队头的老任务(过期下载确认、历史扫描)会
    # 长期占满 worker_concurrency 个派发槽(2026-09-29 生产实政: agent 对话
    # 排队 528s, 实际执行只要 42s)。交互类型插队, 其余保持 FIFO。
    # 派发策略(交互插队/异步名单)一律从执行注册表派生, 见 _build_execution_registry;
    # 不再在类属性维护第二份名单(曾导致 quark_netdisk_fetch 漏进异步名单)。
    # 从未被执行(也非 in-flight)的排队任务超过该时长按过期失败处理, 防止
    # 僵尸任务永久占队; 只标记状态, 不触碰任何下载/媒体数据。
    QUEUED_ZOMBIE_SECONDS = 2 * 60 * 60
    # 刷新总时限: build 的并发聚合只有逐请求超时, 没有整轮截止——外部站点
    # 卡住时 worker 循环被无限期挂起, 心跳过期(/health/ready 判死)且队列
    # 全停(事故记录 2026-09-26)。超时后弃权: 保留陈旧快照照常服务, 遗留
    # 线程凭逐请求超时自然结束, 期间不启动新一轮。
    REFRESH_DEADLINE_SECONDS = 180
    QB_COMPLETION_POLL_SECONDS = 15.0
    MEDIA_SCAN_KEEPALIVE_SECONDS = 30
    # 心跳由独立线程按节拍写; 仅当调度循环"当前阶段"推进正常时才写——
    # 某阶段超过 PHASE_STUCK_SECONDS 无进展则停写(心跳过期=调度器真卡死),
    # 阶段名与停滞时长进 worker_state, 与"刷新是否成功"分开暴露。
    HEARTBEAT_INTERVAL_SECONDS = 5
    PHASE_STUCK_SECONDS = 300
    # 积压警告节流(类属性兜底: 部分测试直接构造 Worker 不走 __init__)。
    last_queue_backlog_log = 0.0
    SLOW_PHASE_LOG_SECONDS = 5.0
    QUEUE_WAIT_LOG_SECONDS = 60.0
    # Handlers that can legitimately run for minutes-to-hours (LLM steps,
    # net-disk retrieval) must never execute on the worker loop thread: a
    # blocked loop stops the worker_heartbeat, which /health/ready treats as
    # a dead worker, and freezes every other job and queue scheduler. This
    # policy now lives in jobs/registry.py (threaded/self_threaded).

    def __init__(self, config: AppConfig):
        self.config = config
        self.runtime = build_runtime(config, compatibility=False, recover_jobs=True)
        self.owner = f"{socket.gethostname()}:{os.getpid()}"
        self.stop_event = threading.Event()
        self.last_refresh = 0.0
        self.last_prefetch = 0.0
        self.last_cache_cleanup = 0.0
        self.last_upload_cleanup = 0.0
        self._next_upload_recovery = 0.0
        self._upload_recovery_cursor = ""
        from .services.uploads import ResumableUploadService

        self.upload_cleanup_service = ResumableUploadService(
            self.runtime.repository, self.config.upload_dir
        )
        self.last_seeded_media_scan = 0.0
        self.last_acoustic_scan = 0.0
        self.last_credits_prefetch = 0.0
        self.credits_idle_until = 0.0
        self.last_media_cover_prefetch = 0.0
        self._media_cover_cursor = 0
        self.last_media_schedule = 0.0
        self.last_fetch_scan_retry = -60.0
        self.last_quality_schedule = 0.0
        self.next_quality_slot_check = 0.0
        self.last_agent_follow_schedule = 0.0
        self.last_agent_followup_retry = 0.0
        self.last_scrape_review_dispatch = 0.0
        self.last_queue_backlog_log = 0.0
        self.last_pikpak_offload = 0.0
        self.last_backfill_schedule = 0.0
        self.last_subscription_engine_schedule = 0.0
        self.last_episode_queue_priority = 0.0
        self.seeded_media_thread: threading.Thread | None = None
        self.acoustic_scan_thread: threading.Thread | None = None
        self.media_scan_thread: threading.Thread | None = None
        self.credits = BangumiCreditsService(self.runtime)
        self.agent = AgentService(self.runtime)
        self.quark = QuarkCliService(self.runtime)
        self.pikpak = PikPakService(self.runtime)
        from .services.episode_backfill import EpisodeBackfillScheduler

        self.backfill = EpisodeBackfillScheduler(
            self.runtime,
            enqueue_agent=lambda owner, query, **kwargs: self.agent.enqueue(owner, query, **kwargs),
        )
        self.episode_queue = EpisodeQueuePrioritizer(self.runtime)
        self.duplicate_episodes = DuplicateEpisodeCleaner(self.runtime)
        self.legacy_execution = self.runtime.job_execution
        self.proxy_core = ProxyCoreManager(self.runtime, config)
        self.execution_specs = self._build_execution_registry()
        self.job_handlers = self.execution_specs.handler_registry()
        self.job_dispatcher = ThreadedJobDispatcher(self.runtime.repository, self.owner, worker_stop=self.stop_event)
        self._refresh_thread: threading.Thread | None = None
        self._refresh_started_at = 0.0
        self._phase_name = "startup"
        self._phase_started_at = time.time()
        self.last_queue_stats: dict[str, Any] = {}
        self.heartbeat_thread: threading.Thread | None = None
        self.qb_completion_thread: threading.Thread | None = None
        self.refresh_controller = RefreshController(
            self.runtime.maintenance.refresh, self.runtime.repository, self.stop_event,
            deadline_seconds=self.REFRESH_DEADLINE_SECONDS,
        )
        self.maintenance_lane = MaintenanceLane(
            self.runtime.repository, self.owner, self.stop_event, self._build_periodic_specs(),
        )
        # 文件变化自动增量扫描(auto_scan_on_change, 默认开): 独立守护线程,
        # 入队复用 enqueue_scan 的按根去重与扫描自身的指纹跳过。
        # active_writers=qB 下载侧任务仍在写的根: 监听器静默且不前移基线,
        # 否则补集潮的「写入/停顿」交替会每几分钟触发一次半成品扫描。
        self.qb_completion_scans = CompletionScanTracker(
            self._qb_torrents,
            self._watchable_roots,
            self._enqueue_qb_completion_scan,
            enqueue_scoped=self._enqueue_qb_completion_scan,
            min_interval_seconds=15.0,
            list_files=self.runtime.duplicate_episodes.qb.torrent_files,
        )
        self.media_watcher = MediaChangeWatcher(
            self._media_watcher_roots,
            self._enqueue_watcher_scan,
            active_writers=self._qb_active_writer_roots,
            indexed=lambda root_id, inventory: self.runtime.media_library.repository.matches_inventory(root_id, inventory)
            if self.runtime.media_library is not None else False,
            mounts=self.runtime.media_library.scan_mounts if self.runtime.media_library is not None else None,
        )

    def _qb_torrents(self) -> list[dict[str, Any]]:
        return list(self.episode_queue.capabilities.qb.torrents())

    def _qb_active_writer_roots(self) -> set[int]:
        try:
            return active_writer_roots(self._qb_torrents(), self._watchable_roots())
        except Exception:
            # 探针失败按「无写入者」处理: 保持监听器原有触发行为(fail-open)。
            LOG.exception("media watcher failed to measure qB writer roots")
            return set()

    def _watchable_roots(self) -> list[dict[str, Any]]:
        library = self.runtime.media_library
        if library is None:
            return []
        return library.repository.list_roots(enabled_only=True)

    def _media_watcher_roots(self) -> list[dict[str, Any]]:
        library = self.runtime.media_library
        if library is None:
            return []
        roots = library.repository.list_roots(enabled_only=True, include_scan_baseline=True)
        entry = self.runtime.repository.get_cache_entry(SCAN_INTENTS, WATCHER_SCAN_INTENT)
        observations = stored_watch_observations(entry["value"] if entry else None)
        return [root | {"watch_observation": observations.get(str(root["id"]))} for root in roots]

    def _enqueue_qb_completion_scan(self, root_ids: list[int], work_dirs: dict[str, list[str]] | None = None) -> None:
        library = self.runtime.media_library
        if library is None:
            return
        if self.stop_event.is_set():
            raise InterruptedError("worker stopped before qB completion scan")
        repository = getattr(self.runtime, "repository", None)
        if repository is not None:
            enqueue_scan_request(repository, library, root_ids, QB_COMPLETION_INTENT, work_dirs=work_dirs)
        else:
            # 轻量运行时(部分测试替身)没有独立仓储: 直接走媒体库入队。
            library.enqueue_scan(root_ids, full=False, owner=None, system_task=True, queue_after_active=True)

    def _enqueue_watcher_scan(self, root_ids: list[int], observation: WatchObservation | None = None) -> None:
        library = self.runtime.media_library
        if library is None:
            return
        if self.stop_event.is_set():
            raise InterruptedError("worker stopped before media change scan")
        repository = getattr(self.runtime, "repository", None)
        if repository is not None:
            enqueue_scan_request(repository, library, root_ids, WATCHER_SCAN_INTENT, observation=observation)
        else:
            library.enqueue_scan(root_ids, full=False, owner=None, system_task=True, queue_after_active=True)

    def _run_qb_completion_scans(self) -> None:
        while not self.stop_event.is_set():
            self.schedule_qb_completion_scans()
            self.stop_event.wait(self.QB_COMPLETION_POLL_SECONDS)

    def _start_media_watchers(self) -> None:
        self.media_watcher.start()
        self.qb_completion_thread = threading.Thread(
            target=self._run_qb_completion_scans, name="qb-completion-scan", daemon=True,
        )
        self.qb_completion_thread.start()

    def stop(self, *_args: object) -> None:
        self.stop_event.set()

    def _build_execution_registry(self) -> JobExecutionRegistry:
        handlers: dict[str, Any] = {
            "subscribe": self._handle_subscribe_job,
            "upload_finalize": self._handle_upload_finalize_job,
            "agent_search": self._handle_agent_search_job,
            "agent_download": self._handle_agent_download_job,
            "quark_fetch": self._handle_quark_fetch_job,
            "quark_netdisk_fetch": self._handle_quark_netdisk_fetch_job,
            "pikpak_retrieve": self._handle_pikpak_retrieve_job,
            "pikpak_cleanup": self._handle_pikpak_cleanup_job,
            "media_scan": self._handle_media_scan_job,
            "acoustic_scan": self._handle_acoustic_scan_job,
            "series_review": self._handle_series_review_job,
            "ai_subtitle": self._handle_ai_subtitle_job,
            "ai_subtitle_batch": self._handle_ai_subtitle_batch_job,
            "hardsub": self._handle_hardsub_job,
        }

        def available(job_type: str) -> bool:
            if job_type in {"media_scan", "series_review"}:
                return self.runtime.media_library is not None
            if job_type == "acoustic_scan":
                return getattr(self.runtime, "acoustic", None) is not None
            if job_type == "ai_subtitle":
                return getattr(self.runtime, "ai_subtitles", None) is not None
            if job_type == "ai_subtitle_batch":
                return getattr(self.runtime, "ai_subtitles", None) is not None
            if job_type == "hardsub":
                return getattr(self.runtime, "hardsub", None) is not None
            return True

        registry = JobExecutionRegistry()
        quality = self.runtime.quality_jobs
        for spec in default_execution_specs(handlers, available=available,
                quality_handler=self._handle_quality_job if quality is not None else None,
                quality_admission=quality.admissible if quality is not None else None):
            registry.register(spec)
        return registry

    def _handle_quality_job(self, job_id: str, _job: dict[str, Any]) -> None:
        if self.runtime.quality_jobs is not None:
            self.runtime.quality_jobs.run_job(job_id, self.stop_event)

    def _handle_subscribe_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.legacy_execution.run_subscribe_job(job_id)

    def _handle_upload_finalize_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.legacy_execution.run_upload_finalize_job(job_id)

    def _handle_media_scan_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.start_media_scan(job_id)

    def _handle_acoustic_scan_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.start_acoustic_scan(job_id)

    def _handle_series_review_job(self, job_id: str, _job: dict[str, Any]) -> None:
        if self.runtime.media_library is not None:
            self.runtime.media_library.run_series_review_job(job_id)

    def _handle_ai_subtitle_job(self, job_id: str, _job: dict[str, Any]) -> None:
        if self.runtime.ai_subtitles is not None:
            self.runtime.ai_subtitles.run_job(job_id)
            self._enqueue_agent_subtitle_followup(job_id, _job)

    def _handle_ai_subtitle_batch_job(self, job_id: str, _job: dict[str, Any]) -> None:
        if self.runtime.ai_subtitles is not None:
            self.runtime.ai_subtitles.run_batch_job(job_id)
            self._enqueue_agent_subtitle_followup(job_id, _job)

    def _handle_hardsub_job(self, job_id: str, _job: dict[str, Any]) -> None:
        if self.runtime.hardsub is not None:
            self.runtime.hardsub.run_job(job_id)

    def _handle_agent_search_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.agent.run_job(job_id)

    def _handle_agent_download_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.agent.run_action_job(job_id)

    def _handle_quark_fetch_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self._run_fetch_for_scan(job_id, self.quark.run_fetch_job)

    def _handle_quark_netdisk_fetch_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self._run_fetch_for_scan(job_id, self.quark.run_netdisk_fetch_job)
        self._enqueue_agent_fetch_followup(job_id, _job)

    def _handle_pikpak_cleanup_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self.pikpak.run_cleanup_job(job_id)

    def _handle_pikpak_retrieve_job(self, job_id: str, _job: dict[str, Any]) -> None:
        self._run_fetch_for_scan(job_id, self.pikpak.run_retrieve_job)

    def _run_fetch_for_scan(self, job_id: str, run: Callable[[str], None]) -> None:
        library = self.runtime.media_library
        if library is None:
            run(job_id)
            return
        run_fetch_for_scan(self.runtime.repository, job_id, run, self.jobs.get, library)

    def retry_media_fetch_scans(self) -> None:
        """Settle persisted media scans queued by downloads or the directory watcher."""
        now = time.monotonic()
        library = self.runtime.media_library
        if library is None or now - self.last_fetch_scan_retry < 60:
            return
        self.last_fetch_scan_retry = now
        retry_fetch_scans(self.runtime.repository, self.jobs.get, library)

    def _enqueue_agent_fetch_followup(self, job_id: str, job: dict[str, Any] | None, *, attempt: int = 0) -> bool:
        """Enqueue a new verification turn and report whether a job was created.

        The agent run that submitted the fetch normally ends with 'task started'.
        This callback posts a verification turn back into the same conversation
        so the model checks landed files, scan/scrape state and playability
        instead of the user having to ask again.
        """
        try:
            raw_row = self.quark.jobs.queries.get(job_id) or job
            row: dict[str, Any] = raw_row if isinstance(raw_row, dict) else {}
            if str(row.get("status") or "") != "succeeded":
                return False
            raw_payload = row.get("payload")
            payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
            raw_followup = payload.get("agent_followup")
            followup: dict[str, Any] = raw_followup if isinstance(raw_followup, dict) else {}
            if not followup:
                return False
            owner_id = str(followup.get("owner_id") or "")
            thread_id = str(followup.get("thread_id") or "")
            if not owner_id or not thread_id:
                return False
            runtime = getattr(self, "runtime", None)
            library = getattr(runtime, "media_library", None)
            if runtime is not None and library is not None:
                if scan_pending(runtime.repository, job_id):
                    return False
                roots = library.repository.list_roots(enabled_only=True)
                scope = fetch_scan_root_ids(roots, row)
                if any(
                    str(row.get("status") or row.get("scan_status") or "") == "scanning"
                    for row in roots
                    if int(row["id"]) in scope
                ):
                    # 扫描未完成时先不核对: 周期重试会在扫描结束后再入队,
                    # 避免模型把「文件已落盘但尚未入库」误报成失败。
                    LOG.info("agent followup deferred until media scan completes")
                    return False
                if scope and library.jobs.queries.find(
                    lambda task: task.get("type") == "media_scan" and not task.get("rescrape_only")
                    and (not task.get("root_ids") or not scope.isdisjoint(task["root_ids"])),
                    statuses=frozenset({"queued", "running", "canceling"}),
                ):
                    return False
            title = str(payload.get("title") or "")
            folder = str(payload.get("folder") or "")
            from .agents.import_report import indexed_tracks
            raw_selected = payload.get("files")
            selected: list[Any] = raw_selected if isinstance(raw_selected, list) else []
            raw_result = row.get("result")
            result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
            context = {
                "job_id": job_id,
                "title": title,
                "folder": folder,
                "selected_files": [str(item) for item in selected][:100],
                "track_report": indexed_tracks(library, result),
                "files_downloaded": result.get("files_downloaded"),
                "total_videos": result.get("total_videos"),
            }
            prompt = (
                "（系统回调）后台夸克网盘取回任务已完成。"
                f"作品：{title or '未知'}；目录：{folder or '未知'}；"
                f"计划自选 {len(selected)} 个文件，实际完成 "
                f"{result.get('files_downloaded')}/{result.get('total_videos')}。"
                "请立即核对：可用 browse_media_files 按作品名查看实际文件，用 search_local_library/"
                "system_overview 查看片库扫描与可播放状态，然后直接向用户确认结果。"
                "如果仍在扫描或仍需刮削，如实说明现状和下一步。"
                "字幕只依据 track_report；禁止从文件名、发布组或之前的对话推断简中、内封或可播。不要重新推荐作品，不要重复提交下载。"
            )
            enqueued = self.agent.enqueue_followup(
                owner_id,
                thread_id,
                prompt,
                context,
                job_title=f"后台取回完成核对：{title[:60]}",
                attempt=attempt,
            )
            if not (enqueued.get("ok") and enqueued.get("job") and not enqueued.get("existing")):
                return False
            LOG.info("agent followup enqueued netdisk_job=%s thread=%s", job_id, thread_id)
            return True
        except Exception:
            LOG.info("agent followup enqueue skipped netdisk_job=%s", job_id, exc_info=True)
            return False

    def _enqueue_agent_subtitle_followup(self, job_id: str, job: dict[str, Any] | None = None, *, attempt: int = 0) -> bool:
        """Notify the same conversation after any terminal AI-subtitle job state."""
        try:
            from .jobs.presentation import public_text

            subtitles = getattr(self.runtime, "ai_subtitles", None)
            if subtitles is None:
                return False
            row = subtitles._jobs().queries.get(job_id) or job or {}
            if not isinstance(row, dict):
                return False
            if str(row.get("status") or "") not in TERMINAL_STATUSES:
                return False
            payload = row.get("payload")
            followup = payload.get("agent_followup") if isinstance(payload, dict) else None
            if not isinstance(followup, dict):
                return False
            owner_id = str(followup.get("owner_id") or "")
            thread_id = str(followup.get("thread_id") or "")
            if not owner_id or not thread_id:
                return False
            status = str(row.get("status") or "")
            title = public_text(str(row.get("title") or "AI 字幕任务"), diagnostic=False)
            message = public_text(str(row.get("message") or ""), diagnostic=False)
            error = public_text(str(row.get("error") or ""), diagnostic=False)
            raw_batch = row.get("aisubs_batch")
            batch: dict[str, Any] = raw_batch if isinstance(raw_batch, dict) else {}
            context = {
                "job_id": job_id,
                "job_type": str(row.get("type") or ""),
                "title": title[:160],
                "status": status,
                "message": message[:300],
                "error": error[:300],
                "total_episodes": batch.get("total_episodes"),
                "succeeded_episodes": batch.get("succeeded_episodes"),
                "failed_episodes": batch.get("failed_episodes"),
            }
            outcome = {"succeeded": "已成功完成", "failed": "执行失败", "canceled": "已取消"}.get(status, "已结束")
            prompt = (
                "（系统回调）AI 字幕任务已结束。"
                f"作品：{title}；结果：{outcome}。"
                f"任务说明：{message or '无'}"
                + (f"；失败原因：{error}" if error else "")
                + "。请用简短中文向用户说明结果；若为批量任务，说明成功/失败集数。"
                "不要重新提交翻译，不要调用任何写操作工具。"
            )
            enqueued = self.agent.enqueue_followup(
                owner_id,
                thread_id,
                prompt,
                context,
                job_title=f"字幕生成完成核对：{title[:60]}",
                attempt=attempt,
            )
            return bool(enqueued.get("ok") and enqueued.get("job") and not enqueued.get("existing"))
        except Exception:
            LOG.info("agent subtitle followup enqueue skipped job=%s", job_id, exc_info=True)
            return False

    def retry_agent_fetch_followups(self) -> None:
        """Retry verification callbacks that could not enqueue while the chat was busy."""
        now = time.time()
        if now - self.last_agent_followup_retry < 120:
            return
        self.last_agent_followup_retry = now
        rows: list[dict[str, Any]] = []
        try:
            rows.extend(self.quark.jobs.queries.find(
                lambda row: isinstance((row.get("payload") or {}).get("agent_followup"), dict),
                statuses=frozenset({"succeeded"}),
            ))
        except Exception:
            LOG.info("agent fetch followup retry scan failed", exc_info=True)
        try:
            subtitles = getattr(self.runtime, "ai_subtitles", None)
            if subtitles is not None:
                rows.extend(subtitles._jobs().queries.find(
                    lambda row: isinstance((row.get("payload") or {}).get("agent_followup"), dict),
                    statuses=TERMINAL_STATUSES,
                ))
        except Exception:
            LOG.info("agent subtitle followup retry scan failed", exc_info=True)
        unique: dict[str, dict[str, Any]] = {}
        for row in rows:
            if isinstance(row, dict) and row.get("id"):
                unique[str(row["id"])] = row
        recent = sorted(
            unique.values(),
            key=lambda row: _timestamp_sort_key(row.get("completed_at") or row.get("updated_at")),
            reverse=True,
        )
        # 忙碌/扫描中的会话本轮没有入队, 不占其他会话的补发配额。
        enqueued = 0
        for row in recent:
            payload = row.get("payload")
            followup = payload.get("agent_followup") if isinstance(payload, dict) else None
            if not isinstance(followup, dict):
                continue
            job_id = str(row.get("id") or "")
            owner_id = str(followup.get("owner_id") or "")
            if not job_id or not owner_id:
                continue
            base_key = f"agent-followup:{job_id}"
            attempt = 0
            try:
                existing = self.agent.repository.get_agent_run_by_action(owner_id, base_key)
                while (
                    existing
                    and str(existing.get("status") or "") == "failed"
                    and attempt < 2
                ):
                    attempt += 1
                    existing = self.agent.repository.get_agent_run_by_action(
                        owner_id, f"{base_key}:r{attempt}"
                    )
            except Exception:
                LOG.info("agent followup dedupe check failed job=%s", job_id, exc_info=True)
                continue
            if existing:
                # queued/running/completed/canceled 都视为已有结论或用户已停止;
                # 只有 failed 会自动补一次 (最多 2 次补偿)。
                continue
            if str(row.get("type") or "") in {"ai_subtitle", "ai_subtitle_batch"}:
                enqueued_ok = self._enqueue_agent_subtitle_followup(job_id, row, attempt=attempt)
            else:
                enqueued_ok = self._enqueue_agent_fetch_followup(job_id, row, attempt=attempt)
            if enqueued_ok:
                enqueued += 1
                if enqueued >= 50:
                    break

    @property
    def jobs(self) -> WorkerJobMaintenance:
        from .jobs import resolve_job_capabilities

        return resolve_job_capabilities(self.runtime).maintenance

    def process_jobs(self) -> None:
        if self.stop_event.is_set():
            return
        recovery = self.jobs.recover_stale()
        if any(recovery.values()):
            LOG.warning("reconciled stale background jobs: %s", recovery)
        if not claim_dispatch_lease(self.runtime.repository, "jobs", self.owner, 15):
            return
        queued = self.jobs.queued_jobs()
        now = time.time()
        # 队列等待暴露: 最老排队任务等待秒数与积压数, 随心跳写 worker_state。
        queued_ages = [age for age in (_job_age_seconds(job, now) for job in queued) if age >= 0]
        self.last_queue_stats = {
            "queued": len(queued),
            "oldest_wait_seconds": round(max(queued_ages), 1) if queued_ages else 0,
        }
        oldest_wait = self.last_queue_stats.get("oldest_wait_seconds") or 0
        if oldest_wait >= self.QUEUE_WAIT_LOG_SECONDS and now - self.last_queue_backlog_log >= 300:
            # 节流: poll 每秒一轮, 积压未消时此前每秒刷一行 warning。
            self.last_queue_backlog_log = now
            LOG.warning("queue backlog: %d queued, oldest waiting %.0fs", len(queued), oldest_wait)
        interactive_types = self.execution_specs.interactive_types()
        # 用户发起的任务先于系统后台任务: 2026-10-24 生产事故——47 个画质分析
        # (每个约 2h) 占满批量队列, 用户「追番」排队 15 分钟未开始并最终
        # 2h 僵尸过期。同一类内仍按排队时间 FIFO。
        queued.sort(
            key=lambda item: (
                bool(item.get("system_task")),
                str(item.get("type") or "") not in interactive_types,
                str(item.get("queued_at") or item.get("created_at") or ""),
            )
        )
        runnable = [job for job in queued if self.job_handlers.supports(job)]
        runnable = [job for job in runnable if (
            (admit := self.execution_specs.require(str(job.get('type') or '')).admission) is None or admit(job))]
        # 已在执行中的排队任务(已派发线程、状态尚未翻转)不再占用并发窗口,
        # 否则两个僵死的队头任务会把窗口永久占满, 后面全部饿死。
        inflight = set(self.job_dispatcher.inflight())
        runnable = [job for job in runnable if str(job.get("id") or "") not in inflight]
        # media_scan 在前一个扫描运行期间排队属合法等待(start_media_scan
        # 单线程串行), 不按僵尸过期——生产实锤: 扫描 ~2h/轮, 后续定时扫描
        # 排队 2h 即被误标失败, 共 13 个。
        scan_running = bool(self.media_scan_thread and self.media_scan_thread.is_alive())
        ac_thread = getattr(self, "acoustic_scan_thread", None)
        acoustic_running = bool(ac_thread and ac_thread.is_alive())
        zombies = [
            job
            for job in runnable
            if _job_age_seconds(job, now) >= self.QUEUED_ZOMBIE_SECONDS
            and self.execution_specs.require(str(job.get("type") or "")).concurrency_group not in {"media_scan", "acoustic_scan"}
            # Waiting behind another serial batch can legitimately exceed two hours.
            and self.execution_specs.require(str(job["type"])).priority_class != "coordinator"
            and str(job.get("type") or "") != "hardsub"
        ]
        for job in zombies:
            job_id = str(job.get("id") or "")
            age = _job_age_seconds(job, now)
            if self.jobs.expire_queued(
                [job_id],
                expected={job_id: job},
                error="任务在队列中长时间未能执行，已过期",
                error_key="jobs.zombie.error",
                message="该任务排队超过时限仍未开始，已自动结束；请重新提交。",
                message_key="jobs.zombie.message",
            ):
                LOG.warning("expired zombie queued job_id=%s type=%s age=%.0fs", job_id[:12], job.get("type"), age)
        if zombies:
            expired = {str(job.get("id") or "") for job in zombies}
            runnable = [job for job in runnable if str(job.get("id") or "") not in expired]
        # A busy independent scan slot must not consume a shared batch slot.
        if scan_running:
            runnable = [job for job in runnable if self.execution_specs.require(str(job.get("type") or "")).concurrency_group != "media_scan"]
        if acoustic_running:
            runnable = [job for job in runnable if self.execution_specs.require(str(job.get("type") or "")).concurrency_group != "acoustic_scan"]
        # 并发上限语义: worker_concurrency 约束运行中的交互与批量任务,
        # 而不是每轮选出的数量——否则长任务不结束时, 每轮都会再派新任务,
        # 线程数无界增长(内存模拟实锤: 配置 2, 两轮后 4 个在跑)。交互与
        # 批量分别限额, 各自最多占 N-1 槽: 交互对话不能排在成小时的批量
        # 后面, 批量吞吐也不能被慢对话挤没。
        total_cap, interactive_cap, batch_cap = self.concurrency_caps()
        inflight_ids = self.job_dispatcher.inflight()
        running = {"interactive": 0, "batch": 0}
        # One bounded orchestration slot, sharing dispatcher leases and shutdown.
        # Never charge a waiting parent to the pool that must run its children.
        coordinator_running = False
        running_total = 0
        hardsub_running = False
        for job_id in inflight_ids:
            job_record = self.jobs.get(job_id)
            job_type = str((job_record or {}).get("type") or "")
            policy = self.execution_specs.spec_for(job_type)
            if policy and policy.priority_class == "coordinator":
                coordinator_running = True
                continue
            running_total += 1
            hardsub_running = hardsub_running or job_type == "hardsub"
            # 不在任务表里的在跑任务按批量计(保守: 不挤占交互槽)。
            running["interactive" if job_type in interactive_types else "batch"] += 1
        dispatched = 0
        # Only reorder scans within their own slot. An already-running scan keeps its lease.
        scans = iter(sorted((j for j in runnable if j.get("type") == "media_scan"),
                            key=lambda j: not j.get("import_priority")))
        for queued_row in runnable:
            job = next(scans) if queued_row.get("type") == "media_scan" else queued_row
            if self.stop_event.is_set():
                break
            job_type = str(job.get("type") or "")
            spec = self.execution_specs.require(job_type)
            if spec.concurrency_group == "media_scan":
                if not scan_running:
                    self.job_handlers.dispatch(job)
                    scan_running = True
                continue
            if spec.concurrency_group == "acoustic_scan":
                if not acoustic_running:
                    self.job_handlers.dispatch(job)
                    acoustic_running = True
                continue
            if spec.priority_class == "coordinator":
                if not coordinator_running:
                    coordinator_running = self.job_dispatcher.dispatch(self.job_handlers, job)
                continue
            if job_type == "hardsub" and hardsub_running:
                continue
            if running_total >= total_cap or dispatched >= total_cap:
                continue
            is_interactive = job_type in interactive_types
            bucket = "interactive" if is_interactive else "batch"
            cap = interactive_cap if is_interactive else batch_cap
            if running[bucket] >= cap:
                continue  # 该类满额: 跳过它, 让另一类继续用剩余额度。
            # Registry validation permits only shared threaded tasks here.
            if self.job_dispatcher.dispatch(self.job_handlers, job):
                hardsub_running = hardsub_running or job_type == "hardsub"
                running[bucket] += 1
                running_total += 1
                dispatched += 1

    def concurrency_caps(self) -> tuple[int, int, int]:
        """共享执行池的并发上限(总数、交互、批量)。协调任务另有单槽。

        两类各自最多占 worker_concurrency - 1 槽: 一类打满也永远给另一类
        留一个槽, 谁都无法把对方完全饿死。
        """
        total = max(1, int(self.config.worker_concurrency))
        per_class = max(1, total - 1)
        return total, per_class, per_class

    def start_media_scan(self, job_id: str) -> None:
        if self.stop_event.is_set() or (self.media_scan_thread and self.media_scan_thread.is_alive()):
            return
        lease_key = f"media-scan:{job_id}"
        lease_owner = f"{self.owner}:{job_id}"
        lease_seconds = 3 * 60
        if not claim_dispatch_lease(self.runtime.repository, lease_key, lease_owner, lease_seconds):
            return
        scan_stop = threading.Event()
        scope = ExecutionScope(job_id)
        self._media_scan_scope, self._media_scan_stop = scope, scan_stop

        def run_scan() -> None:
            lease_stop = threading.Event()

            def keep_lease_alive() -> None:
                next_renewal = time.monotonic() + self.MEDIA_SCAN_KEEPALIVE_SECONDS
                while not lease_stop.wait(0.1):
                    if self.stop_event.is_set():
                        scan_stop.set()
                        scope.revoke()
                        return
                    if time.monotonic() < next_renewal:
                        continue
                    try:
                        renewed = self.runtime.repository.renew_lease(lease_key, lease_owner, lease_seconds)
                    except Exception:
                        renewed = False
                    if not renewed:
                        LOG.error("lost media scan lease job_id=%s", job_id)
                        scan_stop.set()
                        scope.revoke()
                        return
                    next_renewal = time.monotonic() + self.MEDIA_SCAN_KEEPALIVE_SECONDS

            heartbeat = threading.Thread(
                target=keep_lease_alive,
                name=f"media-scan-lease-{job_id[-8:]}",
                daemon=True,
            )
            try:
                heartbeat.start()
                if self.runtime.media_library is not None:
                    with dispatch_scope(scope):
                        indexed = self.runtime.media_library.run_scan_job(job_id, scan_stop)
                    if indexed and not self.stop_event.is_set():
                        self.refresh_controller.request_soon()
            except Exception:
                LOG.exception("media scan worker failed job_id=%s", job_id)
            finally:
                lease_stop.set()
                if heartbeat.ident is not None:
                    heartbeat.join(timeout=0.1)
                self.runtime.repository.release_lease(lease_key, lease_owner)

        self.media_scan_thread = threading.Thread(
            target=run_scan,
            name=f"media-scan-{job_id[-8:]}",
            daemon=True,
        )
        try:
            self.media_scan_thread.start()
        except Exception:
            self.media_scan_thread = None
            self.runtime.repository.release_lease(lease_key, lease_owner)
            raise

    def schedule_media_scans(self) -> None:
        if self.runtime.media_library is None:
            return
        now = time.time()
        if now - self.last_media_schedule < 60:
            return
        self.last_media_schedule = now
        root_ids = self.runtime.media_library.repository.due_root_ids(now)
        if root_ids:
            self.runtime.media_library.enqueue_scan(root_ids, full=False, owner=None, system_task=True)

    def schedule_quality_analysis(self) -> None:
        """Let the measured-quality owner admit a bounded rotation off-click."""
        domain = self.runtime.quality_jobs
        if domain is None:
            return
        now = time.time()
        # Keep the original budget of 12 probes and two admissions per five
        # minutes. Fill the single slot only when it is free. A long-running
        # analysis should never create its own queue backlog or starve intake.
        if now - self.last_quality_schedule < 150 or now < self.next_quality_slot_check:
            return
        self.next_quality_slot_check = now + 15
        if not domain.periodic_ready():
            return
        self.last_quality_schedule = now
        snapshot = self.runtime.catalog_snapshot.enriched_cached_snapshot()
        if snapshot is None:
            return
        result = domain.schedule(snapshot, check_limit=6, enqueue_limit=1, idle_only=True)
        if result.get('enqueued'):
            LOG.info(
                "quality analysis scheduled checked=%s measured=%s cooling=%s enqueued=%s",
                result.get('checked'), result.get('measured'), result.get('cooling'), result.get('enqueued'),
            )

    def schedule_qb_completion_scans(self) -> None:
        """新完成的 qB 任务按根触发增量扫描(完成瞬间的文件才是完整的)。"""
        try:
            result = self.qb_completion_scans.run_once()
        except Exception:
            LOG.exception("qb completion scan scheduler failed")
            return
        if result.get("newly"):
            self.refresh_controller.request_soon()
        if result.get("enqueued_roots"):
            LOG.info(
                "media scan enqueued after qb completions roots=%s newly=%s",
                result.get("enqueued_roots"), result.get("newly"),
            )

    def schedule_scrape_review_dispatch(self) -> None:
        """扫描产生的低置信度刮削确认卡交给小寻自动核对(15 分钟一轮)。"""
        now = time.time()
        if now - self.last_scrape_review_dispatch < 900:
            return
        self.last_scrape_review_dispatch = now
        # Leave reviews available for manual confirmation on a local-only installation.
        if not self.runtime.research.model().available():
            return
        if not self.runtime.repository.acquire_lease("scrape-review-dispatch", self.owner, 840):
            return
        try:
            from .services.scrape_review_dispatch import dispatch_pending

            result = dispatch_pending(
                self.runtime,
                enqueue_agent=lambda owner, query, **kwargs: self.agent.enqueue(owner, query, **kwargs),
            )
            if result.get("status") not in {"idle", "disabled"}:
                LOG.info("scrape review dispatch status=%s items=%s", result.get("status"), result.get("dispatched") or result.get("pending"))
        except Exception:
            LOG.exception("scrape review dispatch failed")

    def schedule_agent_follows(self) -> None:
        now = time.time()
        if now - self.last_agent_follow_schedule < 60:
            return
        self.last_agent_follow_schedule = now
        if not self.runtime.repository.acquire_lease("agent-follow-scheduler", self.owner, 55):
            return
        self.agent.enqueue_due_follows(limit=max(1, self.config.worker_concurrency))

    def refresh_status(self) -> None:
        """Start or collect one refresh; all waiting belongs to its controller."""
        if not hasattr(self, "refresh_controller"):
            self.refresh_controller = RefreshController(
                self.runtime.maintenance.refresh, self.runtime.repository, self.stop_event,
                deadline_seconds=self.REFRESH_DEADLINE_SECONDS,
            )
            self.refresh_controller.last_refresh = self.last_refresh
        self.refresh_controller.tick()
        # Keep existing diagnostic attributes available to callers.
        self.last_refresh = self.refresh_controller.last_refresh
        self._refresh_thread = self.refresh_controller.thread
        self._refresh_started_at = self.refresh_controller.started_wall

    def _enter_phase(self, name: str) -> None:
        self._phase_name = name
        self._phase_started_at = time.time()

    def _heartbeat_loop(self) -> None:
        """独立心跳线程: 调度循环当前阶段推进正常时按节拍写心跳; 某阶段
        超过 PHASE_STUCK_SECONDS 无进展则停写——心跳过期从此准确表达
        "调度器卡死", 而不是"外部站点慢"。阶段与队列等待写 worker_state。"""
        stuck_logged = False
        while not self.stop_event.wait(self.HEARTBEAT_INTERVAL_SECONDS):
            waited = time.time() - self._phase_started_at
            if waited > self.PHASE_STUCK_SECONDS:
                if not stuck_logged:
                    LOG.error(
                        "worker phase '%s' has made no progress for %.0fs; suspending heartbeat (will read as dead)",
                        self._phase_name,
                        waited,
                    )
                    stuck_logged = True
                continue
            stuck_logged = False
            try:
                self.runtime.repository.set_meta("worker_heartbeat", str(time.time()))
                self.runtime.repository.set_meta(
                    "worker_state",
                    json.dumps({
                        "phase": self._phase_name,
                        "phase_seconds": round(waited, 1),
                        "queue": self.last_queue_stats,
                        "maintenance": self.maintenance_lane.snapshot() if hasattr(self, "maintenance_lane") else {},
                    }, ensure_ascii=False),
                )
            except Exception:
                LOG.exception("heartbeat write failed")

    def _check_image_prefetch(self) -> None:
        check_background_write()
        if self.stop_event.is_set():
            raise InterruptedError("图片预取 Worker 已停止")

    def _prefetch_image(self, remote: str) -> bool:
        with external_execution(self._check_image_prefetch):
            return self.runtime.maintenance.covers.prefetch_cover(remote)

    def prefetch(self) -> None:
        now = time.time()
        if now - self.last_prefetch < 6 * 60 * 60:
            return
        if not self.runtime.repository.acquire_lease("mikan-prefetch", self.owner, 30 * 60):
            return
        self.last_prefetch = now
        try:
            with external_execution(self._check_image_prefetch):
                self.runtime.maintenance.prefetch_calendar()
            payload, _generated_at = self.runtime.repository.load_status()
            for item in (payload or {}).get("items") or []:
                if not isinstance(item, dict):
                    continue
                bangumi = item.get("bangumi_tv")
                if not isinstance(bangumi, dict):
                    bangumi = {}
                subject = bangumi.get("subject")
                if not isinstance(subject, dict):
                    subject = {}
                raw_images = subject.get("images")
                images: dict[str, Any] = raw_images if isinstance(raw_images, dict) else {}
                remote = next(
                    (
                        str(value)
                        for value in (
                            item.get("cover_remote"),
                            subject.get("image"),
                            images.get("large"),
                            images.get("common"),
                            images.get("medium"),
                        )
                        if value
                    ),
                    "",
                )
                if remote:
                    self._prefetch_image(remote)
        except InterruptedError:
            return
        except Exception:
            LOG.exception("Mikan prefetch failed")

    def recover_pending_upload(self) -> None:
        now = time.monotonic()
        if now < self._next_upload_recovery:
            return
        self._next_upload_recovery = now + 60
        self._upload_recovery_cursor, recovered = self.runtime.upload_installation.retry_interrupted_upload(
            self._upload_recovery_cursor
        )
        if recovered:
            LOG.info("recovered a pending media upload")

    def cleanup_uploads(self) -> None:
        now = time.time()
        if now - self.last_upload_cleanup < 6 * 60 * 60:
            return
        if not self.runtime.repository.acquire_lease("uploads-cleanup", self.owner, 10 * 60):
            return
        self.last_upload_cleanup = now
        try:
            cleaned = self.upload_cleanup_service.cleanup_stale_uploads()
            if cleaned:
                LOG.info("expired %d stale uploads", cleaned)
        except Exception:
            LOG.exception("stale upload cleanup failed")

    def cleanup_cache(self) -> None:
        now = time.time()
        if now - self.last_cache_cleanup < 6 * 60 * 60:
            return
        if not self.runtime.repository.acquire_lease("cache-cleanup", self.owner, 10 * 60):
            return
        self.last_cache_cleanup = now
        # Allow a single revalidation window for offline display. Stored
        # expiry still requires rematching before posting and a full refresh.
        cutoff = now - DANMAKU_REFRESH_INTERVAL
        self.runtime.repository.delete_expired_cache("dandan_match", now=cutoff)
        self.runtime.repository.delete_expired_cache("dandan_comments", now=cutoff)
        self.runtime.repository.delete_expired_cache("agent_download_evidence_v1", now=now)
        self.runtime.repository.delete_expired_cache("scan_probe_failure", now=now)

    def prefetch_credits(self) -> None:
        now = time.time()
        priority = self.credits.has_priority_prefetch()
        interval = 5 if priority else 30
        if now - self.last_credits_prefetch < interval:
            return
        # A completed full-library scan means there is nothing left to warm for a
        # long while; rescanning every interval only burns CPU.
        if not priority and now < self.credits_idle_until:
            return
        lease_owner = f"{self.owner}:{int(now)}"
        if not self.runtime.repository.acquire_lease("bangumi-credits-prefetch", lease_owner, 25):
            return
        self.last_credits_prefetch = now
        try:
            with external_execution(self._check_image_prefetch):
                progressed = self.credits.prefetch_one(stop=self.stop_event)
        except InterruptedError:
            return
        except Exception:
            LOG.exception("Bangumi credits prefetch failed")
            return
        if not progressed:
            self.credits_idle_until = time.time() + self.CREDITS_IDLE_COOLDOWN_SECONDS

    # 封面预取每轮最多检查的条目数: 媒体库几千条目全量扫一遍会把主循环
    # 卡住数分钟(排队任务全部跟着饿死), 改为轮转窗口分摊到多个 tick。
    MEDIA_COVER_PREFETCH_BATCH = 200

    def prefetch_media_cover(self) -> None:
        if self.runtime.media_library is None:
            return
        now = time.time()
        if now - self.last_media_cover_prefetch < 15:
            return
        self.last_media_cover_prefetch = now
        items = self.runtime.media_library.repository.list_items()
        if not items:
            return
        cursor = self._media_cover_cursor % len(items)
        batch = items[cursor : cursor + self.MEDIA_COVER_PREFETCH_BATCH]
        if len(batch) < self.MEDIA_COVER_PREFETCH_BATCH:
            batch += items[: self.MEDIA_COVER_PREFETCH_BATCH - len(batch)]
        self._media_cover_cursor = (cursor + len(batch)) % len(items)
        for item in batch:
            raw_metadata = item.get("metadata")
            metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
            raw_images = metadata.get("images")
            images: dict[str, Any] = raw_images if isinstance(raw_images, dict) else {}
            episode_images = [
                str(row.get("image") or row.get("still") or "")
                for row in (metadata.get("episodes") or [])
                if isinstance(row, dict) and (row.get("image") or row.get("still"))
            ]
            remote = next(
                (
                    str(value)
                    for value in (
                        images.get("large"),
                        images.get("common"),
                        images.get("medium"),
                        *episode_images,
                    )
                    if value and self.runtime.maintenance.covers.cached_cover_url(str(value), fetch_missing=False) == str(value)
                ),
                "",
            )
            if not remote or self.runtime.maintenance.covers.cached_cover_url(remote, fetch_missing=False) != remote:
                continue
            failure_key = hashlib.sha256(remote.encode("utf-8")).hexdigest()
            if self.runtime.cache.get("media_cover_prefetch_failure", failure_key, 60 * 60):
                continue
            if not self._prefetch_image(remote):
                self.runtime.cache.set("media_cover_prefetch_failure", failure_key, {"failed_at": now})
            return

    def optimize_seeded_media(self) -> None:
        now = time.time()
        if now - self.last_seeded_media_scan < 60:
            return
        if self.seeded_media_thread and self.seeded_media_thread.is_alive():
            return
        self.last_seeded_media_scan = now
        if not self.runtime.repository.acquire_lease("seeded-media-optimizer", self.owner, 6 * 60 * 60):
            return

        def run_optimizer() -> None:
            try:
                SeededMediaOptimizer(self.runtime, self.stop_event).run_once(
                    allow_new_jobs=self.runtime.maintenance.qb_configured(),
                )
            except InterruptedError:
                LOG.info("seeded media optimizer stopped with worker")
            except Exception:
                LOG.exception("seeded media optimization failed")
            finally:
                self.runtime.repository.release_lease("seeded-media-optimizer", self.owner)

        self.seeded_media_thread = threading.Thread(
            target=run_optimizer,
            name="seeded-media-optimizer",
            daemon=True,
        )
        self.seeded_media_thread.start()

    def start_acoustic_scan(self, job_id: str) -> None:
        acoustic = getattr(self.runtime, "acoustic", None)
        ac_thread = getattr(self, "acoustic_scan_thread", None)
        if acoustic is None or self.stop_event.is_set() or (ac_thread and ac_thread.is_alive()):
            return
        lease_key = f"acoustic-scan:{job_id}"
        lease_owner = f"{self.owner}:{job_id}"
        lease_seconds = 3 * 60
        if not claim_dispatch_lease(self.runtime.repository, lease_key, lease_owner, lease_seconds):
            return
        scan_stop = threading.Event()
        scope = ExecutionScope(job_id)
        self._acoustic_scan_scope, self._acoustic_scan_stop = scope, scan_stop

        def run_scan() -> None:
            lease_stop = threading.Event()

            def keep_lease_alive() -> None:
                next_renewal = time.monotonic() + self.MEDIA_SCAN_KEEPALIVE_SECONDS
                while not lease_stop.wait(0.1):
                    if self.stop_event.is_set():
                        scan_stop.set()
                        scope.revoke()
                        return
                    if time.monotonic() < next_renewal:
                        continue
                    try:
                        renewed = self.runtime.repository.renew_lease(lease_key, lease_owner, lease_seconds)
                    except Exception:
                        renewed = False
                    if not renewed:
                        LOG.error("lost acoustic scan lease job_id=%s", job_id)
                        scan_stop.set()
                        scope.revoke()
                        return
                    next_renewal = time.monotonic() + self.MEDIA_SCAN_KEEPALIVE_SECONDS

            heartbeat = threading.Thread(
                target=keep_lease_alive,
                name=f"acoustic-scan-lease-{job_id[-8:]}",
                daemon=True,
            )
            try:
                heartbeat.start()
                with dispatch_scope(scope):
                    acoustic.run_scan_job(job_id, scan_stop)
            except Exception:
                LOG.exception("acoustic scan worker failed job_id=%s", job_id)
            finally:
                lease_stop.set()
                if heartbeat.ident is not None:
                    heartbeat.join(timeout=0.1)
                self.runtime.repository.release_lease(lease_key, lease_owner)

        self.acoustic_scan_thread = threading.Thread(
            target=run_scan,
            name=f"acoustic-scan-{job_id[-8:]}",
            daemon=True,
        )
        try:
            self.acoustic_scan_thread.start()
        except Exception:
            self.acoustic_scan_thread = None
            self.runtime.repository.release_lease(lease_key, lease_owner)
            raise

    def schedule_acoustic_scan(self) -> None:
        acoustic = getattr(self.runtime, "acoustic", None)
        if acoustic is None:
            return
        manual, _boost_bid = acoustic.consume_manual_request()
        now = time.time()
        if not manual and now - self.last_acoustic_scan < 120:
            return
        # 先清理历史上可能堆积的重复排队/僵尸过期声学扫描卡片, 防止任务列表刷屏。
        if hasattr(acoustic, "cleanup_stale_scan_jobs"):
            acoustic.cleanup_stale_scan_jobs()
        if not acoustic.get_settings().get("enabled"):
            self.last_acoustic_scan = now
            return
        self.last_acoustic_scan = now
        if not manual:
            if acoustic.yield_reason():
                return
            if hasattr(acoustic, "has_pending_episodes") and not acoustic.has_pending_episodes():
                return
        # 走任务域: 让声学扫描在任务列表可见、可取消、有进度(acoustic_scan
        # 执行器内单槽由 jobs registry 并发组与 start_acoustic_scan 线程保证)。
        jobs = getattr(self.runtime, "jobs", None)
        media = getattr(jobs, "media", None) if jobs is not None else None
        if media is None:
            return
        try:
            acoustic.ensure_scan_job()
        except Exception:
            LOG.warning("acoustic scan job submission failed", exc_info=True)

    def schedule_pikpak_offload(self) -> None:
        """Submit long-stalled qB tasks to PikPak cloud offline download.

        纯增量兜底: 只把磁力提交到云端, 本地 qB 任务不暂停/不删除/不改
        Tracker。空闲时每 5 分钟检查一次, 滚动下载活跃时每 45 秒检查, 网络都
        走应用代理且失败只记状态, 不会拖垮 worker 循环。
        """
        now = time.time()
        elapsed = now - self.last_pikpak_offload
        remaining = getattr(self, "pikpak_interval", 300) - elapsed
        if remaining > 0:
            if now - getattr(self, "_pikpak_probe", self.last_pikpak_offload) < 5:
                return
            self._pikpak_probe = now
            if not retry_requested_since(self.pikpak, self.last_pikpak_offload):
                return
        if not self.runtime.repository.acquire_lease("pikpak-offload", self.owner, 280):
            return
        self.last_pikpak_offload = now
        try:
            # A retry can wake this lane early without postponing the usual round.
            self.pikpak_interval = remaining if remaining > 0 else 300
            result = (self.pikpak.run_offload_cycle(retries_only=True) if remaining > 0
                      else self.pikpak.run_offload_cycle())
            if (result.get("rolling_enabled") and result.get("status") == "active" and not result.get("errors")
                    and result.get("rolling_work")):
                self.pikpak_interval = min(self.pikpak_interval, 45)
            if result.get("submitted_now") or result.get("errors"):
                LOG.info(
                    "pikpak offload status=%s submitted_now=%s running=%s complete=%s errors=%s",
                    result.get("status"),
                    result.get("submitted_now"),
                    result.get("running"),
                    result.get("complete"),
                    result.get("errors"),
                )
        except Exception:
            LOG.exception("pikpak offload scheduler failed")
        finally:
            self.runtime.repository.release_lease("pikpak-offload", self.owner)

    def schedule_episode_backfill(self) -> None:
        """自动补全缺集: 已更新但缺失且无下载进程的集按订阅字幕组补种。

        节奏 15 分钟一轮; RSS 探测走既有缓存, 每轮最多 3 部作品/每部 2 集,
        失败系列 6 小时冷却, 全部复用已审的 retry 通道, 不碰既有任务。
        """
        now = time.time()
        if now - self.last_backfill_schedule < 900:
            return
        self.last_backfill_schedule = now
        if not self.runtime.repository.acquire_lease("episode-backfill", self.owner, 840):
            return
        try:
            result = self.backfill.run_once()
            if result.get("backfilled") or result.get("agent_runs") or result.get("notices") or result.get("errors"):
                LOG.info(
                    "episode backfill status=%s backfilled=%s agent=%s notices=%s errors=%s",
                    result.get("status"),
                    result.get("backfilled"),
                    result.get("agent_runs"),
                    result.get("notices"),
                    result.get("errors"),
                )
        except Exception:
            LOG.exception("episode backfill scheduler failed")
        finally:
            self.runtime.repository.release_lease("episode-backfill", self.owner)

    def schedule_subscription_engine(self) -> None:
        """Project-owned RSS polling; disabled by default and shadow-first.

        Interval comes from ``rss_poll_interval_seconds`` (min 300s). The
        maintenance lease keeps Web and Worker from polling the same feeds.
        """
        engine = self.runtime.subscription_engine
        if not engine.enabled():
            return
        interval = engine.poll_interval_seconds()
        now = time.time()
        if now - self.last_subscription_engine_schedule < interval:
            return
        self.last_subscription_engine_schedule = now
        if not self.runtime.repository.acquire_lease(
            "subscription-engine", self.owner, max(interval - 60, 240)
        ):
            return
        try:
            result = engine.run_once()
            if result.get("status") != "disabled" and (
                result.get("new_episodes") or result.get("parse_failures") or result.get("errors")
            ):
                LOG.info(
                    "subscription engine status=%s mode=%s feeds=%s polled=%s new=%s submitted=%s skipped=%s parse_failures=%s errors=%s",
                    result.get("status"), result.get("mode"), result.get("feeds"), result.get("polled"),
                    result.get("new_episodes"), result.get("submitted"), result.get("skipped"),
                    result.get("parse_failures"), result.get("errors"),
                )
        except Exception:
            LOG.exception("subscription engine scheduler failed")
        finally:
            self.runtime.repository.release_lease("subscription-engine", self.owner)

    def prioritize_episode_queue(self) -> None:
        """Give recently collected episodes a one-shot queue priority bump.

        New torrents are appended to the BACK of the qB queue, so behind a
        months-old backlog a fresh episode can sit at 0% indefinitely even
        though its subscription is healthy.
        """
        if not self.runtime.maintenance.qb_configured():
            return
        try:
            result = self.episode_queue.run_once(owner=self.owner)
        except Exception:
            # qB being unreachable must not skip the remaining cycle steps.
            LOG.exception("episode queue prioritizer failed")
            return
        if result.get("bumped") or result.get("errors"):
            LOG.info(
                "episode queue priority status=%s eligible=%s bumped=%s errors=%s",
                result.get("status"),
                result.get("eligible"),
                result.get("bumped"),
                result.get("errors"),
            )

    def cleanup_duplicate_episodes(self) -> None:
        """Delete superseded v1 releases once their v2 replacement is complete."""
        if not self.runtime.maintenance.qb_configured():
            return
        try:
            result = self.duplicate_episodes.run_once(owner=self.owner)
        except Exception:
            LOG.exception("duplicate episode cleanup failed")
            return
        if result.get("deleted") or result.get("errors"):
            LOG.info(
                "duplicate episode cleanup status=%s deleted=%s errors=%s",
                result.get("status"),
                result.get("deleted"),
                result.get("errors"),
            )

    def _build_periodic_specs(self) -> tuple[PeriodicSpec, ...]:
        # One authoritative ordered list. Frequency/feature switches remain
        # owned by the same domain methods, including their existing leases.
        return (
            PeriodicSpec("proxy_config", self.runtime.refresh_proxy),
            PeriodicSpec("proxy_core_health", self.ensure_proxy_core_healthy),
            PeriodicSpec("prefetch", self.prefetch),
            PeriodicSpec("credits_prefetch", self.prefetch_credits),
            PeriodicSpec("media_cover_prefetch", self.prefetch_media_cover),
            PeriodicSpec("media_scan_schedule", self.schedule_media_scans),
            PeriodicSpec("media_fetch_scan_retry", self.retry_media_fetch_scans),
            PeriodicSpec("quality_analysis_schedule", self.schedule_quality_analysis),
            PeriodicSpec("agent_follow_schedule", self.schedule_agent_follows),
            PeriodicSpec("agent_followup_retry", self.retry_agent_fetch_followups),
            PeriodicSpec("scrape_review_dispatch", self.schedule_scrape_review_dispatch),
            PeriodicSpec("cache_cleanup", self.cleanup_cache),
            PeriodicSpec("upload_recovery", self.recover_pending_upload),
            PeriodicSpec("uploads_cleanup", self.cleanup_uploads),
            PeriodicSpec("pikpak_offload", self.schedule_pikpak_offload),
            PeriodicSpec("episode_backfill", self.schedule_episode_backfill),
            PeriodicSpec("subscription_engine", self.schedule_subscription_engine),
            PeriodicSpec("episode_queue_priority", self.prioritize_episode_queue),
            PeriodicSpec("duplicate_cleanup", self.cleanup_duplicate_episodes),
            PeriodicSpec("seeded_media", self.optimize_seeded_media),
            PeriodicSpec("acoustic_scan", self.schedule_acoustic_scan),
            PeriodicSpec("series_review", self._maintain_series_reviews),
            PeriodicSpec("series_relations", self._maintain_series_relations),
        )

    def _maintain_series_reviews(self) -> None:
        if self.runtime.media_library is not None:
            self.runtime.media_library.series_review_maintenance()

    def _maintain_series_relations(self) -> None:
        if self.runtime.media_library is not None:
            self.runtime.media_library.series_relations_maintenance()

    def ensure_proxy_core_healthy(self) -> None:
        """有界自愈: 崩溃重启预算与冷却由管理器内部约束, 不阻塞维护车道。"""
        try:
            self.proxy_core.ensure_healthy()
        except Exception:
            LOG.exception("proxy core health check failed")

    def maintain(self) -> None:
        self.maintenance_lane.tick()

    CYCLE_PHASES: tuple[tuple[str, Any], ...] = (
        ("jobs", lambda self: self.process_jobs()),
        ("refresh", lambda self: self.refresh_status()),
        ("maintenance", lambda self: self.maintain()),
    )

    def shutdown(self, budget_seconds: float = 15) -> None:
        """All background threads share one grace period; dependencies stay alive."""
        deadline = time.monotonic() + budget_seconds
        self.stop_event.set()
        watcher = getattr(self, "media_watcher", None)
        if watcher is not None:
            watcher.stop(timeout=3)
        self.job_dispatcher.stop()
        self.refresh_controller.stop()
        self.maintenance_lane.stop()
        scope = getattr(self, "_media_scan_scope", None)
        if scope is not None:
            scope.stopped.set()
        scan_stop = getattr(self, "_media_scan_stop", None)
        if scan_stop is not None:
            scan_stop.set()
        ac_scope = getattr(self, "_acoustic_scan_scope", None)
        if ac_scope is not None:
            ac_scope.stopped.set()
        ac_stop = getattr(self, "_acoustic_scan_stop", None)
        if ac_stop is not None:
            ac_stop.set()
        threads = (
            self.heartbeat_thread, self.seeded_media_thread, self.acoustic_scan_thread,
            self.media_scan_thread, getattr(self, "qb_completion_thread", None),
        )
        for thread in threads:
            if thread is not None and thread.is_alive():
                thread.join(max(0, deadline - time.monotonic()))
        self.refresh_controller.join(max(0, deadline - time.monotonic()))
        self.maintenance_lane.join(max(0, deadline - time.monotonic()))
        self.job_dispatcher.join_idle(max(0, deadline - time.monotonic()))
        # A network call may still be finishing. Runtime resources are retained
        # until process exit instead of being destroyed under a live thread.

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        self._enter_phase("startup")
        self.heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="worker-heartbeat", daemon=True
        )
        self.heartbeat_thread.start()
        self._start_media_watchers()
        while not self.stop_event.is_set():
            durations: dict[str, float] = {}
            cycle_started = time.monotonic()
            for phase_name, phase_call in self.CYCLE_PHASES:
                if self.stop_event.is_set():
                    break
                self._enter_phase(phase_name)
                phase_started = time.monotonic()
                try:
                    phase_call(self)
                except Exception:
                    LOG.exception("worker phase failed phase=%s", phase_name)
                durations[phase_name] = time.monotonic() - phase_started
            self.last_cycle_stats = durations
            slow = {name: round(seconds, 1) for name, seconds in durations.items() if seconds >= self.SLOW_PHASE_LOG_SECONDS}
            if slow:
                LOG.info("worker cycle slow phases: %s (total %.1fs)", slow, time.monotonic() - cycle_started)
            self._enter_phase("idle")
            self.stop_event.wait(self.config.worker_poll_seconds)
        self.shutdown()


def run() -> None:
    logging.basicConfig(level=os.getenv("AB_MONITOR_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = AppConfig.from_env()
    migrate(config, dry_run=False, force=False)
    Worker(config).run()


if __name__ == "__main__":
    run()
