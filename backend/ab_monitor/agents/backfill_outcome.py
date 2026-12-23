"""Completion state for hidden missing-episode agent runs.

A backfill run only counts as successful when the episode was actually
submitted.  The autonomous loop always returns a recommendation-shaped
result, so finishing with zero items used to turn the task green even though
nothing was downloaded (production 2026-10-31, episode 4.0).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

LOG = logging.getLogger("ab_monitor.backfill")


def _clean_text(value: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _resource_count(result: Mapping[str, Any]) -> int:
    rows = result.get("resources")
    return sum(1 for row in rows if isinstance(row, dict)) if isinstance(rows, list) else 0


def build_backfill_failure_detail(
    detail: Mapping[str, Any], result: Mapping[str, Any], item_count: int
) -> tuple[dict[str, Any], int]:
    """Return (updated task detail, network-resource count).

    The agent stage is replaced with the real outcome and a manual stage is
    kept so the task can remain actionable instead of pretending completion.
    """
    updated = dict(detail)
    stages = [
        dict(stage)
        for stage in updated.get("stages") or []
        if isinstance(stage, dict) and stage.get("key") not in {"agent", "manual"}
    ]
    resources = _resource_count(result)
    if resources:
        agent_stage = {
            "key": "agent",
            "label": "小寻检索",
            "status": "success",
            "detail": f"找到 {resources} 个网络候选，但未能自动提交下载",
        }
    else:
        agent_stage = {
            "key": "agent",
            "label": "小寻检索",
            "status": "failed",
            "detail": "没有找到这一集可自动提交的资源",
        }
    stages.extend(
        [
            agent_stage,
            {
                "key": "manual",
                "label": "等待处理",
                "status": "pending",
                "detail": "可到详情页更换字幕组或上传本地文件；系统会在冷却后自动重试",
            },
        ]
    )
    updated["stages"] = stages
    updated["reason_text"] = (
        "小寻找到网络候选，但需要人工确认后才能提交"
        if resources
        else "当前订阅与 Mikan 其他字幕组都没有找到这一集，系统会继续自动重试"
    )
    updated["agent_outcome"] = {
        "items": int(item_count),
        "resources": resources,
        "answer": _clean_text(result.get("answer"), 300),
    }
    return updated, resources


def complete_backfill_failure(
    execution: Any,
    job_id: str,
    *,
    token: str,
    detail: Mapping[str, Any],
    result: Mapping[str, Any],
    item_count: int,
) -> None:
    """Fail the task when the hidden agent run downloaded nothing."""
    updated, resources = build_backfill_failure_detail(detail, result, item_count)
    if resources:
        error = "网络候选未自动提交"
        message = (
            f"小寻找到 {resources} 个网络候选，但未能自动提交；系统会在约 6 小时后重试，"
            "也可到详情页手动处理。"
        )
    else:
        error = "未找到可自动提交的缺集资源"
        message = (
            "小寻没有找到这一集可自动下载的资源；系统会在约 6 小时后重试，"
            "也可到详情页更换字幕组或上传本地文件。"
        )
    LOG.info(
        "agent backfill finished without download job=%s resources=%s items=%s",
        job_id,
        resources,
        item_count,
    )
    execution.fail(
        job_id,
        token=token,
        error=error,
        message=message,
        extra={"backfill": updated},
    )
