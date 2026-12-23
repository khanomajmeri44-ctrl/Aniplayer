"""Live per-episode qB progress and download stage.

The catalog snapshot is rebuilt in the background. Right after a source
switch the old snapshot can still say "missing" while qB already holds the
replacement task (often in ``checkingResumeData``). The detail/player status
endpoint merges live qB tasks here so the client can show the replacement
immediately instead of waiting for the next snapshot publication.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..rules.episodes import (
    extract_episode_number,
    extract_special_episode_number,
    is_collection_title,
    same_episode_number,
)
from ..rules.sources import qb_media_is_processing_or_failed, qb_transfer_percent
from ..rules.torrent_deletion import qb_media_path
from ..services.fansub_forecast import task_fansub_group

# Keep in sync with catalog.projection.ACTIVE_QB_STATES: qB's preparation
# states must count as an in-progress download, not as a missing episode.
ACTIVE_STATES = frozenset({
    "downloading",
    "forcedDL",
    "stalledDL",
    "metaDL",
    "forcedMetaDL",
    "queuedDL",
    "checkingDL",
    "checkingUP",
    "checkingResumeData",
    "allocating",
    "moving",
})
FAILED_STATES = frozenset({"error", "missingfiles"})
_STAGE_BY_STATE = {
    "metaDL": ("metadata", "正在获取种子元数据"),
    "forcedMetaDL": ("metadata", "正在获取种子元数据"),
    "checkingResumeData": ("preparing", "qB 正在准备任务（校验断点）"),
    "checkingDL": ("checking", "qB 正在校验已有文件"),
    "checkingUP": ("checking", "qB 正在校验已有文件"),
    "queuedDL": ("queued", "排队等待下载"),
    "stalledDL": ("stalled", "等待可用种子"),
    "allocating": ("allocating", "正在分配磁盘空间"),
    "moving": ("moving", "正在整理文件"),
    "downloading": ("downloading", "下载中"),
    "forcedDL": ("downloading", "下载中"),
    "pausedDL": ("paused", "已暂停"),
    "stoppedDL": ("paused", "已暂停"),
    "missingFiles": ("error", "qB 未找到文件"),
    "error": ("error", "qB 任务异常"),
}
_STAGE_LOWER = {state.lower(): value for state, value in _STAGE_BY_STATE.items()}
_STAGE_PRIORITY = {
    "downloading": 9,
    "checking": 8,
    "preparing": 7,
    "metadata": 6,
    "moving": 5,
    "allocating": 5,
    "queued": 4,
    "stalled": 3,
    "paused": 2,
    "error": 1,
}
_TASK_FIELDS = (
    "hash",
    "name",
    "state",
    "progress",
    "size",
    "completed",
    "dlspeed",
    "num_seeds",
    "num_leechs",
    "priority",
    # save_path/content_path 不回传: 该端点对全部 monitor.view 用户开放,
    # 落盘绝对路径属服务器拓扑(安全审查 2026-11-05 P2)。Web/安卓消费面
    # 只用 hash/name/state/progress/size/dlspeed 等展示字段。
)

ProgressAggregate = Callable[[list[dict[str, Any]]], dict[str, Any]]


def task_state(task: dict[str, Any]) -> str:
    return str(task.get("state") or "")


def task_progress(task: dict[str, Any]) -> float:
    try:
        return max(0.0, min(1.0, float(task.get("progress") or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def is_active_task(task: dict[str, Any]) -> bool:
    return task_state(task) in ACTIVE_STATES or 0 < task_progress(task) < 0.999


def stage_for_state(state: Any) -> tuple[str, str]:
    raw = str(state or "")
    return _STAGE_BY_STATE.get(raw) or _STAGE_LOWER.get(raw.lower(), ("", ""))


def compact_task(task: dict[str, Any]) -> dict[str, Any]:
    return {field: task.get(field) for field in _TASK_FIELDS}


def _episode_number(task: dict[str, Any], *, sp_target: bool = False) -> float | None:
    extractor = extract_special_episode_number if sp_target else extract_episode_number
    for field in ("name", "content_path"):
        number = extractor(str(task.get(field) or ""))
        if number is not None:
            return float(number)
    return None


def _is_sp_task(task: dict[str, Any]) -> bool:
    return any(
        extract_special_episode_number(str(task.get(field) or "")) is not None
        for field in ("name", "content_path")
    )


def live_episode_tasks(
    torrents: list[dict[str, Any]],
    save_path: Any,
    episode: Any,
    *,
    episode_kind: str = "tv",
    save_path_matches: Callable[[Any, Any], bool] | None = None,
) -> list[dict[str, Any]]:
    """Return live qB tasks for one episode under the subscription save path.

    Mirrors the projection's TV/SP isolation: TV rows never match SP/OVA
    names, SP rows only match special names, and whole-season collections are
    not bound to a single episode.
    """
    target = qb_media_path(save_path)
    if target is None:
        return []
    sp_target = str(episode_kind or "tv").lower() == "sp"
    matched: list[dict[str, Any]] = []
    for task in torrents or []:
        if not isinstance(task, dict):
            continue
        if save_path_matches is not None:
            if not save_path_matches(task.get("save_path"), save_path):
                continue
        elif qb_media_path(task.get("save_path")) != target:
            continue
        special = _is_sp_task(task)
        if special != sp_target:
            continue
        if not sp_target and is_collection_title(str(task.get("name") or "")):
            continue
        number = _episode_number(task, sp_target=sp_target)
        if number is None or not same_episode_number(number, episode):
            continue
        matched.append(task)
    return matched


def merge_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate observations and prefer per-file progress for a torrent."""
    detailed_hashes = {str(task.get("hash") or "").lower() for task in tasks if task.get("file_index") is not None}
    merged: dict[tuple[str, Any], dict[str, Any]] = {}
    for task in tasks:
        digest = str(task.get("hash") or "").lower()
        index = task.get("file_index")
        if digest and (index is not None or digest not in detailed_hashes):
            key = (digest, index)
            merged[key] = {**merged.get(key, {}), **task}
    return list(merged.values())


