"""HLS playlist availability; file operations cross a fixed execution-aware port."""
from __future__ import annotations

import contextlib
import json
import math
import re
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from .rules import video_cache_key
from .transcode_files import GuardedTranscodeCacheFiles, TranscodeCacheFiles
from .transcode_input import (
    TranscodeInputChanged,
    TranscodeInputUnavailable,
    checked_transcode_input,
    reject_transcode_input,
)
from .transcode_mounts import TranscodeMounts
from .transcode_processes import SystemTranscodeProcessChecks, TranscodeProcessChecks, TranscodeRunningProcess
from .transcode_status_writes import GuardedTranscodeStatusWrites, TranscodeStatusWrites, require_transcode_write_phase

_T = TypeVar('_T')


class HlsPlaylistReader:
    def __init__(self, *, files: TranscodeCacheFiles | None = None,
                 execution: ExecutionControl | None = None) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.files = files if files is not None else GuardedTranscodeCacheFiles(execution=self.execution)

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def _playlist_segment_files_present(self, text: str, directory: Path) -> bool:
        """每个已宣告的分片文件必须真实存在(临时文件发布语义下尤其如此)。"""
        names = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
        if not names:
            return True
        list_regular_files = getattr(self.files, "list_regular_files", None)
        listed: frozenset[str] | None = None
        if callable(list_regular_files):
            try:
                listed = self._observe(partial(list_regular_files, directory, directory))
            except InterruptedError:
                raise
            except OSError:
                self.execution.checkpoint()
                return False
        for name in names:
            if listed is not None and "/" not in name and "\\" not in name and name not in {".", ".."}:
                if name not in listed:
                    return False
                continue
            try:
                if not self._observe(partial(self.files.is_file, directory / name, directory)):
                    return False
            except InterruptedError:
                raise
            except OSError:
                self.execution.checkpoint()
                return False
        return True

    def read_transcode_playlist_state(self, playlist: Path, directory: Path) -> dict[str, Any]:
        """Inspect an HLS playlist for readiness, progress and variant layout.

        语义(真实可播放):
        - 单档清单:EXTINF 存在且分片文件在 → ready;ENDLIST → finished。
        - 多档 master:**所有**宣告的变体都有可用分片才 ready;**所有**
          变体都 ENDLIST 才 finished(任一变体仍在增长时整体是 EVENT)。
        - 跨层切换的共同前沿取各变体前沿的最小值(保守值),另返回每层
          前沿明细;`transcoded_seconds` 保持与单档同义(共同前沿)。
        - 读取异常一律 not-ready,绝不把读不出来的清单标成 ready。
        """
        state: dict[str, Any] = {
            "ready": False,
            "finished": False,
            "transcoded_seconds": 0.0,
            "variants": [],
            "variant_frontiers": {},
        }
        try:
            if not self._observe(lambda: self.files.is_file(playlist, directory)) or self._observe(lambda: self.files.size(playlist, directory)) <= 16:
                return state
            text = self._observe(lambda: self.files.text(playlist, directory))
        except InterruptedError:
            raise
        except OSError:
            self.execution.checkpoint()
            return state

        def collect_durations(body: str) -> list[float]:
            durations: list[float] = []
            for match in re.finditer(r"#EXTINF:([0-9]+(?:\.[0-9]+)?)", body):
                with contextlib.suppress(TypeError, ValueError):
                    durations.append(float(match.group(1)))
            return durations

        if "#EXT-X-STREAM-INF" not in text:
            # 单档媒体清单。
            state["ready"] = "#EXTM3U" in text and "#EXTINF" in text and self._playlist_segment_files_present(text, directory)
            state["finished"] = "#EXT-X-ENDLIST" in text and state["ready"]
            state["transcoded_seconds"] = round(sum(collect_durations(text)), 3) if state["ready"] else 0.0
            return state

        variant_names = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
        state["variants"] = variant_names
        if not variant_names:
            return state
        frontiers: dict[str, float] = {}
        all_ready = True
        all_finished = True
        for variant_name in variant_names:
            variant_path = directory / variant_name
            try:
                if not self._observe(partial(self.files.is_file, variant_path, directory)) or self._observe(partial(self.files.size, variant_path, directory)) <= 16:
                    all_ready = False
                    all_finished = False
                    continue
                variant_text = self._observe(partial(self.files.text, variant_path, directory))
            except InterruptedError:
                raise
            except OSError:
                self.execution.checkpoint()
                all_ready = False
                all_finished = False
                continue
            variant_ready = "#EXTM3U" in variant_text and "#EXTINF" in variant_text and self._playlist_segment_files_present(variant_text, directory)
            if not variant_ready:
                all_ready = False
                all_finished = False
                continue
            frontiers[variant_name] = round(sum(collect_durations(variant_text)), 3)
            if "#EXT-X-ENDLIST" not in variant_text:
                all_finished = False
        state["ready"] = all_ready
        state["finished"] = all_ready and all_finished
        state["variant_frontiers"] = frontiers
        if all_ready and frontiers:
            # 共同前沿 = 最慢变体(保守):跨层切换在任一层都已有内容。
            state["transcoded_seconds"] = round(min(frontiers.values()), 3)
        return state


