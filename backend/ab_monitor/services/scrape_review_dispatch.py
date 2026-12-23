"""刮削确认的 agent 自动处理调度: 扫描产生的低置信度确认卡交给小寻。

分流规则(用户指定): waiting_input 的 scrape_review 卡不再只能人工点「处理」,
worker 周期把新出现的确认项交给小寻(agent run), 由它用 list_scrape_reviews /
resolve_scrape_review 逐个核对——AI 画面识别说明与候选明显吻合才采纳,
不确定的如实保留待人工, 不强行确认。

后台核对正常结束后, 仅对确实出现在工具回复里的条目应用 7 天冷却。
设置 agent_auto_scrape_review=false 可整体停用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..rules.review_titles import scrape_review_display_title

LOG = logging.getLogger("ab_monitor.scrape_review_dispatch")

NAMESPACE = "scrape_review_agent"
ATTEMPT_TTL_SECONDS = 7 * 24 * 3600
DISPATCH_BATCH = 8
DISPATCH_RETRY_SECONDS = 15 * 60  # Worker dispatch interval.
SCRAPE_REVIEW_AGENT_WINDOW = 30
SCRAPE_REVIEW_TOOLS = frozenset({
    "list_scrape_reviews", "resolve_scrape_review", "search_bangumi",
    "get_bangumi_subject", "browse_media_files", "update_plan",
})


@dataclass(slots=True)
class ScrapeReviewRun:
    item_ids: frozenset[int]
    presented: set[int] = field(default_factory=set)

    @classmethod
    def from_job_detail(cls, detail: Any) -> ScrapeReviewRun | None:
        if detail is None:
            return None
        ids = detail.get("item_ids") if isinstance(detail, dict) else None
        return cls(frozenset(
            item_id for item_id in (ids if isinstance(ids, list) else [])
            if type(item_id) is int and item_id > 0
        ))

    def finish(self, runtime: Any) -> None:
        for item_id in self.presented:
            _mark_attempted(runtime, item_id, time.time)


def record_scrape_tool_result(name: str, content: str, seen: dict[str, set[int]],
                              run: ScrapeReviewRun | None) -> None:
    """Record evidence from the serialized tool reply, after result trimming."""
    is_search = name == "search_bangumi"
    if not is_search and (name != "list_scrape_reviews" or run is None):
        return
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return
    if not isinstance(payload, dict) or not payload.get("ok"):
        return
    rows = payload.get("results")
    if not isinstance(rows, list):
        return
    if is_search:
        seen.setdefault("bangumi_search", set()).update(
            row["bangumi_subject_id"] for row in rows
            if isinstance(row, dict) and type(row.get("bangumi_subject_id")) is int and row["bangumi_subject_id"] > 0
        )
    elif run is not None:
        run.presented.update(
            row["item_id"] for row in rows
            if isinstance(row, dict) and type(row.get("item_id")) is int and row["item_id"] in run.item_ids
        )


def _service_settings(runtime: Any) -> dict[str, Any]:
    try:
        data = runtime.configuration.private_payload()
    except Exception:
        return {}
    services = data.get("services")
    return services if isinstance(services, dict) else {}


def _attempted(runtime: Any, item_id: int) -> bool:
    try:
        entry = runtime.cache.get(NAMESPACE, f"attempted:{item_id}", ATTEMPT_TTL_SECONDS)
    except Exception:
        return False
    return isinstance(entry, dict) and bool(entry)


def prioritize_unattempted(runtime: Any, groups: list[dict[str, Any]],
                           limit: int = SCRAPE_REVIEW_AGENT_WINDOW) -> list[dict[str, Any]]:
    """让交互会话优先看到尚未核对的待确认项。"""

    def _not_attempted(group: dict[str, Any]) -> int:
        return int(_attempted(runtime, group["item"]["id"]))

    ordered = sorted(groups, key=_not_attempted)
    return ordered[: max(1, limit)]


def _mark_attempted(runtime: Any, item_id: int, clock: Callable[[], float]) -> None:
    try:
        runtime.cache.set(NAMESPACE, f"attempted:{item_id}", {"at": int(clock())})
    except Exception:
        LOG.debug("scrape review attempted mark failed item=%s", item_id, exc_info=True)


def _admin_owner(runtime: Any) -> dict[str, Any] | None:
    try:
        users = runtime.web_auth.list_users() or []
    except Exception:
        return None
    for user in users:
        if isinstance(user, dict) and str(user.get("role") or "") == "admin" and user.get("enabled", True):
            return user
    return None


def dispatch_pending(runtime: Any, *, enqueue_agent: Callable[..., Any],
                     clock: Callable[[], float] = time.time) -> dict[str, Any]:
    """扫描出新的待确认刮削项时, 以管理员身份发起一次隐藏的小寻处理 run。"""
    settings = _service_settings(runtime)
    if not bool(settings.get("agent_auto_scrape_review", True)):
        return {"status": "disabled"}
    media_library = getattr(runtime, "media_library", None)
    if media_library is None:
        return {"status": "unavailable"}
    try:
        reviews = media_library.repository.list_reviews()
    except Exception:
        LOG.exception("scrape review dispatch: list_reviews failed")
        return {"status": "error"}
    fresh = [group for group in reviews if not _attempted(runtime, group["item"]["id"])]
    if not fresh:
        return {"status": "idle", "pending": len(reviews)}
    fresh = fresh[:DISPATCH_BATCH]
    owner = _admin_owner(runtime)
    if owner is None:
        return {"status": "no_admin", "pending": len(fresh)}
    titles = [scrape_review_display_title(group.get("item") or {}) for group in fresh]
    query = (
        f"媒体库扫描产生了 {len(fresh)} 个待确认刮削项（置信度不足或自动匹配失败），请你逐个核对处理："
        "用 list_scrape_reviews 查看每项的候选列表与画面识别说明，"
        "AI 说明与候选标题/年份明显吻合的才用 resolve_scrape_review 采纳；"
        "没有候选的条目（自动匹配失败）可先用 search_bangumi 核实作品，"
        "确认无误后用 resolve_scrape_review 带 provider/provider_id 按来源 ID 绑定；"
        "没有把握的不要强行确认或绑定，保留待人工。完成后汇报采纳与保留的数量。"
        f"本批处理：{'、'.join(titles)}。"
    )
    item_ids = sorted(group["item"]["id"] for group in fresh)
    batch_key = hashlib.sha256(",".join(str(value) for value in item_ids).encode()).hexdigest()[:16]
    # Do not reuse a failed or uninspected run forever.
    retry_window = int(clock() // DISPATCH_RETRY_SECONDS)
    try:
        outcome = enqueue_agent(
            dict(owner),
            query,
            hidden=True,
            action_key=f"scrape-review:{batch_key}:{retry_window}",
            job_title=f"刮削确认：小寻自动核对 {len(fresh)} 项",
            job_message="媒体库扫描产生的待确认刮削项已交给小寻后台核对；进度只显示在任务列表。",
            job_extra={"scrape_review": {"count": len(fresh), "item_ids": item_ids}},
        )
    except Exception as exc:
        LOG.info("scrape review dispatch enqueue failed: %s", exc)
        return {"status": "enqueue_failed", "pending": len(fresh)}
    if isinstance(outcome, dict) and outcome.get("existing"):
        return {"status": "already_dispatched", "pending": len(fresh)}
    LOG.info("scrape review dispatched to agent items=%s", len(fresh))
    return {"status": "dispatched", "dispatched": len(fresh), "items": titles}
