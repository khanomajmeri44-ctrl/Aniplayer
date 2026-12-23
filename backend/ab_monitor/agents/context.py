from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from ..jobs import JobsRuntime, resolve_job_capabilities
from ..jobs.execution import ExecutionLost, JobExecutionContext

T = TypeVar("T")


class AgentLeaseRepository(Protocol):
    def acquire_lease(self, name: str, owner: str, ttl_seconds: float) -> bool: ...


@dataclass(slots=True)
class AgentRunContext:
    """Lifecycle state and capabilities for one durable agent-search job."""

    runtime: JobsRuntime
    repository: AgentLeaseRepository
    run_id: str
    job_id: str
    lease_owner: str
    token: str
    steps: list[dict[str, str]]
    activity_limit: int = 128
    activity: list[dict[str, str]] = field(default_factory=list)
    # 流式输出的 answer 前缀(从最终 JSON 增量提取), 随 partial_result 落库。
    stream_answer: str = ""

    @property
    def lease_key(self) -> str:
        return f"agent-run:{self.run_id}"

    def emit(self, kind: str, text: str) -> None:
        self.activity.append({"kind": str(kind)[:32], "text": str(text)[:1_000]})
        if len(self.activity) > self.activity_limit:
            del self.activity[: len(self.activity) - self.activity_limit]

    def renew_lease(self, seconds: float = 5 * 60) -> bool:
        self.execution.checkpoint()
        try:
            renewed = bool(self.repository.acquire_lease(self.lease_key, self.lease_owner, seconds))
        except Exception:
            renewed = False
        if not renewed:
            resolve_job_capabilities(self.runtime).agent.execution.invalidate_execution(self.job_id, self.token)
            raise ExecutionLost("Agent 执行租约已失效")
        return True

    def cancel_requested(self) -> bool:
        state = resolve_job_capabilities(self.runtime).agent.execution.execution_state(self.job_id, self.token)
        if state == "lost":
            raise ExecutionLost("Agent 执行权已失效")
        return state == "cancel-requested"

    @property
    def execution(self) -> JobExecutionContext:
        return resolve_job_capabilities(self.runtime).agent.execution.execution_context(self.job_id, self.token)

    def commit(self, callback: Callable[[], T]) -> T:
        return self.execution.commit(callback)

    def partial_result(self, *, mode: str, warning: str, execution: dict[str, Any] | None = None) -> dict[str, Any]:
        result = {
            "partial": True,
            "steps": self.steps,
            "log": self.activity,
            "stream_answer": self.stream_answer,
            "model_mode": mode,
            "model_warning": warning,
        }
        if execution is not None:
            result["execution"] = execution
            if execution.get("usage"):
                result["usage"] = execution["usage"]
        return result