# Prefer a target-local encoder over waiting for many unpublished segments.
TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS = 8.0
TRANSCODE_REUSE_COVER_MARGIN_SECONDS = 2.0
# Match the web player's finalized tail tolerance.
FINAL_TRANSCODE_TAIL_SECONDS = 2.0


def finalized_transcode_ends_early(status: dict[str, Any], duration: float | None) -> bool:
    if status.get("status") != "ready" or not status.get("ready"):
        return False
    if duration is None or not math.isfinite(duration) or duration <= 0:
        return False
    try:
        frontier = float(status["transcoded_until"])
    except (KeyError, TypeError, ValueError):
        return False
    return math.isfinite(frontier) and frontier < duration - FINAL_TRANSCODE_TAIL_SECONDS


class TranscodeSessionSelector:
    def __init__(self, *, files: TranscodeCacheFiles | None = None,
                 cache_key: Callable[[Path, str], str] = video_cache_key,
                 execution: ExecutionControl | None = None) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.files = files if files is not None else GuardedTranscodeCacheFiles(execution=self.execution)
        self.cache_key = cache_key

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def find_covering_transcode_session(
        self, transcode_dir: Path,
        *,
        path: Path,
        variant_for: Callable[[float], str],
        position: float,
        read_status: Callable[[str], dict[str, Any]],
        limit: int = 5000,
    ) -> dict[str, Any] | None:
        """Find an existing session of the same file+variant able to serve ``position``.

        复用判据:
        - 会话起点必须不超过请求位置, 起点晚于位置的内容尚未编码, 无法服务.
        - 目录名必须等于以会话记录起点重建的缓存 key, 即同文件+同画质+同字幕.
          媒体文件一旦变化, video_cache_key 因文件版本变化自然失配, 旧缓存被跳过.
        - 状态经 read_status 实时复核. 整集已编码完成的无条件复用; 其余要求
          编码前沿距请求位置不超过追赶上限, 落后太多时新起会话反而更快.
          failed/stopped/queued 一律不复用. queued 尤其不能返回: 排队会话靠
          客户端重发 start 走到出队分支才会真正 spawn.
        优先级: 完成 > 已发片 > 未发片, 先比较需要追赶的时长, 再选较近的起点.
        """
        try:
            status_paths = self._observe(partial(self.files.status_files, transcode_dir, limit))
        except InterruptedError:
            raise
        except OSError:
            self.execution.checkpoint()
            return None
        best: tuple[tuple[int, float, float], dict[str, Any]] | None = None
        for status_path in status_paths:
            self.execution.checkpoint()
            key = status_path.parent.name
            if not re.fullmatch(r"[a-f0-9]{64}", key):
                continue
            try:
                raw = self._observe(partial(json.loads, self._observe(partial(self.files.text, status_path, transcode_dir))))
            except InterruptedError:
                raise
            except (OSError, ValueError, TypeError):
                self.execution.checkpoint()
                continue
            if not isinstance(raw, dict):
                continue
            raw_source = raw.get("source")
            source = raw_source if isinstance(raw_source, dict) else {}
            try:
                session_start = float(source.get("start_time") or 0)
                duration = float(source.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(session_start) or session_start < 0 or session_start > position + 0.001:
                continue
            try:
                variant = self._observe(partial(variant_for, session_start))
                if self._observe(partial(self.cache_key, path, variant)) != key:
                    continue
            except InterruptedError:
                raise
            except OSError:
                self.execution.checkpoint()
                continue
            try:
                status = self._observe(partial(read_status, key))
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                continue
            try:
                frontier = float(status.get("transcoded_until") or 0)
            except (TypeError, ValueError):
                frontier = 0.0
            if not math.isfinite(frontier):
                continue
            catchup = max(0.0, position + TRANSCODE_REUSE_COVER_MARGIN_SECONDS - frontier)
            if status.get("status") == "ready" and status.get("ready"):
                # ENDLIST seals the frontier. A short encode can never catch up.
                if finalized_transcode_ends_early(status, duration):
                    continue
                if duration <= 0 and frontier <= position:
                    continue
                rank = 0
                catchup = 0.0
            elif status.get("status") == "running" and catchup <= TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS:
                rank = 1 if status.get("ready") else 2
            else:
                continue
            score = (rank, catchup, -session_start)
            if best is None or score < best[0]:
                best = (score, status)
        self.execution.checkpoint()
        return best[1] if best else None


class TranscodeSessionStore:
    def __init__(self, *, directory: Callable[[], Path], files: TranscodeCacheFiles | None = None,
                 processes: TranscodeProcessChecks | None = None,
                 records: dict[str, TranscodeRunningProcess] | None = None, lock: Any = None,
                 writes: TranscodeStatusWrites | None = None,
                 authorize_write: Callable[[], None] = require_transcode_write_phase,
                 execution: ExecutionControl | None = None,
                 mounts: TranscodeMounts | None = None) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self._directory = directory
        self.files = files if files is not None else GuardedTranscodeCacheFiles(execution=self.execution)
        self.processes = processes if processes is not None else SystemTranscodeProcessChecks(files=self.files, execution=self.execution)
        self._records = records if records is not None else {}
        self._lock = lock if lock is not None else threading.RLock()
        self.playlists = HlsPlaylistReader(files=self.files, execution=self.execution)
        self.writes = writes if writes is not None else GuardedTranscodeStatusWrites(execution=self.execution)
        self.authorize_write = authorize_write
        self.mounts = mounts

    def check_hls_mount(self, status: dict[str, Any]) -> None:
        if self.mounts is not None:
            self._observe(partial(self.mounts.check, status))

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
        return self._observe(partial(self.processes.is_running, key, status))

    def transcode_paths(self, key: str) -> tuple[Path, Path, Path, Path]:
        if not re.fullmatch(r"[a-f0-9]{64}", key or ""):
            raise ValueError("转码 key 无效")
        root = self._observe(partial(self.files.resolve, self._observe(self._directory)))
        directory = self._observe(partial(self.files.resolve, root / key))
        try:
            directory.relative_to(root)
        except ValueError as exc:
            raise ValueError("转码目录无效") from exc
        return directory, directory / "index.m3u8", directory / "status.json", directory / "ffmpeg.log"

    def collect_active_transcode_keys_locked(self) -> set[str]:
        for running_key, running_proc in list(self._records.items()):
            if self._observe(running_proc.poll) is not None:
                self._records.pop(running_key, None)
        active = set(self._records)
        root = self._observe(self._directory)
        try:
            status_files = self._observe(partial(self.files.status_files, root, 5000))
        except InterruptedError:
            raise
        except OSError:
            self.execution.checkpoint()
            return active
        for status_path in status_files[:5000]:
            key = status_path.parent.name
            if key in active or not re.fullmatch(r"[a-f0-9]{64}", key or ""):
                continue
            try:
                value = self._observe(partial(json.loads, self._observe(partial(self.files.text, status_path, root))))
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                continue
            if isinstance(value, dict) and value.get("status") == "running" and self.transcode_pid_running(key, value):
                active.add(key)
        return active

    def active_keys(self) -> set[str]:
        with self._lock:
            return set(self.collect_active_transcode_keys_locked())

    def transcode_status_payload(self, key: str, client_id: Any = None) -> dict[str, Any]:
        del client_id
        return self.read_transcode_status(key)

    def transcode_heartbeat_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload.get("key") or "").strip()
        return self.read_transcode_status(key)

    def write_transcode_status(self, key: str, value: dict[str, Any]) -> None:
        if not re.fullmatch(r"[a-f0-9]{64}", key or ""):
            raise ValueError("转码 key 无效")
        self.execution.checkpoint()
        root = self._observe(self._directory)
        self._observe(partial(self.writes.write, root, key, value, authorize=self.authorize_write))

    def read_persisted_status(self, key: str) -> dict[str, Any]:
        directory, _, status_path, _ = self.transcode_paths(key)
        if self._observe(partial(self.files.is_file, status_path, directory)):
            try:
                value = self._observe(partial(json.loads, self._observe(partial(self.files.text, status_path, directory))))
                return value if isinstance(value, dict) else {}
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                return {'status': 'unknown'}
        return {}

    def read_transcode_status(self, key: str) -> dict[str, Any]:
        directory, playlist, _, log_path = self.transcode_paths(key)
        status: dict[str, Any] = {
            "ok": True,
            "key": key,
            "status": "idle",
            "ready": False,
            "playlist_url": f"/api/transcode/hls/{key}/index.m3u8",
        }
        status.update(self.read_persisted_status(key))
        with self._lock:
            proc = self._records.get(key)
            proc_running = bool(proc and self._observe(proc.poll) is None)
            if not proc_running:
                proc_running = self.transcode_pid_running(key, status)
            if proc_running and status.get("status") != "stopping":
                status["status"] = "running"
            status["active_count"] = len(self.collect_active_transcode_keys_locked())
        try:
            self._observe(partial(checked_transcode_input, status))
        except (TranscodeInputChanged, TranscodeInputUnavailable) as error:
            reject_transcode_input(status, error)
            return status
        playlist_state = self.playlists.read_transcode_playlist_state(playlist, directory)
        playlist_ready = bool(playlist_state["ready"])
        playlist_finished = bool(playlist_state["finished"])
        transcoded_seconds = float(playlist_state["transcoded_seconds"] or 0.0)
        # Recompute availability from files, including zero progress. Persisted
        # status must not advertise a ready cache or frontier after file loss.
        status["ready"] = False
        status["transcoded_seconds"] = transcoded_seconds
        try:
            start_time = float((status.get("source") or {}).get("start_time") or status.get("start_time") or 0)
        except (TypeError, ValueError):
            start_time = 0.0
        status["transcoded_until"] = round(max(0.0, start_time) + transcoded_seconds, 3)
        if playlist_state["variants"]:
            # 仅多档 master 会携带 variants;单档清单这里是分片名,不输出。
            status["variants"] = playlist_state["variants"]
        status_name = str(status.get("status") or "")
        if status_name == "idle" and status.get("stopped_at") and not proc_running:
            status_name = "stopped"
            status["status"] = "stopped"
            status["ready"] = False
        if status_name == "ready" and status.get("error"):
            status_name = "stopped" if status.get("stop_reason") else "failed"
            status["status"] = status_name
            status["ready"] = False
            if status_name == "stopped":
                status.pop("error", None)
        if status_name in {"failed", "stopped", "stopping"}:
            status["ready"] = False
        elif status.get("status") == "running" and not proc_running and not playlist_finished:
            status["status"] = "failed"
            status["ready"] = False
            status["error"] = status.get("error") or "转码进程已停止，缓存未完成"
        elif playlist_ready and (playlist_finished or proc_running):
            status["ready"] = True
            if playlist_finished or status.get("status") not in {"failed", "running"}:
                status["status"] = "ready"
        if self._observe(partial(self.files.is_file, log_path, directory)) and status.get("status") == "failed":
            try:
                status["log_tail"] = self._observe(partial(self.files.text, log_path, directory))[-2000:]
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                pass
        return status


_PLAYLIST_READER = HlsPlaylistReader()
_SESSION_SELECTOR = TranscodeSessionSelector()


def read_transcode_playlist_state(playlist: Path, directory: Path) -> dict[str, Any]:
    return _PLAYLIST_READER.read_transcode_playlist_state(playlist, directory)


def find_covering_transcode_session(
    transcode_dir: Path, *, path: Path, variant_for: Callable[[float], str], position: float,
    read_status: Callable[[str], dict[str, Any]], limit: int = 5000,
) -> dict[str, Any] | None:
    return _SESSION_SELECTOR.find_covering_transcode_session(
        transcode_dir, path=path, variant_for=variant_for, position=position,
        read_status=read_status, limit=limit)
