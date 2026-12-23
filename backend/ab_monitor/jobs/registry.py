"""Execution policy registry: every job type declares how it executes.

每种任务注册时同时声明处理器、执行方式、优先级类别、并发分组与取消能力,
消除"注册了处理器却漏进异步名单"的情况(quark_netdisk_fetch 曾长期以同步
方式占住 worker 循环, 即该缺陷的实例)。Worker 的派发集合一律从本注册表
派生, 不再维护第二份名单。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from ..services.job_dispatch import JobHandler, JobHandlerRegistry

ExecutionMode = Literal["threaded", "inline", "self_threaded"]
# A coordinator waits for child jobs and must never consume their execution capacity.
PriorityClass = Literal["interactive", "batch", "coordinator"]

# threaded: 经 ThreadedJobDispatcher 进守护线程(长任务禁止占用 worker 循环,
#           否则心跳停更=/health/ready 判死)。
# inline:   直接在 worker 循环执行(仅限毫秒级操作)。
# self_threaded: 处理器自管线程与单槽(media_scan 独立单槽, 在途状态由
#           start_media_scan 的线程槽 + media-scan:{job_id} 租约表达)。
_THREAD_MODES = frozenset({"threaded", "inline", "self_threaded"})
_PRIORITY_CLASSES = frozenset({"interactive", "batch", "coordinator"})


@dataclass(frozen=True, slots=True)
class ExecutionSpec:
    job_type: str
    handler: JobHandler
    mode: ExecutionMode
    priority_class: PriorityClass = "batch"
    # "" = 共享派发池(worker_concurrency 约束); 具名分组 = 该类有独立并发
    # 语义(如 media_scan 单槽), 由执行端负责, 派发循环据此外显记录。
    concurrency_group: str = ""
    cancelable: bool = True
    notes: str = ""
    total_deadline_seconds: float | None = None
    user_cancel_policy: Literal["record_ownership_stage"] = "record_ownership_stage"
    worker_stop_policy: Literal["cooperative"] = "cooperative"
    lease_loss_policy: Literal["revoke"] = "revoke"
    concurrency_limit: int | None = None
    admission: Callable[[dict[str, Any]], bool] | None = None


class JobExecutionRegistry:
    """Single source of truth for job execution policy."""

    def __init__(self) -> None:
        self._specs: dict[str, ExecutionSpec] = {}

    def register(self, spec: ExecutionSpec) -> None:
        job_type = str(spec.job_type or "").strip()
        if not job_type:
            raise ValueError("job type must not be empty")
        if spec.mode not in _THREAD_MODES:
            raise ValueError(f"unknown execution mode: {spec.mode}")
        if spec.mode == "inline":
            raise ValueError("persistent job handlers must not execute inline")
        if spec.mode == "self_threaded":
            if not spec.concurrency_group or type(spec.concurrency_limit) is not int or spec.concurrency_limit != 1:
                raise ValueError("self-threaded jobs require a named independent single slot")
        elif spec.concurrency_group or spec.concurrency_limit is not None:
            raise ValueError("shared threaded jobs must not declare an independent concurrency group")
        if spec.total_deadline_seconds is not None:
            raise ValueError("persistent jobs have no total execution deadline")
        if spec.user_cancel_policy != "record_ownership_stage" or type(spec.cancelable) is not bool:
            raise ValueError("user cancellation must use job records, ownership and execution stage")
        if spec.worker_stop_policy != "cooperative" or spec.lease_loss_policy != "revoke":
            raise ValueError("worker stop and lease loss require cooperative execution revocation")
        if spec.priority_class not in _PRIORITY_CLASSES:
            raise ValueError(f"unknown priority class: {spec.priority_class}")
        if not callable(spec.handler):
            raise ValueError("execution spec requires a callable handler")
        if spec.admission is not None and not callable(spec.admission):
            raise ValueError("execution admission must be a callable control-loop predicate")
        if job_type in self._specs:
            raise ValueError(f"duplicate execution spec: {job_type}")
        self._specs[job_type] = replace(spec, job_type=job_type)

    def spec_for(self, job_type: str) -> ExecutionSpec | None:
        return self._specs.get(str(job_type or ""))

    def require(self, job_type: str) -> ExecutionSpec:
        spec = self.spec_for(job_type)
        if spec is None:
            raise KeyError(f"no execution spec registered for: {job_type}")
        return spec

    @property
    def types(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    def types_by_mode(self, mode: ExecutionMode) -> frozenset[str]:
        return frozenset(job_type for job_type, spec in self._specs.items() if spec.mode == mode)

    def interactive_types(self) -> frozenset[str]:
        return frozenset(
            job_type for job_type, spec in self._specs.items() if spec.priority_class == "interactive"
        )

    def concurrency_groups(self) -> dict[str, tuple[str, ...]]:
        groups: dict[str, list[str]] = {}
        for job_type, spec in self._specs.items():
            if spec.concurrency_group:
                groups.setdefault(spec.concurrency_group, []).append(job_type)
        return {name: tuple(sorted(members)) for name, members in groups.items()}

    def handler_registry(self) -> JobHandlerRegistry:
        """Compatibility view for the existing dispatcher boundary."""
        from ..services.job_dispatch import JobHandlerRegistry

        registry = JobHandlerRegistry()
        for job_type, spec in self._specs.items():
            registry.register(job_type, spec.handler)
        return registry

    def describe(self) -> list[dict[str, object]]:
        """Human-readable policy table (diagnostics + G6 completeness evidence)."""
        return [
            {
                "job_type": spec.job_type,
                "mode": spec.mode,
                "priority_class": spec.priority_class,
                "concurrency_group": spec.concurrency_group,
                "cancelable": spec.cancelable,
                "notes": spec.notes,
                "total_deadline_seconds": spec.total_deadline_seconds,
                "user_cancel_policy": spec.user_cancel_policy,
                "worker_stop_policy": spec.worker_stop_policy,
                "lease_loss_policy": spec.lease_loss_policy,
                "concurrency_limit": spec.concurrency_limit,
                "has_admission": spec.admission is not None,
            }
            for spec in (self._specs[job_type] for job_type in self.types)
        ]


class _ExecutionPolicy(TypedDict, total=False):
    mode: ExecutionMode
    priority_class: PriorityClass
    concurrency_group: str
    concurrency_limit: int
    cancelable: bool
    notes: str


def default_execution_specs(
    handlers: dict[str, JobHandler],
    *,
    available: Callable[[str], bool] | None = None,
    quality_handler: JobHandler | None = None,
    quality_admission: Callable[[dict[str, Any]], bool] | None = None,
) -> list[ExecutionSpec]:
    """The repo-wide execution policy table.

    handlers: 各类型的处理器入口; available 可选过滤(如未启用媒体库时跳过
    media_scan/series_review)。quark_netdisk_fetch 在此修正为 threaded——
    网盘长任务此前以 inline 方式占住 worker 循环(心跳停更、全队列停摆)。
    """
    policies: list[tuple[str, _ExecutionPolicy]] = [
        ("subscribe", {"priority_class": "interactive",
                       "notes": "用户发起的追番确认; 不能被小时级后台批量任务饿死。"}),
        ("upload_finalize", {"cancelable": False, "notes": "qB 校验阶段由任务阶段与记录决定用户取消权限。"}),
        ("agent_search", {"priority_class": "interactive", "notes": "交互对话优先槽。"}),
        ("agent_download", {}),
        ("quark_fetch", {"notes": "WebDAV 长任务在线程中执行。"}),
        ("quark_netdisk_fetch", {"notes": "网盘目录取回在线程中执行，不能占住 Worker 循环。"}),
        ("pikpak_retrieve", {}),
        ("pikpak_cleanup", {"notes": "逐文件核对本地与云端内容，确认后仅释放已取回的视频。"}),
        ("media_scan", {"mode": "self_threaded", "concurrency_group": "media_scan", "concurrency_limit": 1,
                        "notes": "独立单槽: 自管线程与 media-scan:{job_id} 租约。"}),
        ("acoustic_scan", {"mode": "self_threaded", "concurrency_group": "acoustic_scan", "concurrency_limit": 1,
                           "notes": "声学识别扫描单槽: service.run_scan_job 内按礼让节奏跑多个周期。"}),
        ("series_review", {"cancelable": False, "notes": "LLM 判定失败按 retry_not_before 冷却重排。"}),
        ("ai_subtitle", {"notes": "AI 字幕长任务(ASR+小寻翻译, 每集 3-15 分钟)在线程中执行; "
                                  "域内并发由 AiSubtitleService 按 aisubs.max_concurrent 限流, "
                                  "每段 API 调用间 checkpoint 响应取消。"}),
        ("ai_subtitle_batch", {"priority_class": "coordinator", "notes": "AI 字幕整季/多集父任务在线程中串行调度单集子任务; "
                                        "进度按已完成集数与当前子任务百分比汇总。"}),
        ("hardsub", {"notes": "画面文字翻译长任务(OCR 逐帧替换+编码, 每集 30-90 分钟)在线程中执行; "
                              "进程内单槽由 HardsubService 限流, 逐帧 checkpoint 响应取消; "
                              "排队超过 2h 不按僵尸过期(worker.py 按类型豁免), 整季链式任务可合法长队。"}),
    ]
    result = []
    for job_type, policy in policies:
        if available is not None and not available(job_type):
            continue
        callback = handlers.get(job_type)
        if not callable(callback):
            raise ValueError(f"missing callable handler for execution policy: {job_type}")
        result.append(ExecutionSpec(
            job_type, callback,
            mode=policy.get("mode", "threaded"),
            priority_class=policy.get("priority_class", "batch"),
            concurrency_group=str(policy.get("concurrency_group", "")),
            concurrency_limit=policy.get("concurrency_limit"),
            cancelable=policy.get("cancelable", True),
            notes=str(policy.get("notes", "")),
            total_deadline_seconds=None,
            user_cancel_policy="record_ownership_stage",
            worker_stop_policy="cooperative",
            lease_loss_policy="revoke",
        ))
    if quality_handler is not None:
        if not callable(quality_admission):
            raise ValueError("quality analysis requires an explicit cooldown admission predicate")
        result.append(ExecutionSpec('quality_analysis', quality_handler, 'threaded',
                                    notes='有界后台画质分析，真实进程占用全局单槽，播放期间退让。',
                                    admission=quality_admission))
    elif quality_admission is not None:
        raise ValueError("quality admission requires a handler")
    return result
