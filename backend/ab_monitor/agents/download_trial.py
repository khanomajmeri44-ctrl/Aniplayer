"""Attribute qB trial activity to a single tagged submission."""
from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..capabilities.agent import AgentDownloadOperations, AgentTrialOperations
from ..capabilities.external import ContextExternalExecution
from ..rules.torrent_deletion import qb_media_path, qb_progress, same_torrent_in

LOG = logging.getLogger("ab_monitor.agent_tools")


@dataclass(frozen=True, slots=True)
class TrialResult:
    verdict: str
    winner: dict[str, Any] | None = None
    may_try_next: bool = True
    exhausted: bool = False


def _task(qb: AgentDownloadOperations, info_hash: str) -> dict[str, Any] | None:
    return next(
        (row for row in qb.torrents() if isinstance(row, dict) and str(row.get("hash") or "").lower() == info_hash),
        None,
    )


def _owns(trial: AgentTrialOperations, row: dict[str, Any], tag: str, path: str) -> bool:
    tags = {value.strip() for value in str(row.get("tags") or "").split(",")}
    return tag in tags and trial.match_save_path(row.get("save_path"), path)


def _alive(row: dict[str, Any], baseline: int | None = None) -> bool:
    if str(row.get("state") or "").lower() in {"metadl", "forcedmetadl", "error", "missingfiles"}:
        return False
    return (
        float(row.get("dlspeed") or 0) > 0
        or (baseline is not None and int(row.get("downloaded") or 0) > baseline)
        or (qb_progress(row) or 0.0) >= 1
    )


def _metadata_only(row: dict[str, Any]) -> bool:
    return (
        str(row.get("state") or "").lower() in {"metadl", "forcedmetadl", "stalleddl"}
        and row.get("content_path") == ""
        and type(row.get("downloaded")) is int
        and row["downloaded"] == 0
        and qb_progress(row) == 0.0
        and float(row.get("dlspeed") or 0) == 0
        and int(row.get("num_complete") or 0) == 0
        and type(row.get("added_on")) is int
        and row["added_on"] > 0
    )


def _clear_tag(trial: AgentTrialOperations, tag: str) -> None:
    try:
        ContextExternalExecution().checkpoint()
        trial.clear_tag(tag)
    except InterruptedError:
        raise
    except Exception:
        LOG.debug("Could not remove qB trial tag", exc_info=True)


def run_download_trial(
    qb: AgentDownloadOperations,
    trial: AgentTrialOperations,
    info_hash: str,
    save_path: str,
    submit: Callable[[str], object],
    *,
    window: float,
    poll: float,
) -> TrialResult:
    execution = ContextExternalExecution()
    execution.checkpoint()
    if _task(qb, info_hash) is not None:
        return TrialResult("相同任务已存在")
    tag = f"aniplayer-trial-{secrets.token_hex(12)}"
    try:
        response = submit(tag)
        if "fail" in str(response or "").strip().lower():
            if _task(qb, info_hash) is not None:
                return TrialResult("相同任务已存在")
            return TrialResult("qB 拒绝了该任务（可能保存路径不可用）")
    except InterruptedError:
        raise
    except Exception:
        LOG.debug("Could not confirm qB trial submission", exc_info=True)
        return TrialResult("qB 提交结果待确认，请在下载页核对", may_try_next=False)

    baseline: int | None = None
    deadline = time.monotonic() + window
    while True:
        execution.checkpoint()
        row = _task(qb, info_hash)
        if row is not None:
            if not _owns(trial, row, tag, save_path):
                path = row.get("save_path")
                if qb_media_path(path) is None or trial.match_save_path(path, save_path):
                    return TrialResult("无法确认任务由本次试种提交，已保留", may_try_next=False)
                return TrialResult("相同任务已出现在其他目录，已保留")
            if baseline is None and type(row.get("downloaded")) is int:
                baseline = row["downloaded"]
            if _alive(row, baseline):
                _clear_tag(trial, tag)
                return TrialResult("可下载", winner=row)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        execution.wait(min(poll, remaining))

    if row is None:
        return TrialResult("qB 暂未列出任务，等待确认", may_try_next=False)
    if not _metadata_only(row):
        _clear_tag(trial, tag)
        return TrialResult("试种超时，已保留现有下载任务及文件", may_try_next=False)

    # qB only accepts a hash on deletion. Recheck the tag, identity and
    # metadata-only state, and use the task-only operation.
    try:
        current = _task(qb, info_hash)
        if (
            current is None
            or same_torrent_in(row, [current]) is None
            or not _owns(trial, current, tag, save_path)
            or not _metadata_only(current)
            or _alive(current)
        ):
            return TrialResult("试种任务已变化，已保留", may_try_next=False)
        execution.checkpoint()
        qb.delete(info_hash, False)
        if _task(qb, info_hash) is not None:
            return TrialResult("qB 尚未确认试种任务移除", may_try_next=False)
    except InterruptedError:
        raise
    except Exception:
        LOG.debug("Could not confirm qB trial cleanup", exc_info=True)
        return TrialResult("qB 尚未确认试种任务移除", may_try_next=False)
    _clear_tag(trial, tag)
    return TrialResult("无做种/连接不上", exhausted=True)
