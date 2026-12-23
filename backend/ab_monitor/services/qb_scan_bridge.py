"""qB 下载活动与媒体根增量扫描的桥: 写入抑制信号 + 完成即扫。

背景(2026-10-18 生产实证): 自动补集让 qB 长期保有几十个 0% 的
forcedDL/queuedDL 任务, 写入与停顿交替。文件变化监听器把每个「安定的
停顿窗」误判成落盘完成, 每 3-8 分钟触发一次增量扫描——扫描只看到
半成品文件(任务页视频计数在 1475/1476/1477 间抖动), 纯噪声且挤占
扫描车道。

两件事:
- ACTIVE_DOWNLOAD_STATES / active_writer_roots(): 仍有下载侧任务的根
  集合(qB save_path 前缀 → root.downloader_path 映射)。监听器注入为
  active_writers 据此静默且不前移基线; 下载全部停下/完成后, 变更仍以
  「安定异于基线」照常触发。
- CompletionScanTracker: 周期任务。对比上轮快照, 新进入完成态的任务按
  save_path 映射到媒体根并触发增量扫描——文件在完成瞬间才是完整的,
  比监听器事后补拍更准确, 也补上了「抑制期间完成任务」的入口。
  首轮同时检查 qB 完成时间, 只为可能漏扫的媒体根补提交。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath
from typing import Any

from ..rules.torrent_deletion import qb_media_path
from .qb_video_completion import VideoCompletionTracker

LOG = logging.getLogger("ab_monitor.qb_scan_bridge")

# qB WebAPI 状态串(小写比较)。pausedDL 是休眠不写入: 不抑制, 否则一个
# 暂停任务会让该根的手动放文件也被静默。
ACTIVE_DOWNLOAD_STATES = frozenset({
    "downloading", "stalledDL", "metadl", "forcedDL", "forcedMetaDL",
    "checkingDL", "checkingResumeData", "queuedDL", "allocating", "moving",
})
# 完成态(按 qB 实测: pausedUP/forcedUP/stalledUP/queuedUP/uploading; 新版
# qB 还有 stoppedUP)。仅用于「新进入完成态」的差异检测。
COMPLETED_STATES = frozenset({
    "pausedUP", "stalledUP", "queuedUP", "forcedUP", "uploading", "stoppedUP",
})


def _lowered(states: frozenset[str]) -> frozenset[str]:
    return frozenset(state.lower() for state in states)


_ACTIVE_LOWER = _lowered(ACTIVE_DOWNLOAD_STATES)
_COMPLETED_LOWER = _lowered(COMPLETED_STATES)


def _matching_roots(directory: PurePosixPath, roots: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for root in roots:
        base = qb_media_path(root.get("downloader_path"))
        if base is not None and directory.is_relative_to(base):
            yield root


def active_writer_roots(torrents: list[dict[str, Any]], roots: list[dict[str, Any]]) -> set[int]:
    """仍有下载侧任务在写的媒体根 id 集合(供监听器静默)。"""
    writers: set[int] = set()
    for torrent in torrents or []:
        if str(torrent.get("state") or "").lower() not in _ACTIVE_LOWER:
            continue
        directory = qb_media_path(torrent.get("save_path"))
        if directory is not None:
            writers.update(int(root["id"]) for root in _matching_roots(directory, roots) if root.get("id"))
    return writers


class CompletionScanTracker:
    """检测新完成的 qB 任务并按根触发增量扫描。

    list_torrents/list_roots/enqueue_scan 全部注入; run_once 自带节流。
    首次运行补扫可能在停机期间完成的任务。仍在传输的任务另按文件检测。
    完成事件仅在扫描入队成功后确认。
    """

    def __init__(
        self,
        list_torrents: Callable[[], list[dict[str, Any]]],
        list_roots: Callable[[], list[dict[str, Any]]],
        enqueue_scan: Callable[[list[int]], Any],
        *,
        clock: Callable[[], float] | None = None,
        min_interval_seconds: float = 60.0,
        list_files: Callable[[str], list[dict[str, Any]]] | None = None,
        enqueue_scoped: Callable[[list[int], dict[str, list[str]]], Any] | None = None,
    ) -> None:
        self._list_torrents = list_torrents
        self._list_roots = list_roots
        self._enqueue_scan = enqueue_scan
        self._enqueue_scoped = enqueue_scoped
        import time as _time

        self._clock = clock or _time.monotonic
        self._min_interval = min_interval_seconds
        self._last_run = float("-inf")
        self._completed: dict[str, tuple[PurePosixPath, int | None]] | None = None
        self._videos = VideoCompletionTracker(list_files) if list_files is not None else None

    def run_once(self) -> dict[str, Any]:
        now = float(self._clock())
        if now - self._last_run < self._min_interval:
            return {"status": "throttled"}
        self._last_run = now
        try:
            torrents = list(self._list_torrents() or [])
        except Exception as exc:
            # qB 不可达不能拖垮维护车道; 下轮重新对比。
            return {"status": "qb_unavailable", "error": f"{type(exc).__name__}: {exc}"}
        completed_now: dict[str, tuple[PurePosixPath, int | None]] = {}
        content_paths: dict[str, PurePosixPath] = {}
        completion_times: dict[str, int] = {}
        previous = self._completed
        for torrent in torrents:
            if str(torrent.get("state") or "").lower() not in _COMPLETED_LOWER:
                continue
            info_hash = str(torrent.get("hash") or "").lower()
            save_path = qb_media_path(torrent.get("save_path"))
            added_on = torrent.get("added_on")
            if info_hash and save_path is not None:
                completed_now[info_hash] = (save_path, added_on if type(added_on) is int and added_on > 0 else None)
                content = qb_media_path(torrent.get("content_path"))
                if content and content.is_relative_to(save_path):
                    content_paths[info_hash] = content
                finished_at = torrent.get("completion_on")
                if previous is None and type(finished_at) is int and finished_at > 0:
                    completion_times[info_hash] = finished_at
        # A move or remove/readd can finish between inventory polls.
        candidates = sorted(completion_times) if previous is None else [
            key for key in sorted(completed_now) if completed_now[key] != previous.get(key)
        ]
        partial_candidates = self._videos.candidates(torrents) if self._videos is not None else []
        if not candidates and not partial_candidates:
            self._completed = completed_now
            return {"status": "seeded" if previous is None else "ok",
                    "completed": len(completed_now), "newly": 0, "enqueued_roots": []}
        try:
            roots = list(self._list_roots() or [])
        except Exception as exc:
            LOG.exception("qb completion scan failed to list roots")
            return {"status": "roots_unavailable", "error": f"{type(exc).__name__}: {exc}"}
        enqueued: dict[int, None] = {}
        newly = 0
        locations: list[str] = []
        moved = False
        for info_hash in candidates:
            current_path, _ = completed_now[info_hash]
            previous_path, _ = (previous or {}).get(info_hash, completed_now[info_hash])
            paths = (current_path,) if previous_path == current_path else (previous_path, current_path)
            matching = [root for path in paths for root in _matching_roots(path, roots) if root.get("id")]
            if previous is None:
                # qB timestamps have second precision, unlike the root's scan timestamp.
                matching = [root for root in matching
                            if completion_times[info_hash] + 1 > (root.get("last_scan_at") or 0)]
            if previous is not None or matching:
                newly += 1
            if matching:
                locations.append(str(content_paths.get(info_hash, current_path)))
                moved = moved or current_path != previous_path
            enqueued.update(dict.fromkeys(int(root["id"]) for root in matching))
        if self._videos is not None:
            root_paths = [(int(root["id"]), base) for root in roots if root.get("id")
                          and (base := qb_media_path(root.get("downloader_path"))) is not None]
            updates, file_roots, finalized_videos = self._videos.observe(partial_candidates, root_paths)
            locations.extend(str(p.parent) for p in self._videos.new_paths(updates))
            enqueued.update(file_roots)
            newly += finalized_videos
        else:
            updates = {}
        if enqueued:
            # Pending scans coalesce by root. A running scan is followed by another pass.
            from ..catalog.scan_delta import scope_for_paths
            scopes = scope_for_paths(roots, locations, "downloader_path") if not moved else {}
            if scopes and self._enqueue_scoped:
                self._enqueue_scoped(list(enqueued), scopes)
            else:
                self._enqueue_scan(list(enqueued))
            LOG.info("qb completions detected, incremental scan enqueued roots=%s newly=%s", list(enqueued), newly)
        self._completed = completed_now
        if self._videos is not None:
            self._videos.acknowledge(updates)
        return {"status": "seeded" if previous is None and not newly else "ok",
                "completed": len(completed_now), "newly": newly, "enqueued_roots": list(enqueued)}
