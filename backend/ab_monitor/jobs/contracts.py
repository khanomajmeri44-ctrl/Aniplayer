"""Typed contracts for the background job domain.

任务域契约: 任务记录视图、提交请求、去重策略、执行结果与用户身份上下文。
本包(及其依赖)不得引用旧 Monitor、qB、NAS、模型或兼容 HTTP 服务;
身份与权限一律来自服务端认证结果构造的 JobActor, 不从请求字段推导。
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

JobStatus = Literal["queued", "running", "waiting_input", "canceling", "canceled", "succeeded", "failed"]

# 清理保留口径的"活跃"集合(与旧核心 cleanup_background_jobs_unlocked 一致)。
ACTIVE_STATUSES: frozenset[str] = frozenset({"queued", "running", "waiting_input", "canceling"})
# 取消/删除动作与上传占用检查关心的"进行中"集合(含 canceling)。
ACTIONABLE_STATUSES: frozenset[str] = frozenset({"queued", "running", "canceling"})
# 只有 queued 可被领取; 失败者(非 queued)不能执行处理器。
CLAIMABLE_STATUSES: frozenset[str] = frozenset({"queued"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"canceled", "succeeded", "failed"})
MEDIA_SCAN_RECEIPTS = "media_scan_receipts"
# 提交去重默认匹配的"仍在跑"集合(不含 canceling, 与旧各入队口径一致)。
DEFAULT_DEDUPE_STATUSES: frozenset[str] = frozenset({"queued", "running"})

# 业务谓词: 收到只读任务视图, 表达领域去重规则; 原子性由任务服务保证。
JobPredicate = Callable[[Mapping[str, Any]], bool]


def now_iso() -> str:
    """Timestamp format identical to the legacy core (string sort compatibility)."""
    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def parse_iso_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class JobActor:
    """Acting principal, derived from server-side authentication only."""

    user_id: str
    display_name: str = ""
    is_admin: bool = False

    @classmethod
    def system(cls) -> JobActor:
        return cls(user_id="system", display_name="系统")

    @classmethod
    def from_user(cls, user: Mapping[str, Any], *, auth: Any = None) -> JobActor:
        # auth 对象仅来自服务端注入(兼容裸服务形态); 缺失时回退角色字段,
        # 与旧核心 jobs_payload/job_action_payload 的语义逐字一致。
        is_admin = bool(auth.is_admin(user)) if auth is not None else str(user.get("role") or "") == "admin"
        return cls(
            user_id=str(user.get("id") or ""),
            display_name=str(user.get("username") or ""),
            is_admin=is_admin,
        )


@dataclass(frozen=True, slots=True)
class JobSubmission:
    """One job creation request; "check-then-create" runs atomically in the service."""

    job_type: str
    title: str
    actor: JobActor
    message: str = ""
    # B1 全栈 i18n: 展示键+参数(载荷语言中立, 各端查看时渲染)。
    # title/message 恒为 zh-Hans 规范文本(去重/追番写入/Android 展示依赖)。
    message_key: str = ""
    message_params: Mapping[str, Any] | None = None
    title_key: str = ""
    title_params: Mapping[str, Any] | None = None
    payload: Mapping[str, Any] | None = None
    # 幂等键: 持久化为 action_key; 为空时不落该字段。
    idempotency_key: str = ""
    percent: int = 4
    # 由调用方持有的确定性 id(media-/series-review-/scrape- 前缀); 缺省随机。
    job_id: str | None = None
    # 类型专属的顶层字段(cancelable/mikan_bangumi_id/dedupe_key/queued_at...)。
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DedupePolicy:
    """How an existing job turns this submission into "return existing".

    匹配谓词由业务域表达(按根目录/按字幕组/按磁力哈希...), 但"检查后创建"
    的原子性由任务服务在一次存储事务内完成。
    """

    match: JobPredicate | None = None
    active_statuses: frozenset[str] = DEFAULT_DEDUPE_STATUSES
    # 命中已有活跃任务时是否把清理后的快照落库(订阅/网盘入队会, agent 复用路径不会)。
    persist_on_existing: bool = True
    # 无活跃任务时复用最新终态行(agent_download 周期检查), 重置其终态字段。
    reuse_terminal: bool = False
    reuse_updates: Mapping[str, Any] = field(default_factory=dict)
    reuse_reset_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JobSubmitResult:
    job: dict[str, Any]
    created: bool
    # True = 复用了一张终态卡片重新入队(agent_download)。
    reused: bool = False


@dataclass(frozen=True, slots=True)
class ClaimOutcome:
    """Result of atomically claiming a queued job for execution."""

    ok: bool
    token: str = ""
    job: dict[str, Any] | None = None
    reason: str = ""  # "" | "missing" | "type-mismatch" | "not-queued"


@dataclass(frozen=True, slots=True)
class UpdateOutcome:
    ok: bool
    reason: str = ""  # "" | "missing" | "canceled" | "stale-token"
    job: dict[str, Any] | None = None


# ---- atomic multi-op sync (scrape/series review reconcile) -------------------


@dataclass(frozen=True, slots=True)
class InsertOp:
    """Insert a new job record; required keys: id, type, status, title."""

    fields: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class UpdateOp:
    """Patch one job; expect_status_in keeps the transition CAS-safe."""

    job_id: str
    updates: Mapping[str, Any]
    expect_status_in: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class DeleteOp:
    job_id: str


JobOp = InsertOp | UpdateOp | DeleteOp

# 业务同步器收到声明类型与归属范围的任务副本, 返回期望的操作列表; 服务在一次
# 存储事务里应用全部操作并持久化。业务拿不到可修改的存储字典, 也拿不到锁。
SyncBuilder = Callable[[Mapping[str, Mapping[str, Any]]], list[JobOp]]
