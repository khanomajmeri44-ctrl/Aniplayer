"""Short-lived qB/job/media snapshots shared by agent tools and answer delivery.

The agent reads the same server state several times per turn (tool call, proposal
annotation, answer note, media playability).  Collecting each source once into a
small TTL snapshot keeps those reads consistent and removes repeated qB/job/SQL
round-trips without exposing stale data for more than a few seconds.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

from ..jobs import JobActor
from .recommendations import positive_id

LOG = logging.getLogger("ab_monitor.agent_state")

DOWNLOAD_SNAPSHOT_TTL_SECONDS = 5.0
MEDIA_INDEX_TTL_SECONDS = 10.0

# qB 任务状态与后台任务状态的用户可读提示(标注与答案补充共用)。
DOWNLOAD_STATE_HINTS = {
    "downloading": "下载中",
    "metaDL": "获取元数据",
    "stalledDL": "无速度",
    "pausedDL": "已暂停",
    "queuedDL": "排队中",
    "uploading": "做种中",
    "stalledUP": "做种中",
    "queuedUP": "做种排队",
    "checkingDL": "校验中",
    "checkingUP": "校验中",
    "error": "出错",
    "missingFiles": "文件缺失",
    "pausedUP": "已下载完成",
    "stoppedUP": "已下载完成",
    "forcedUP": "已下载完成(做种中)",
    "queued": "排队中",
    "running": "进行中",
    "canceling": "取消中",
    "succeeded": "已完成",
    "completed": "已完成",
    "failed": "失败",
    "waiting_input": "等待资源",
}


def clean_text(value: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def format_speed(bytes_per_second: float) -> str:
    if bytes_per_second <= 0:
        return ""
    kb = bytes_per_second / 1024
    if kb >= 1024:
        return f"{kb / 1024:.1f} MB/s"
    return f"{kb:.0f} KB/s"


def strip_magnet_trackers(value: str) -> str:
    """Strip tracker/peer parameters from a magnet link, keeping xt/dn only.

    qB 返回的 magnet_uri 常带 tracker URL, 私有站 tracker 里含个人 passkey;
    非管理员的「正在下载」视图只需 infohash 与名称用于标识任务。
    """
    prefix = "magnet:?"
    if not value.startswith(prefix):
        return ""
    kept = [part for part in value[len(prefix) :].split("&") if part.split("=", 1)[0] in {"xt", "dn"}]
    return f"{prefix}{'&'.join(kept)}" if kept else ""


def download_note(row: dict[str, Any]) -> str:
    state = str(row.get("state") or "")
    state_hint = DOWNLOAD_STATE_HINTS.get(state, state)
    prefix = "qB" if str(row.get("source") or "") == "qb" else "后台任务"
    bits = [f"{prefix}任务{state_hint} {row.get('progress')}%"]
    speed = str(row.get("speed") or "")
    if speed:
        bits.append(speed)
    return "，".join(bits)


class AgentStateSnapshots:
    """Thread-safe short-TTL views over downloads, jobs and the media library."""

    def __init__(self, runtime: Any, jobs: Callable[[], Any]) -> None:
        self.runtime = runtime
        self._jobs = jobs
        self._lock = threading.Lock()
        self._torrent_rows: dict[bool, tuple[float, list[dict[str, Any]], bool]] = {}
        self._job_rows: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}
        self._media_index: tuple[float, dict[int, list[dict[str, Any]]]] | None = None

    def invalidate_downloads(self) -> None:
        with self._lock:
            self._torrent_rows.clear()
            self._job_rows.clear()

    def _collect_torrent_rows(self, is_admin: bool) -> tuple[list[dict[str, Any]], bool]:
        try:
            torrents = self.runtime.downloads.qb.torrents() or []
        except Exception as exc:
            LOG.info("agent active downloads qb unavailable type=%s", type(exc).__name__)
            return [], False
        rows: list[dict[str, Any]] = []
        for torrent in torrents:
            if not isinstance(torrent, dict):
                continue
            state = str(torrent.get("state") or "")
            try:
                progress = round(float(torrent.get("progress") or 0) * 100, 1)
                dlspeed_kb = round(float(torrent.get("dlspeed") or 0) / 1024, 1)
            except (TypeError, ValueError):
                continue
            name = clean_text(torrent.get("name"), 160)
            if not name:
                continue
            # 当前任务对应的磁力链接: 优先用 qB 自带的 magnet_uri(含 tracker),
            # 过长时退回 infohash+名称自造的短磁力(同一任务的合法标识)。
            raw_magnet = str(torrent.get("magnet_uri") or "").strip()
            infohash = str(torrent.get("hash") or "").strip().lower()
            if not raw_magnet or len(raw_magnet) > 600:
                raw_magnet = (
                    f"magnet:?xt=urn:btih:{infohash}&dn={urllib.parse.quote(name)}"
                    if infohash
                    else ""
                )
            rows.append(
                {
                    "title": name,
                    "source": "qb",
                    "state": state,
                    "progress": progress,
                    "dlspeed_kb": dlspeed_kb,
                    "speed": format_speed(dlspeed_kb * 1024),
                    "hash": infohash,
                    "magnet": raw_magnet if is_admin else strip_magnet_trackers(raw_magnet),
                }
            )
        return rows, True

    def torrent_rows(self, is_admin: bool = False) -> tuple[list[dict[str, Any]], bool]:
        now = time.monotonic()
        with self._lock:
            cached = self._torrent_rows.get(bool(is_admin))
            if cached is not None and now - cached[0] <= DOWNLOAD_SNAPSHOT_TTL_SECONDS:
                return [dict(row) for row in cached[1]], cached[2]
        rows, ok = self._collect_torrent_rows(bool(is_admin))
        with self._lock:
            self._torrent_rows[bool(is_admin)] = (now, rows, ok)
        return [dict(row) for row in rows], ok

    def _collect_job_rows(self, owner_id: str, is_admin: bool) -> list[dict[str, Any]]:
        try:
            jobs = self._jobs()
            payload = jobs.queries.list_for_user(JobActor(user_id=str(owner_id or ""), is_admin=bool(is_admin)))
        except Exception as exc:
            LOG.info("agent active downloads jobs unavailable type=%s", type(exc).__name__)
            return []
        rows: list[dict[str, Any]] = []
        for job in payload.get("jobs") or []:
            if not isinstance(job, dict):
                continue
            # 网盘取回的两个通道(分享链接转存 quark_fetch / 网盘目录直取
            # quark_netdisk_fetch)与 PikPak 取回同属「后台下载实况」:
            # 漏掉会让 list_active_downloads 看不到取回中的任务, 答案与
            # 下载标注都失真, 还可能对同一作品再生成重复下载提案。
            if str(job.get("type") or "") not in {
                "agent_download",
                "subscribe",
                "quark_fetch",
                "quark_netdisk_fetch",
                "pikpak_retrieve",
            }:
                continue
            status = str(job.get("status") or "")
            if status == "canceled":
                continue
            rows.append(
                {
                    "title": clean_text(job.get("title"), 160),
                    "source": clean_text(job.get("type"), 40),
                    "state": status,
                    "progress": max(0, min(100, int(job.get("percent") or 0))),
                    "dlspeed_kb": 0.0,
                    "speed": "",
                }
            )
        return rows

    def job_rows(self, owner_id: str = "", is_admin: bool = False) -> list[dict[str, Any]]:
        key = (str(owner_id or ""), bool(is_admin))
        now = time.monotonic()
        with self._lock:
            cached = self._job_rows.get(key)
            if cached is not None and now - cached[0] <= DOWNLOAD_SNAPSHOT_TTL_SECONDS:
                return [dict(row) for row in cached[1]]
        rows = self._collect_job_rows(owner_id, is_admin)
        with self._lock:
            self._job_rows[key] = (now, rows)
        return [dict(row) for row in rows]

    def active_download_rows(self, owner_id: str = "", is_admin: bool = False) -> list[dict[str, Any]]:
        rows = sorted(
            self.torrent_rows(is_admin=is_admin)[0],
            key=lambda row: (float(row.get("dlspeed_kb") or 0), float(row.get("progress") or 0)),
            reverse=True,
        )[:18]
        return [*rows, *self.job_rows(owner_id, is_admin)[:8]]

    def download_overview(self, owner_id: str = "", is_admin: bool = False, limit: int = 8) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit or 8), 12))
        torrents, qb_ok = self.torrent_rows(bool(is_admin))
        jobs = self.job_rows(owner_id, is_admin)
        compact = [
            {
                "title": row.get("title"),
                "source": "qb",
                "state": row.get("state"),
                "progress": row.get("progress"),
                "speed": row.get("speed"),
            }
            for row in sorted(
                torrents,
                key=lambda row: (float(row.get("dlspeed_kb") or 0), float(row.get("progress") or 0)),
                reverse=True,
            )[:safe_limit]
        ]
        compact.extend(
            {
                "title": row.get("title"),
                "source": row.get("source"),
                "state": row.get("state"),
                "progress": row.get("progress"),
                "speed": row.get("speed"),
            }
            for row in jobs[:safe_limit]
        )
        return {"qb_ok": qb_ok, "tracked": len(torrents) + len(jobs), "items": compact}

    def media_items_by_subject(self) -> dict[int, list[dict[str, Any]]]:
        now = time.monotonic()
        with self._lock:
            if self._media_index is not None and now - self._media_index[0] <= MEDIA_INDEX_TTL_SECONDS:
                return self._media_index[1]
        library = getattr(self.runtime, "media_library", None)
        repository = getattr(library, "repository", None)
        if repository is None:
            return {}
        try:
            rows = repository.list_items(available_only=True, include_path=False)
        except Exception as exc:
            LOG.info("agent media library index unavailable type=%s", type(exc).__name__)
            return {}
        index: dict[int, list[dict[str, Any]]] = {}
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            subject_id = positive_id(row.get("bangumi_subject_id"))
            if subject_id:
                index.setdefault(subject_id, []).append(row)
        with self._lock:
            self._media_index = (now, index)
        return index

    def files_for_media_items(self, media_items: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
        repository = getattr(getattr(self.runtime, "media_library", None), "repository", None)
        if repository is None:
            return {}
        item_ids: list[int] = []
        for row in media_items:
            try:
                item_id = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if item_id:
                item_ids.append(item_id)
        if not item_ids:
            return {}
        batch = getattr(repository, "files_for_items", None)
        if not callable(batch):
            return {}
        try:
            files = batch(list(dict.fromkeys(item_ids)))
        except Exception as exc:
            LOG.info("agent media file batch unavailable type=%s", type(exc).__name__)
            return {}
        return files if isinstance(files, dict) else {}

    def playable_episode_count(
        self,
        media_items: list[dict[str, Any]],
        *,
        files_by_item: dict[int, list[dict[str, Any]]] | None = None,
    ) -> int:
        repository = getattr(getattr(self.runtime, "media_library", None), "repository", None)
        if repository is None:
            return 0
        if files_by_item is None:
            files_by_item = self.files_for_media_items(media_items)
        episodes: set[tuple[int, float]] = set()
        for row in media_items:
            try:
                item_id = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if not item_id:
                continue
            files = files_by_item.get(item_id)
            if files is None:
                files = repository.files_for_item(item_id, available_only=True, include_path=False)
            for file_row in files or []:
                if not isinstance(file_row, dict) or str(file_row.get("episode_kind") or "tv") != "tv":
                    continue
                try:
                    episode = file_row.get("episode")
                    if episode is not None:
                        episodes.add((item_id, float(episode)))
                except (TypeError, ValueError):
                    continue
        return len(episodes)

    @staticmethod
    def snapshot_playable_episodes(snapshot_item: dict[str, Any]) -> int:
        count = 0
        for status in snapshot_item.get("episode_statuses") or []:
            if not isinstance(status, dict):
                continue
            if status.get("playable") or status.get("local_files"):
                count += 1
        return count

    def local_playability(
        self,
        snapshot_item: dict[str, Any],
        subject_id: int,
        media_index: dict[int, list[dict[str, Any]]],
        *,
        files_by_item: dict[int, list[dict[str, Any]]] | None = None,
    ) -> tuple[int, str]:
        playable = self.snapshot_playable_episodes(snapshot_item)
        media_rows = media_index.get(subject_id) or []
        if media_rows:
            playable = max(
                playable,
                self.playable_episode_count(media_rows, files_by_item=files_by_item),
            )
        if playable <= 0:
            # 本地媒体条目的 bangumi_subject_id 可能为空, 不会进入 subject
            # 索引; 但它的文件就在 media_library 里 (片库详情/播放器可读)。
            # 旧逻辑因此把「本地媒体 14/14」误报成「暂无可播放的集数」,
            # 小寻据此错误地判断正片不可播、准备重复从网盘取回。
            repository = getattr(getattr(self.runtime, "media_library", None), "repository", None)
            item_id = positive_id(snapshot_item.get("id"))
            if repository is not None and item_id:
                files = (files_by_item or {}).get(item_id)
                if files is None:
                    reader = getattr(repository, "files_for_item", None)
                    if callable(reader):
                        try:
                            files = reader(item_id, available_only=True, include_path=False)
                        except Exception as exc:
                            LOG.info("agent local item files unavailable type=%s", type(exc).__name__)
                            files = []
                if files:
                    playable = max(
                        playable,
                        self.playable_episode_count([{"id": item_id}], files_by_item={item_id: files}),
                    )
        if playable > 0:
            return playable, f"本地可播 {playable} 集"
        return 0, "已订阅但暂无可播放的集数"