def _zero_progress() -> dict[str, Any]:
    return {
        "ratio": 0.0,
        "percent": 0.0,
        "total_size": 0,
        "completed_size": 0,
        "download_speed": 0,
        "eta_seconds": None,
        "label": "",
    }


def _row_progress(row: dict[str, Any]) -> dict[str, Any]:
    value = row.get("progress")
    if isinstance(value, dict):
        return {**_zero_progress(), **value}
    if isinstance(value, (int, float)):
        ratio = max(0.0, min(1.0, float(value)))
        return {**_zero_progress(), "ratio": ratio, "percent": qb_transfer_percent(ratio)}
    return _zero_progress()


def _representative(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not tasks:
        return None
    return max(
        tasks,
        key=lambda task: (
            _STAGE_PRIORITY.get(stage_for_state(task_state(task))[0], 0),
            task_progress(task),
        ),
    )


def assemble_status(
    episode_row: dict[str, Any],
    tasks: list[dict[str, Any]],
    aggregate: ProgressAggregate,
    *,
    has_live: bool = False,
) -> dict[str, Any]:
    """Build the status payload from snapshot row + merged live qB tasks."""
    clean_tasks = [dict(task) for task in tasks if isinstance(task, dict)]
    snapshot_status = str(episode_row.get("status") or "unknown")
    playable = bool(episode_row.get("playable"))
    finished_transfers = [task for task in clean_tasks if task_progress(task) >= 1.0]
    completed = [task for task in finished_transfers if not qb_media_is_processing_or_failed(task_state(task))]
    active = [task for task in clean_tasks if is_active_task(task)]
    processing = [task for task in finished_transfers if qb_media_is_processing_or_failed(task_state(task))]
    display_tasks = completed or processing or active or clean_tasks
    progress = aggregate(display_tasks) if display_tasks else _row_progress({} if has_live else episode_row)
    speed_available = not any(task.get("_shared_speed") for task in display_tasks)
    if not speed_available:
        progress["eta_seconds"] = None
    primary = _representative(display_tasks)
    stage, stage_label = stage_for_state(task_state(primary)) if primary else ("", "")
    if playable:
        status = "complete"
        stage, stage_label = "complete", "可播放"
    elif has_live and not clean_tasks:
        # qB confirmed that every matching video is skipped.
        status = "upcoming" if snapshot_status == "upcoming" else "missing"
    elif completed or (snapshot_status == "complete" and episode_row.get("playable") is False and not clean_tasks):
        status = "complete"
        stage, stage_label = "awaiting_media", "等待确认可播放文件"
    elif active or processing:
        status = "downloading"
    else:
        status = snapshot_status
    if stage == "" and clean_tasks and all(
        task_state(task).lower() in FAILED_STATES for task in clean_tasks
    ):
        stage, stage_label = "error", "qB 任务异常"
    primary_hash = (primary or {}).get("hash") or episode_row.get("primary_qb_hash")
    return {
        "status": status,
        "playable": playable,
        "progress": progress,
        "speed_available": speed_available,
        "fansub_group": task_fansub_group(primary) if primary else "",
        "stage": stage,
        "stage_label": stage_label,
        "qb_state": (task_state(primary) or None) if primary else None,
        "primary_qb_hash": primary_hash,
        "qb_tasks": [compact_task(task) for task in clean_tasks[:8]],
        "can_retry_download": bool(episode_row.get("can_retry_download")),
        "retry_source_url": episode_row.get("retry_source_url"),
        "retry_source_hash": episode_row.get("retry_source_hash"),
        "retry_torrent_id": episode_row.get("retry_torrent_id"),
        "torrent_links": episode_row.get("torrent_links") or [],
        "source": "live" if has_live else "snapshot",
    }
