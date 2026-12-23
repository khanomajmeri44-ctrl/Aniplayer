"""文件变化自动触发增量扫描(auto_scan_on_change, 默认开)。

设计: 「稳定指纹」监听而非裸 inotify——
- 每根按 poll 间隔(默认 30s)生成只读目录清单指纹。复用扫描的文件版本、深度、
  忽略规则和视频扩展名。
- 触发条件 = 指纹与基线不同 **且** 与上一次轮询相同(连续两次一致=变更已安定,
  天然防抖: qB 下载中 mtime 持续变化→两次不一致→不触发; 下载完成/AB 搬移落位
  后指纹安定→触发), 外加每根冷却(默认 120s)防 A→B→A 抖动;
- qB 活跃写入抑制(active_writers 注入): qB 下载侧任务(seeding 前的所有
  写入态)仍在写某根时, 该根不触发且**不前移基线**——长尾补集潮会制造
  「写入/停顿」交替, 每个停顿窗都满足安定条件(2026-10-18 生产实证: 38 个
  forcedDL+65 个 queuedDL 让扫描每 3-8 分钟跑一次); 抑制期间基线不动,
  下载全部停下/完成后该变更仍以「安定异于基线」触发;
- 重复触发指数退避: 同一根连续触发(未回到基线)时冷却按 2^n 放大(封顶
  30min), 回到基线即复位——限制任何持续扰动源的最坏触发频率;
- 触发动作 = enqueue_scan([root], full=False)——复用现有按根去重(同根已有
  排队/运行扫描则跳过)与扫描自身的指纹跳过(未变文件零 ffprobe 成本);
- 入队成功后推进内存基线。重启时从上次实际完成的扫描恢复基线。
- 纯标准库, 本地盘(btrfs/zfs)与 SMB/CIFS 挂载根都适用(SMB 无 inotify, 轮询
  是唯一通用信号); 任何根级错误(未挂载/权限)静默跳过本轮, 监听器永不崩溃。

本模块只拥有状态机与指纹; 停止信号/入队回调/时钟全部注入以便测试。
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from ..catalog.root_scan import discover_video_stats, scan_file_stamp, scan_listing_fingerprint
from ..catalog.scan_submounts import submount_listing_fingerprint

LOG = logging.getLogger("ab_monitor.media_watch")

POLL_SECONDS = 30.0
COOLDOWN_SECONDS = 120.0
REPEAT_BACKOFF_SECONDS = 1800.0
MAX_BACKOFF_STREAK = 4


class WatchObservation(TypedDict):
    scope: str
    fingerprint: str
    indexed_at: float | None


def media_watch_scope(row: dict[str, Any]) -> str:
    values = (
        row.get("host_path"), int(row.get("recursive_depth") or 5), tuple(row.get("ignore_patterns") or ()),
        row.get("layout_mode"), row.get("mount_type"), row.get("smb_server"), row.get("smb_share"), row.get("smb_vers"),
    )
    return hashlib.sha256(repr(values).encode("utf-8", "surrogateescape")).hexdigest()


def listing_fingerprint(root_path: str, *, recursive_depth: int = 5, ignore_patterns: list[str] | None = None,
                        inventory: dict[str, os.stat_result] | None = None) -> str | None:
    """按扫描规则统计文件版本。目录访问不完整时跳过本轮。"""
    patterns = [str(p) for p in (ignore_patterns or []) if str(p).strip()]
    try:
        root = Path(root_path).resolve(strict=True)
        if not root.is_dir():
            return None
        stamps = []
        for path, observed in discover_video_stats(root, recursive_depth, patterns, lambda: False):
            relative = path.relative_to(root).as_posix()
            if inventory is not None:
                inventory[relative] = observed
            stamps.append(scan_file_stamp(relative, observed))
        return scan_listing_fingerprint(stamps)
    except (OSError, RuntimeError):
        return None


class _RootWatch:
    """单根状态机: baseline(已消费基线) / last_poll(上轮指纹) / last_trigger。"""

    __slots__ = ("baseline", "enqueuing", "last_poll", "last_trigger_at", "scan_baseline", "scope", "trigger_streak")

    def __init__(self, baseline: str | None) -> None:
        self.baseline = baseline
        self.last_poll: str | None = baseline
        self.last_trigger_at = 0.0
        self.enqueuing = False
        self.scope: str | None = None
        self.scan_baseline: str | None = None
        # 连续触发次数(未回到基线即视为同一轮持续扰动); 回到基线复位。
        self.trigger_streak = 0


class MediaChangeWatcher:
    """worker 专用守护线程: 轮询各启用根的清单指纹, 变更安定后触发增量扫描。"""

    def __init__(
        self,
        list_roots: Callable[[], list[dict[str, Any]]],
        enqueue_scan: Callable[[list[int], WatchObservation], Any],
        *,
        poll_seconds: float = POLL_SECONDS,
        cooldown_seconds: float = COOLDOWN_SECONDS,
        repeat_backoff_seconds: float = REPEAT_BACKOFF_SECONDS,
        active_writers: Callable[[], set[int]] | None = None,
        clock: Callable[[], float] | None = None,
        fingerprint: Callable[..., str | None] | None = None,
        indexed: Callable[[int, dict[str, os.stat_result]], bool] | None = None,
        mounts: Callable[[], list[dict[str, str]]] | None = None,
    ) -> None:
        self._list_roots = list_roots
        self._enqueue_scan = enqueue_scan
        self._poll_seconds = poll_seconds
        self._cooldown_seconds = cooldown_seconds
        self._repeat_backoff_seconds = repeat_backoff_seconds
        self._active_writers = active_writers
        import time as _time

        self._clock = clock or _time.time
        self._fingerprint = fingerprint or listing_fingerprint
        self._indexed = indexed
        self._mounts = mounts
        self._watches: dict[int, _RootWatch] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="media-change-watcher", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=timeout)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self._poll_seconds):
            try:
                self.poll_once()
            except Exception:
                LOG.exception("media change watcher poll failed")
        # Keep transient observations local to this worker lifetime.
        with self._lock:
            self._watches.clear()

    # ---------------------------------------------------------------- logic

    def poll_once(self) -> list[int]:
        """单轮轮询(可独立调用, 便于测试)。返回本轮触发增量扫描的根 id 列表。"""
        triggered: list[int] = []
        try:
            roots = [row for row in (self._list_roots() or []) if isinstance(row, dict) and row.get("enabled")]
        except Exception:
            LOG.exception("media change watcher failed to list roots")
            return triggered
        now = self._clock()
        seen_ids: set[int] = set()
        # 惰性探针: 仅当本轮确有「待触发」的根时才问一次 qB(写入中根集合)。
        writer_roots: set[int] | None = None
        for row in roots:
            root_id = int(row.get("id") or 0)
            if not root_id:
                continue
            seen_ids.add(root_id)
            if not row.get("auto_scan_on_change", True):
                continue
            host_path = str(row.get("host_path") or "")
            if not host_path:
                continue
            depth = int(row.get("recursive_depth") or 5)
            patterns = list(row.get("ignore_patterns") or [])
            scope = media_watch_scope(row)
            known_submounts = row.get("scan_submounts")
            inventory: dict[str, os.stat_result] = {}
            fingerprint: str | None
            if known_submounts and self._mounts is not None:
                try:
                    fingerprint = submount_listing_fingerprint(
                        Path(host_path).resolve(strict=True), depth, patterns, self._mounts(), known_submounts,
                    )
                except (OSError, RuntimeError):
                    continue
            else:
                if self._indexed and self._fingerprint is listing_fingerprint and not known_submounts:
                    fingerprint = listing_fingerprint(host_path, recursive_depth=depth, ignore_patterns=patterns,
                                                      inventory=inventory)
                else:
                    fingerprint = self._fingerprint(host_path, recursive_depth=depth, ignore_patterns=patterns)
            if fingerprint is None:
                continue
            indexed_at = row.get("last_scan_at")
            stored = str(row.get("scan_listing_fingerprint") or "") or None
            with self._lock:
                watch = self._watches.get(root_id)
                if watch is None or (watch.scope is not None and watch.scope != scope):
                    # Older indexes get one incremental pass to establish a stored baseline.
                    baseline = stored if stored or indexed_at is not None else fingerprint
                    observation = row.get("watch_observation") or {}
                    if observation.get("scope") == scope and observation.get("indexed_at") == indexed_at:
                        baseline = observation["fingerprint"]
                    watch = _RootWatch(baseline)
                    watch.scope = scope
                    watch.scan_baseline = stored
                    watch.last_poll = fingerprint
                    self._watches[root_id] = watch
                    continue
                watch.scope = scope
                if stored != watch.scan_baseline:
                    if stored is not None and (watch.baseline == watch.scan_baseline or stored == fingerprint):
                        watch.baseline = stored
                    watch.scan_baseline = stored
                if fingerprint == watch.baseline:
                    watch.last_poll = fingerprint
                    # 指纹回到基线=扰动结束, 退避阶梯复位。
                    watch.trigger_streak = 0
                    continue
                if fingerprint != watch.last_poll:
                    # 指纹仍在变化(下载写入中): 只记录, 不触发。
                    watch.last_poll = fingerprint
                    continue
                # 安定且异于基线: 触发(退避冷却内跳过)。
                # 连续第 n+1 次触发(已连续触发 n 次未回基线)需间隔 120*2^n,
                # 封顶 repeat_backoff_seconds: 120→240→480→960→1800。
                effective_cooldown = min(
                    self._cooldown_seconds * (2 ** min(watch.trigger_streak, MAX_BACKOFF_STREAK)),
                    self._repeat_backoff_seconds,
                )
                if now - watch.last_trigger_at < effective_cooldown:
                    continue
                if self._active_writers is not None:
                    if writer_roots is None:
                        try:
                            writer_roots = set(self._active_writers() or set())
                        except Exception:
                            LOG.exception("media watcher active-writers probe failed; proceeding")
                            writer_roots = set()
                    if root_id in writer_roots:
                        # qB 下载侧任务仍在写此根(补集潮/下载中): 静默且不前移
                        # 基线——写入停下/完成后该变更仍会作为「安定异于基线」
                        # 触发, 完成瞬间的文件才是完整的, 半成品扫描是纯噪声。
                        continue
                if watch.enqueuing:
                    continue
                watch.enqueuing = True
            try:
                # A positive-only import cannot advance the stored baseline. Only the watcher
                # has a complete independent inventory to prove that this change is already indexed.
                if stored and inventory and self._indexed and row.get("status") == "online":
                    try:
                        if self._indexed(root_id, inventory):
                            with self._lock:
                                watch.baseline = fingerprint
                            continue
                    except Exception:
                        LOG.warning("Index comparison unavailable, reconciling root=%s", root_id)
                self._enqueue_scan([root_id], {"scope": scope, "fingerprint": fingerprint, "indexed_at": indexed_at})
            except Exception:
                LOG.exception("media change watcher failed to enqueue scan root=%s", root_id)
            else:
                with self._lock:
                    watch.last_trigger_at = now
                    watch.baseline = fingerprint
                    watch.trigger_streak += 1
                triggered.append(root_id)
                LOG.info("media change detected, incremental scan enqueued root=%s path=%s", root_id, host_path)
            finally:
                with self._lock:
                    watch.enqueuing = False
        # 根被删除/停用: 丢弃其状态。
        with self._lock:
            for root_id in [rid for rid in self._watches if rid not in seen_ids]:
                self._watches.pop(root_id, None)
        return triggered

    # ------------------------------------------------------------ test hooks

    def seed_baseline(self, root_id: int, fingerprint: str | None) -> None:
        with self._lock:
            self._watches[root_id] = _RootWatch(fingerprint)

    def watch_state(self, root_id: int) -> tuple[str | None, str | None, float] | None:
        with self._lock:
            watch = self._watches.get(root_id)
            return (watch.baseline, watch.last_poll, watch.last_trigger_at) if watch else None
