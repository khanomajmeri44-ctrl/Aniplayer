"""Independent transcode lifecycle and opaque native process ownership."""

from __future__ import annotations

import hashlib
import math
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import Context, ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TypedDict, TypeVar, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..jobs.execution import ExecutionLost
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang
from ..persistence.clock import now_iso
from ..persistence.locks import ProcessFileRLock
from .adaptive_encoding import aligned_variant_command
from .adaptive_playback import adaptive_playback
from .audio_tracks import requested_audio_track
from .embedded_rules import HIGH_FIDELITY_TEXT_SUBTITLE_CODECS, is_image_subtitle_codec
from .files import PlaybackSourceChanged, checked_media_source_stat, media_file_version, parse_media_source_version
from .hardware_errors import HardwareDecodeError
from .hardware_execution import attempt_from_status, decode_capability, hardware_retry
from .hardware_policy import DecodePlan
from .hardware_runtime import HardwareRuntime
from .original_packaging import ORIGINAL_HLS_POLICY, original_hls_command, wants_original_hls
from .quality_recipes import QualityRecipe
from .rules import infer_video_height_from_name, media_cache_key, quality_label, video_cache_key, video_quality_options
from .subtitle_rules import (
    ffmpeg_subtitle_timeline_chain,
    ffmpeg_text_subtitle_filter,
)
from .transcode_cache import GuardedTranscodeLifecycleCache, TranscodeLifecycleCache
from .transcode_input import (
    TranscodeFileBinding,
    TranscodeInputChanged,
    TranscodeInputUnavailable,
    checked_transcode_input,
    reject_transcode_input,
)
from .transcode_input_fds import TranscodeInputBinding
from .transcode_mounts import HLS_MOUNT_SOURCE, TranscodeMounts
from .transcode_process_control import (
    NativeTranscodeProcessControl,
    TranscodeProcessControl,
    TranscodeProcessHandle,
    require_process_phase,
)
from .transcode_processes import TranscodeRunningProcess
from .transcode_restart_control import PidfdTranscodeRestartControl, TranscodeRestartControl, TranscodeRestartIdentity
from .transcode_rules import (
    TRANSCODE_ENCODE_POLICY_VERSION,
    normalize_transcode_height,
    normalize_transcode_start,
    probed_source_height_tiers,
    profile_for_height,
    quantize_transcode_start,
    resolve_transcode_profile,
    transcode_multi_variant_tiers,
    transcode_variant_prefix,
)
from .transcode_sidecars import prepare_transcode_sidecar
from .transcode_status_writes import require_transcode_write_phase
from .transcode_store import TranscodeSessionStore, finalized_transcode_ends_early, find_covering_transcode_session
from .variant_encoding import VARIANT_LAYOUT, variant_encoding_options

_T = TypeVar("_T")


class _SourceSpawnOptions(TypedDict, total=False):
    source_binding: TranscodeInputBinding
    subtitle_binding: TranscodeFileBinding


@dataclass(frozen=True)
class TranscodeConfiguration:
    transcode_dir: Path
    static_dir: Path
    ffmpeg_path: str
    transcode_max_active: int = 2
    transcode_segment_seconds: int = 4
    transcode_preset: str = "veryfast"
    transcode_threads: int = 2
    transcode_readrate: float = 0.0
    transcode_multi_variant: bool = False
    hardware_progress_seconds: float = 12.0


@dataclass(frozen=True)
class TranscodeInputs:
    video: Callable[[int, int | float, int, str], dict[str, Any]]
    metadata: Callable[[Path], dict[str, Any]]
    duration: Callable[[Path], float | None]
    resolve_subtitle: Callable[[int, int | float, int, str, str], tuple[str, Any, str]]
    subtitle_streams: Callable[[Path], list[dict[str, Any]]]
    font_bundle: Callable[[Path], Path]
    quality_recipe: Callable[[Path], QualityRecipe | None] | None = None
    software_recipe: Callable[[Path], QualityRecipe | None] | None = None
    hardware: HardwareRuntime | None = None
    versioned_video: Callable[[int, int | float, int, str, str], dict[str, Any]] | None = None
    selected_video_subtitle: Callable[[Path, str], tuple[str, Any, str]] | None = None


@dataclass(frozen=True)
class _ProcessReference:
    handle: TranscodeProcessHandle
    control: TranscodeProcessControl
    configuration: TranscodeConfiguration

    @property
    def pid(self) -> int:
        return self.handle.pid

    def poll(self) -> int | None:
        return self.control.poll(self.handle)


class _LifecycleExecution:
    """Caller authority plus a start-only service shutdown fence."""

    def __init__(self, delegate: ExecutionControl) -> None:
        self.delegate = delegate
        self.closing = threading.Event()
        self.starting: ContextVar[bool] = ContextVar(f"transcode-start-{id(self)}", default=False)

    def checkpoint(self) -> None:
        self.delegate.checkpoint()
        if self.starting.get() and self.closing.is_set():
            raise RuntimeError("transcode service is shutting down")

    def wait(self, seconds: float) -> None:
        self.checkpoint()
        self.delegate.wait(seconds)
        self.checkpoint()

    def commit(self, callback: Callable[[], None]) -> None:
        self.checkpoint()

        def checked() -> None:
            self.checkpoint()
            callback()

        self.delegate.commit(checked)


class TranscodeService:
    def __init__(
        self,
        *,
        configuration: Callable[[], TranscodeConfiguration],
        inputs: TranscodeInputs,
        sessions: TranscodeSessionStore | None = None,
        processes: TranscodeProcessControl | None = None,
        restarts: TranscodeRestartControl | None = None,
        cache: TranscodeLifecycleCache | None = None,
        execution: ExecutionControl | None = None,
        authorize_process: Callable[[], None] = require_process_phase,
        authorize_status: Callable[[], None] = require_transcode_write_phase,
        coordination_path: Callable[[], Path] | None = None,
        hls_mounts: TranscodeMounts | None = None,
    ) -> None:
        self._configuration, self.inputs = configuration, inputs
        self._session_configuration: ContextVar[TranscodeConfiguration | None] = ContextVar(
            f"transcode-session-configuration-{id(self)}", default=None
        )
        self.execution = _LifecycleExecution(execution if execution is not None else ContextExternalExecution())
        self.authorize_process = authorize_process
        self.authorize_status = authorize_status
        self._publishing: ContextVar[TranscodeProcessHandle | None] = ContextVar(
            f"transcode-watcher-publication-{id(self)}", default=None
        )
        self._registry_lock, self._lifecycle_lock = threading.RLock(), threading.RLock()
        self._generation_lock = threading.RLock()
        # Runtime supplies its local state-root lock. The standalone default is
        # beside static assets, never beside an input media file/NAS mount.
        self._coordination_path = (
            coordination_path
            if coordination_path is not None
            else lambda: self.settings.static_dir.parent / "transcode-lifecycle.lock"
        )
        self._coordination_locks: dict[Path, ProcessFileRLock] = {}
        self._watchers: dict[str, threading.Thread] = {}
        self._records: dict[str, TranscodeRunningProcess] = {}
        self._generations: dict[str, str] = {}
        self._identities: dict[str, TranscodeRestartIdentity] = {}
        self.restarts = (
            restarts
            if restarts is not None
            else PidfdTranscodeRestartControl(
                executable=lambda: self.settings.ffmpeg_path,
                directory=lambda: self.settings.transcode_dir,
                execution=self.execution,
            )
        )
        self.cache = (
            cache
            if cache is not None
            else GuardedTranscodeLifecycleCache(
                directory=lambda: self.settings.transcode_dir,
                static_dir=lambda: self.settings.static_dir,
                execution=self.execution,
            )
        )
        self.processes = (
            processes
            if processes is not None
            else NativeTranscodeProcessControl(
                executable=lambda: self.settings.ffmpeg_path,
                directory=lambda: self.settings.transcode_dir,
                execution=self.execution,
            )
        )
        self.sessions = (
            sessions
            if sessions is not None
            else TranscodeSessionStore(
                directory=lambda: self.settings.transcode_dir,
                records=self._records,
                lock=self._registry_lock,
                execution=self.execution,
                authorize_write=self._authorize_status,
                mounts=hls_mounts,
            )
        )

    @property
    def settings(self) -> TranscodeConfiguration:
        configuration = self._session_configuration.get()
        return configuration if configuration is not None else self._observe(self._configuration)

    @contextmanager
    def _session_settings(self, key: str) -> Iterator[None]:
        with self._registry_lock:
            ref = self._records.get(key)
            configuration = ref.configuration if isinstance(ref, _ProcessReference) else self.settings
        binding = self._session_configuration.set(configuration)
        try:
            yield
        finally:
            self._session_configuration.reset(binding)

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = callback()
        except BaseException:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    @contextmanager
    def _locked(self) -> Iterator[None]:
        deadline = time.monotonic() + 8
        while not self._lifecycle_lock.acquire(timeout=0.05):
            self.execution.checkpoint()
            if time.monotonic() >= deadline:
                raise MediaStorageBusy("转码正在准备，请稍后重试")
        file_lock: ProcessFileRLock | None = None
        acquired = False
        try:
            self.execution.checkpoint()
            path = self._observe(self._coordination_path)
            file_lock = self._coordination_locks.setdefault(path, ProcessFileRLock(path, blocking=False))
            while True:
                self.execution.checkpoint()
                try:
                    file_lock.__enter__()
                    acquired = True
                    break
                except TimeoutError:
                    if time.monotonic() >= deadline:
                        raise MediaStorageBusy("转码正在准备，请稍后重试") from None
                    self.execution.wait(0.05)
            self.execution.checkpoint()
            yield
        finally:
            try:
                if acquired and file_lock is not None:
                    file_lock.__exit__(None, None, None)
            finally:
                self._lifecycle_lock.release()

    def register_owned(self, handle: TranscodeProcessHandle) -> None:
        with self._registry_lock:
            self._records[handle.key] = _ProcessReference(handle, self.processes, self.settings)
            with self._generation_lock:
                self._generations[handle.key] = handle.generation
                self._identities.pop(handle.key, None)

    def _dispose_unreturned(self, handle: TranscodeProcessHandle) -> None:
        def cleanup() -> None:
            try:
                self.processes.stop(handle, authorize=lambda: None)
            finally:
                if self.processes.poll(handle) is not None:
                    with self._registry_lock:
                        ref = self._records.get(handle.key)
                        if isinstance(ref, _ProcessReference) and ref.handle is handle:
                            self._records.pop(handle.key, None)
                    with self._generation_lock:
                        if self._generations.get(handle.key) == handle.generation:
                            self._generations.pop(handle.key, None)
                        identity = self._identities.get(handle.key)
                        if identity is not None and identity.generation == handle.generation:
                            self._identities.pop(handle.key, None)

        # This is rollback of our own newly created, unreturned opaque handle,
        # not authorization to stop a cached pid or another user's session.
        Context().run(cleanup)

    def video_payload(
        self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str = "tv"
    ) -> dict[str, Any]:
        return self._observe(lambda: self.inputs.video(bangumi_id, episode, file_index, episode_kind))

    def video_metadata(self, path: Path) -> dict[str, Any]:
        return self._observe(lambda: self.inputs.metadata(path))

    def video_duration_seconds(self, path: Path) -> float | None:
        return self._observe(lambda: self.inputs.duration(path))

    def resolve_subtitle_for_transcode(
        self, bangumi_id: int, episode: int | float, file_index: int, identifier: str,
        episode_kind: str = "tv",
    ) -> tuple[str, Any, str]:
        return self._observe(
            lambda: self.inputs.resolve_subtitle(bangumi_id, episode, file_index, identifier, episode_kind))

    def embedded_subtitle_streams(self, path: Path) -> list[dict[str, Any]]:
        return self._observe(lambda: self.inputs.subtitle_streams(path))

    def ensure_subtitle_font_bundle(self, path: Path) -> Path:
        return self._observe(lambda: self.inputs.font_bundle(path))

    def transcode_paths(self, key: str) -> tuple[Path, Path, Path, Path]:
        with self._session_settings(key):
            return self.sessions.transcode_paths(key)

    def transcode_pid_running(self, key: str, status: dict[str, Any]) -> bool:
        return self.sessions.transcode_pid_running(key, status)

    def _read_transcode_status(self, key: str) -> dict[str, Any]:
        value = self.sessions.read_transcode_status(key)
        native = {handle.key for handle in self.processes.active_handles()}
        with self._registry_lock:
            unpublished = native - self._records.keys()
        with self._generation_lock:
            owned = key in self._generations
        if value.get('_hardware_decode') and value.get('status') == 'failed':
            persisted = self.sessions.read_persisted_status(key)
            if persisted.get('status') in {'stopped', 'stopping'} or persisted.get('stop_requested_at'):
                value.update(status=persisted.get('status', 'stopped'), ready=False, stopped=True)
                value.pop('hardware_recovery', None)
                value.pop('error', None)
            elif persisted.get('status') == 'failed' and persisted.get('hardware_recovery') == 'software':
                # The watcher can publish and drop its generation after the
                # store produced our older inferred failure. Prefer its final
                # classified result even when local ownership has just ended.
                value.update(status='failed', ready=False, hardware_recovery='software',
                             error='硬件解码暂不可用，正在切换软件解码')
            elif owned and persisted.get('status') == 'running':
                # wait() may reap before the owned watcher publishes failure
                # classification. Keep callers on the existing status poll;
                # a generic transient failure would bypass the CPU handoff.
                value.update(status='running', ready=False)
                value.pop('error', None)
                value.pop('log_tail', None)
        pending = self.restarts.active_keys() | unpublished
        if pending or native:
            value["active_count"] = len(self.sessions.active_keys() | pending | native)
            if key in pending:
                value.update(status="stopping", ready=False, stopped=False)
        return value

    @staticmethod
    def _public_status(value: dict[str, Any]) -> dict[str, Any]:
        result = dict(value)
        generation = result.pop("_hls_generation", None)
        if generation and result.get("playlist_url"):
            result["playlist_url"] = f"{result['playlist_url']}?generation={generation}"
        private_inputs = ("_input_source", "_input_invalidated", "_input_subtitles", HLS_MOUNT_SOURCE)
        if result.get("_hardware_decode") is not None or any(result.get(field) for field in private_inputs):
            result.pop('log_tail', None)
        result.pop("_process_identity", None)
        result.pop("_input_source", None)
        result.pop(HLS_MOUNT_SOURCE, None)
        result.pop("_input_subtitles", None)
        result.pop("_input_invalidated", None)
        result.pop('_hardware_decode', None)
        result.pop('_hardware_capability', None)
        return result

    def read_transcode_status(self, key: str) -> dict[str, Any]:
        with self._session_settings(key):
            status = self._read_transcode_status(key)
            if status.get("ready") or status.get("status") == "running":
                try:
                    self.sessions.check_hls_mount(status)
                except (TranscodeInputChanged, TranscodeInputUnavailable) as error:
                    reject_transcode_input(status, error)
            return self._public_status(status)

    def start_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        binding = self.execution.starting.set(True)
        configuration_binding = None
        try:
            self.execution.checkpoint()
            configuration_binding = self._session_configuration.set(self._observe(self._configuration))
            try:
                result = self._start_transcode_payload(payload)
            except TranscodeInputChanged as error:
                if "source_version" in payload and not error.subtitle:
                    raise PlaybackSourceChanged() from None
                raise
            self.execution.checkpoint()
            return self._public_status(result)
        finally:
            if configuration_binding is not None:
                self._session_configuration.reset(configuration_binding)
            self.execution.starting.reset(binding)

    def begin_shutdown(self) -> None:
        self.execution.closing.set()

    def close(self) -> None:
        self.begin_shutdown()

        def cleanup() -> None:
            errors: list[BaseException] = []
            for handle in self.processes.active_handles():
                with self._registry_lock:
                    ref = self._records.get(handle.key)
                    registered = isinstance(ref, _ProcessReference) and ref.handle is handle
                try:
                    if registered:
                        self.stop_transcode_payload({"key": handle.key, "stop_reason": "service shutdown"})
                except Exception as error:
                    errors.append(error)
                finally:
                    try:
                        self._dispose_unreturned(handle)
                    except Exception as error:
                        errors.append(error)
            deadline = time.monotonic() + 8
            with self._registry_lock:
                watchers = tuple(self._watchers.values())
            for thread in watchers:
                if thread is not threading.current_thread():
                    thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if self.processes.active_handles() or self.restarts.active_keys():
                raise RuntimeError("transcode shutdown has unfinished process groups") from (errors[0] if errors else None)
            if any(thread.is_alive() for thread in watchers):
                raise RuntimeError("transcode shutdown has unfinished status watchers")
            if errors:
                raise RuntimeError("transcode shutdown cleanup failed") from errors[0]

        # Shutdown owns only this instance's opaque native/pinned group handles.
        # It does not inherit a canceled request's authority or cached raw PIDs.
        Context().run(cleanup)

    def stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._session_settings(str(payload.get("key") or "").strip()):
            return self._public_status(self._stop_transcode_payload(payload))

    def active_keys(self) -> set[str]:
        return (
            self.sessions.active_keys()
            | self.restarts.active_keys()
            | {handle.key for handle in self.processes.active_handles()}
        )

    def write_transcode_status(self, key: str, value: dict[str, Any]) -> None:
        self.sessions.write_transcode_status(key, value)

    def _authorize_status(self) -> None:
        def current_generation() -> None:
            handle = self._publishing.get()
            if handle is not None:
                # Status readers may hold the record lock while waiting for a
                # status-file flight. Writer authorization must never acquire
                # that lock; this short generation lock protects only stamps.
                with self._generation_lock:
                    if self._generations.get(handle.key) != handle.generation:
                        raise ExecutionLost("转码 watcher 的执行代际已失效")
                    identity = self._identities.get(handle.key)
                if identity is not None:
                    try:
                        value = self.cache.process_identity(handle.key)
                    except (OSError, ValueError):
                        raise ExecutionLost("转码 watcher 的持久化代际无法验证") from None
                    if value != identity.to_payload():
                        raise ExecutionLost("转码 watcher 的持久化代际已失效")

        current_generation()
        self.authorize_status()
        current_generation()

    def _watch(
        self, handle: TranscodeProcessHandle, *, hardware_status: dict[str, Any] | None = None,
        input_status: dict[str, Any] | None = None,
    ) -> None:
        finished = False
        binding = self._publishing.set(handle)
        forced: str | None = None
        try:
            attempt = attempt_from_status(hardware_status or {},
                                          self.settings.hardware_progress_seconds, time.monotonic())
            while True:
                try:
                    code = self.processes.wait(handle, timeout=1)
                    finished = True
                    break
                except subprocess.TimeoutExpired:
                    if input_status:
                        try:
                            self._observe(lambda: checked_transcode_input(input_status))
                        except TranscodeInputChanged as error:
                            forced = "subtitle_changed" if error.subtitle else "input_changed"
                        except TranscodeInputUnavailable:
                            # A transient storage problem blocks delivery and reuse.
                            # Only known version loss terminates the encoder early.
                            pass
                    if forced in {"input_changed", "subtitle_changed"}:
                        self.processes.stop(handle, authorize=self.authorize_process)
                    elif attempt is not None:
                        try:
                            stalled = attempt.expired(self.cache.hardware_log(handle.key), time.monotonic())
                        except (OSError, ValueError, MediaStorageBusy, MediaStorageHang):
                            stalled = False
                        if stalled and self.processes.stop(handle, authorize=self.authorize_process):
                            forced = 'progress_timeout'
                            code = self.processes.wait(handle, timeout=1)
                            finished = True
                            break
            self._finish_watch(handle, code, forced=forced)
        except ExecutionLost:
            if not self.execution.closing.is_set():
                raise
        finally:
            self._publishing.reset(binding)
            if finished:
                with self._registry_lock:
                    ref = self._records.get(handle.key)
                    if isinstance(ref, _ProcessReference) and ref.handle is handle:
                        self._records.pop(handle.key, None)
                    with self._generation_lock:
                        if self._generations.get(handle.key) == handle.generation:
                            self._generations.pop(handle.key, None)
                        identity = self._identities.get(handle.key)
                        if identity is not None and identity.generation == handle.generation:
                            self._identities.pop(handle.key, None)

    def _finish_watch(self, handle: TranscodeProcessHandle, code: int, *, forced: str | None = None) -> None:
        with self._locked():
            with self._generation_lock:
                if self._generations.get(handle.key) != handle.generation:
                    return
            final = self._read_transcode_status(handle.key)
            final["updated_at"] = now_iso()
            if final.get("status") in {"stopped", "stopping"} or final.get("stop_requested_at"):
                final.update(status="stopped", ready=False, stopped=True)
                final.pop("error", None)
            else:
                directory, playlist, _, _ = self.transcode_paths(handle.key)
                ready = self.sessions.playlists.read_transcode_playlist_state(playlist, directory)["ready"]
                try:
                    if forced in {"input_changed", "subtitle_changed"}:
                        raise TranscodeInputChanged(subtitle=forced == "subtitle_changed")
                    self._observe(lambda: checked_transcode_input(final))
                except (TranscodeInputChanged, TranscodeInputUnavailable) as error:
                    reject_transcode_input(final, error)
                    self.write_transcode_status(handle.key, final)
                    return
                retry = None
                if self.inputs.hardware is not None and final.get('_hardware_decode'):
                    with suppress(OSError, ValueError, MediaStorageBusy, MediaStorageHang):
                        retry = hardware_retry(final, self.cache.hardware_log(handle.key), forced=forced)
                if code == 0 and ready and retry is None:
                    final.update(status="ready", ready=True)
                    final.pop("_input_source", None)
                    final.pop("_input_subtitles", None)
                    if final.pop("error_code", None) == "source_unavailable":
                        final.pop("error", None)
                else:
                    final.update(status="failed", ready=False, error=f"ffmpeg exited with code {code}")
                    if retry is not None and self.inputs.hardware is not None:
                        with suppress(OSError, ValueError):
                            self.inputs.hardware.failed(*retry)
                        final.update(hardware_recovery='software', error='硬件解码暂不可用，正在切换软件解码')
            self.write_transcode_status(handle.key, final)

    def _stop_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = str(payload.get("key") or "").strip()
        reason = str(payload.get("stop_reason") or "playback closed or switched").strip()[:160]
        if not key:
            video = self.video_payload(
                int(payload.get("bangumi_id") or 0),
                int(payload.get("episode") or 0),
                int(payload.get("file") or payload.get("file_index") or 0),
                str(payload.get("episode_kind") or "tv"),
            )
            key = video_cache_key(Path(video["file"]["path"]))
        directory, playlist, _, _ = self.transcode_paths(key)
        # 不带 key 的旧兼容路径派生"裸 key"(不含 variant); 真实会话 key 恒含
        # variant 后缀, 裸 key 永不匹配任何会话。若该 key 既无活动进程也无
        # 会话目录, 直接回 idle——旧行为会写一份 idle status, 在 transcode_dir
        # 下新建垃圾会话目录, 且对用户真正想停的会话毫无效果。
        known_session = (
            directory.is_dir()
            or key in self.restarts.active_keys()
            or isinstance(self._records.get(key), _ProcessReference)
        )
        with self._locked():
            status = self._read_transcode_status(key)
            ref = self._records.get(key)
            pid, stopped = 0, False
            if isinstance(ref, _ProcessReference) and ref.poll() is None:
                pid = ref.pid
                stopping = dict(status)
                stopping.update(
                    ok=True,
                    key=key,
                    status="stopping",
                    ready=False,
                    pid=pid,
                    stop_requested_at=now_iso(),
                    stop_reason=reason,
                    playlist_url=f"/api/transcode/hls/{key}/index.m3u8",
                )
                self.write_transcode_status(key, stopping)
                stopped = self.processes.stop(ref.handle, authorize=self.authorize_process)
                if stopped:
                    with self._registry_lock:
                        if self._records.get(key) is ref:
                            self._records.pop(key, None)
            else:

                def authorize_restart() -> None:
                    self.authorize_process()
                    stopping = dict(status)
                    stopping.update(
                        ok=True,
                        key=key,
                        status="stopping",
                        ready=False,
                        stop_requested_at=now_iso(),
                        stop_reason=reason,
                        playlist_url=f"/api/transcode/hls/{key}/index.m3u8",
                    )
                    self.write_transcode_status(key, stopping)

                stopped = self.restarts.stop(key, status, authorize=authorize_restart)
                if stopped:
                    pid = int(status.get("pid") or 0)
            finished = self.sessions.playlists.read_transcode_playlist_state(playlist, directory)["finished"]
            keep_ready = (not stopped) and bool(status.get("ready")) and finished
            now = now_iso()
            final = dict(status)
            pending = key in self.restarts.active_keys() or bool(ref and ref.poll() is None)
            previous_status = str(status.get("status") or "")
            if keep_ready:
                next_status = "ready"
            elif stopped or previous_status == "stopped" or bool(status.get("stopped_at")):
                next_status = "stopped"
            elif pending:
                next_status = "stopping"
            elif previous_status == "failed":
                next_status = "failed"
            else:
                next_status = "idle"
            final.update(
                ok=True,
                key=key,
                status=next_status,
                ready=keep_ready,
                updated_at=now,
                stopped_at=now,
                stopped=stopped,
                pid=pid or status.get("pid"),
                stop_reason=reason,
                playlist_url=f"/api/transcode/hls/{key}/index.m3u8",
            )
            if stopped:
                final.pop("error", None)
            if known_session:
                self.write_transcode_status(key, final)
            return final

    def _start_transcode_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        bangumi_id = int(payload.get("bangumi_id") or 0)
        raw_episode = float(str(payload.get("episode", -1)))
        if not math.isfinite(raw_episode) or raw_episode < 0:
            raise ValueError("缺少有效的番剧或集数参数")
        episode: int | float = int(raw_episode) if raw_episode.is_integer() else raw_episode
        file_index = int(payload.get("file") or payload.get("file_index") or 0)
        episode_kind = str(payload.get("episode_kind") or "tv")
        if episode_kind not in {"tv", "sp"}:
            raise ValueError("episode_kind 只支持 tv 或 sp")
        source_version = parse_media_source_version(payload["source_version"]) if "source_version" in payload else None
        versioned_video = self.inputs.versioned_video
        if source_version is None:
            video = self.video_payload(bangumi_id, episode, file_index, episode_kind)
        elif versioned_video is not None:
            video = self._observe(lambda: versioned_video(bangumi_id, episode, file_index, episode_kind, source_version))
        else:
            raise PlaybackSourceChanged()
        path: Path = video["file"]["path"]
        version = video["file"].get("_stream_version")
        if source_version is not None:
            selected = self._observe(lambda: checked_media_source_stat(path, source_version))
            version = media_file_version(selected)
        input_status: dict[str, Any] = {"_input_source": {"path": str(path), "version": version}} if version is not None else {}
        mounts = self.sessions.mounts
        if mounts is not None:
            input_status[HLS_MOUNT_SOURCE] = self._observe(lambda: mounts.capture(path))

        def verified_input() -> os.stat_result | None:
            return self._observe(lambda: checked_transcode_input(input_status))

        def key_for(variant: str) -> str:
            observed = verified_input()
            return media_cache_key(path, observed, variant) if observed is not None else video_cache_key(path, variant)

        verified_input()
        # 存储悬挂断路器: 挂载僵死时 ffmpeg 会以 D 状态挂在输入读取上, 转码
        # 永远不会就绪、客户端只能按 90s 超时整体报错。spawn 前先做有界可读
        # 探针, 存储无响应直接给出可读的失败信息(客户端按普通 4xx 展示)。
        try:
            self._observe(lambda: MEDIA_STORAGE_GUARD.probe_readable(path, check_matroska=True))
        except MediaStorageHang:
            raise ValueError("媒体文件暂时无法读取（存储无响应），请稍后重试") from None
        except MediaStorageBusy:
            raise ValueError("媒体正在准备，请稍后重试") from None
        except (FileNotFoundError, NotADirectoryError, ValueError):
            verified_input()
            raise
        verified_input()
        video_meta = self.video_metadata(path)
        audio_track = requested_audio_track(payload.get("audio_stream"), video_meta)
        audio_stream = audio_track["stream_index"] if audio_track is not None else None
        audio_map = f"0:{audio_stream}" if audio_stream is not None else None
        original_hls = wants_original_hls(payload, video_meta, audio_codec=audio_track["codec"] if audio_track else None)
        if 'software_decode' in payload and type(payload['software_decode']) is not bool:
            raise ValueError('invalid software decoding recovery flag')
        capability = decode_capability(video_meta)
        decode = (self.inputs.hardware.plan(capability) if self.inputs.hardware is not None
                  and not original_hls and payload.get('software_decode') is not True else DecodePlan())
        decoder_codec = str(video_meta.get('codec_name') or '')
        try:
            decode.decoder_args(decoder_codec)
        except HardwareDecodeError:
            decode = DecodePlan()
        source_width = int(video_meta.get("width") or 0) or None
        source_height = (
            int(video_meta.get("height") or infer_video_height_from_name(video["file"].get("name") or path.name) or 0)
            or None
        )
        profile, profile_kind = resolve_transcode_profile(payload.get("profile_id"), source_height)
        if original_hls:
            target_height = int(video_meta['height'])
        elif profile is not None:
            target_height = normalize_transcode_height(profile["height"], source_height)
        else:
            target_height = normalize_transcode_height(
                payload.get("quality_height") or payload.get("height") or payload.get("quality"),
                source_height,
            )
            if profile_kind == "auto":
                # A constrained ladder request without multi-variant support
                # still gets bounded bitrates at the strongest usable tier.
                profile = profile_for_height(min(target_height, 720) or target_height)
        duration = self.video_duration_seconds(path)
        requested_start_time = normalize_transcode_start(
            payload.get("start_time") or payload.get("seek_time") or payload.get("offset"),
            duration,
        )
        start_time = quantize_transcode_start(requested_start_time, self.settings.transcode_segment_seconds)
        if original_hls:
            start_time = 0.0
        subtitle_stream_index: int | None = None
        subtitle_file_path: Path | None = None
        subtitle_codec = ""
        subtitle_id = str(payload.get("subtitle_id") or payload.get("subtitle") or "").strip()
        if subtitle_id:
            selected_subtitle = self.inputs.selected_video_subtitle
            if selected_subtitle is not None:
                subtitle_kind, subtitle_value, subtitle_codec = self._observe(lambda: selected_subtitle(path, subtitle_id))
            elif source_version is not None:
                raise PlaybackSourceChanged()
            else:
                subtitle_kind, subtitle_value, subtitle_codec = self.resolve_subtitle_for_transcode(
                    bangumi_id, episode, file_index, subtitle_id, episode_kind,
                )
            if subtitle_kind == "stream":
                subtitle_stream_index = int(subtitle_value)
            else:
                subtitle_file_path = Path(subtitle_value)
        subtitle_payload_value = payload.get("subtitle_stream")
        if subtitle_payload_value not in (None, "", "none", "off"):
            try:
                requested_stream = int(cast(Any, subtitle_payload_value))
            except (TypeError, ValueError):
                raise ValueError("invalid subtitle stream") from None
            for stream in self.embedded_subtitle_streams(path):
                if int(stream.get("stream_index") or -1) == requested_stream:
                    if not is_image_subtitle_codec(stream.get("codec")):
                        raise ValueError("subtitle stream does not require burned-in playback")
                    subtitle_stream_index = requested_stream
                    subtitle_codec = str(stream.get("codec") or "")
                    break
            if subtitle_stream_index is None:
                raise ValueError("subtitle stream not found for this video")
        source_tiers = probed_source_height_tiers(video_meta)
        native_ceiling = source_tiers[0]["height"] if source_tiers else None
        measured = None
        recipe_reader = self.inputs.software_recipe if payload.get('software_decode') is True else self.inputs.quality_recipe
        # Measured recipes represent the first audio track's delivery cost.
        if (profile_kind == 'auto' and not original_hls and audio_track is None and subtitle_stream_index is None
                and subtitle_file_path is None and recipe_reader is not None):
            selected_reader = recipe_reader
            measured = adaptive_playback(self._observe(lambda: selected_reader(path)), native_ceiling=native_ceiling)
            if measured is not None:
                if measured.recipe.settings.decode != decode:
                    fallback = self.inputs.software_recipe
                    measured = (adaptive_playback(self._observe(lambda: fallback(path)), native_ceiling=native_ceiling)
                                if fallback is not None else None)
                    recipe_reader = fallback
                # Never transplant scores from a software-decoded recipe onto
                # a different decoder. Keep a usable CPU recipe during prep.
                decode = measured.recipe.settings.decode if measured is not None else decode
        multi_variant_tiers: list[dict[str, Any]] = []
        # Missing dimensions can select the fallback ladder for a known
        # silent source. Never advertise an audio stream we didn't map.
        # An absent audio probe alone is not evidence of silence.
        variant_audio = (audio_track is not None or bool(video_meta.get("audio_codec"))
                         or video_meta.get("has_audio") is not False)
        source_height_adaptive = False
        if (profile_kind == "auto" and measured is None and not original_hls
                and subtitle_stream_index is None and subtitle_file_path is None):
            multi_variant_tiers = source_tiers
            source_height_adaptive = bool(source_tiers)
            if source_height_adaptive:
                # The existing two-variant encoder uses one software decode.
                decode = DecodePlan()
        if (
            not multi_variant_tiers
            and not original_hls
            and profile_kind == "auto"
            and self.inputs.quality_recipe is None
            and subtitle_stream_index is None
            and subtitle_file_path is None
            and bool(getattr(self.settings, "transcode_multi_variant", False))
        ):
            multi_variant_tiers = transcode_multi_variant_tiers(source_height)
        subtitle_file_stamp = ""
        subtitle_binding: TranscodeFileBinding | None = None
        if subtitle_file_path is not None and subtitle_stream_index is None:
            style = payload.get("_viewer_subtitle_style") if subtitle_codec in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS else None
            requested_sidecar = subtitle_file_path
            sidecar_inputs, subtitle_file_stamp = self._observe(
                lambda: prepare_transcode_sidecar(self.cache, requested_sidecar, subtitle_id, style))
            subtitle_binding = sidecar_inputs[-1]
            subtitle_file_path = subtitle_binding.path
            input_status["_input_subtitles"] = [item.status_record() for item in sidecar_inputs]
        font_stamp_suffix = ""
        if subtitle_codec in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS:
            font_stamp_suffix = self.cache.font_stamp()

        def transcode_variant_for(bucketed_start: float) -> str:
            # 分片顺序必须与历史会话一致, 否则 key 漂移会让全部既有缓存失配.
            parts = ([ORIGINAL_HLS_POLICY] if original_hls else [measured.cache_prefix] if measured is not None
                     else transcode_variant_prefix(target_height, profile, profile_kind, multi_variant_tiers))
            if source_height_adaptive:
                parts.append("source-height-v1")
            if multi_variant_tiers:
                parts.append(VARIANT_LAYOUT if variant_audio else VARIANT_LAYOUT + "-silent")
            if audio_stream is not None:
                parts.append(f"aud{audio_stream}")
            if bucketed_start > 0.5:
                parts.append(f"s{round(bucketed_start * 1000)}")
            if subtitle_stream_index is not None:
                parts.append(f"sub{subtitle_stream_index}")
            if subtitle_file_stamp:
                parts.append(
                    "subf" + hashlib.sha256(subtitle_file_stamp.encode("utf-8", "surrogateescape")).hexdigest()[:16]
                )
            if font_stamp_suffix:
                parts.append("libass4-" + font_stamp_suffix)
            if decode.fingerprint:
                parts.append('hwdecode-' + decode.fingerprint)
            if (subtitle_stream_index is not None or subtitle_file_path is not None) and not is_image_subtitle_codec(subtitle_codec):
                # The runtime now ships CJK fallback fonts. Preserve old output
                # files, but never reuse text burns made without those glyphs.
                # A later runtime lost CJK fonts and could publish broken cjk1
                # outputs. Preserve them, but rebuild text burns after repair.
                parts.append("cjk2")
            return "-".join(parts)

        mount_cache_suffix = ""

        def cache_variant_for(seconds: float) -> str:
            return transcode_variant_for(seconds) + mount_cache_suffix

        variant = cache_variant_for(start_time)
        key = key_for(variant)
        source_payload = {
            "name": video["file"]["name"],
            "size": int(video["file"]["size"]),
            "duration": duration,
            "start_time": start_time,
            **({"audio_stream": audio_stream} if audio_stream is not None else {}),
        }
        quality_payload = {
            "height": target_height,
            "label": quality_label(target_height),
            "source_height": source_height,
            "source_label": quality_label(source_height),
            "options": video_quality_options(source_height),
        }
        if original_hls:
            quality_payload['packaging'] = 'original-hls'
        if profile_kind == 'auto' and self.inputs.quality_recipe is not None:
            quality_payload['measured'] = {'status': 'unmeasured'} if measured is None else measured.public
        if measured is not None:
            quality_payload['multi_variant'] = [
                {'id': tier.id, 'height': tier.height, 'video_kbps': tier.video_kbps,
                 'audio_kbps': measured.recipe.settings.audio_kbps if measured.recipe.source.has_audio else 0}
                for tier in measured.recipe.encodings if tier.id in {row.id for row in measured.recipe.frontier}]
        if source_height_adaptive:
            quality_payload["source_height_adaptive"] = True
        if multi_variant_tiers:
            quality_payload["multi_variant"] = [
                {
                    "id": tier["id"],
                    "height": tier["height"],
                    "video_kbps": tier["video_kbps"],
                    "audio_kbps": tier["audio_kbps"] if variant_audio else 0,
                }
                for tier in multi_variant_tiers
            ]
        elif profile is not None:
            quality_payload["profile"] = {
                "id": profile["id"],
                "height": profile["height"],
                "video_kbps": profile["video_kbps"],
                "maxrate_kbps": profile["maxrate_kbps"],
                "bufsize_kbits": profile["bufsize_kbits"],
                "audio_kbps": profile["audio_kbps"],
                "encode_policy": TRANSCODE_ENCODE_POLICY_VERSION,
            }
        status = self._read_transcode_status(key)
        mount_source = input_status.get(HLS_MOUNT_SOURCE)
        if mounts is not None and (
            (HLS_MOUNT_SOURCE in status and status[HLS_MOUNT_SOURCE] != mount_source)
            or ((status.get("status") != "idle" or status.get("ready") or self.sessions.read_persisted_status(key))
                and mounts.needs_new_cache(status))
        ):
            # An unidentified historical cache may still be referenced by other
            # clients. Reopen under a distinct key and leave its bytes intact.
            mount_cache_suffix = "-mount-source-v1"
            if mount_source is not None:
                mount_cache_suffix += "-" + mount_source["mount_key"]
            variant = cache_variant_for(start_time)
            key = key_for(variant)
            status = self._read_transcode_status(key)
        partial_cache = finalized_transcode_ends_early(status, duration)
        if not status.get("ready") or partial_cache:
            # Reuse a compatible session first, including when the exact key
            # contains a prematurely finalized playlist.
            reused = find_covering_transcode_session(
                self.settings.transcode_dir,
                path=path,
                variant_for=cache_variant_for,
                position=requested_start_time,
                read_status=self.read_transcode_status,
            )
            if reused is not None:
                verified_input()
                reused["reused_session"] = True
                return reused
        if partial_cache:
            # The rejected playlist may still be in use by other clients.
            # Make one deterministic replacement attempt under a distinct key.
            key = key_for(variant + "-coverage-v1")
            status = self._read_transcode_status(key)
            if finalized_transcode_ends_early(status, duration):
                return {**status, "status": "failed", "ready": False, "error": "兼容播放转码提前结束，请检查媒体源或转码日志"}
        directory, playlist, _status_path, _log_path = self.transcode_paths(key)
        self.cache.ensure_session(key)
        verified_input()
        if status.get("ready"):
            status.update(
                {
                    "ok": True,
                    "source": source_payload,
                    "quality": quality_payload,
                }
            )
            return status
        with self._locked():
            verified_input()
            status = self._read_transcode_status(key)
            if status.get("ready") and not finalized_transcode_ends_early(status, duration):
                status.update(
                    {
                        "ok": True,
                        "source": source_payload,
                        "quality": quality_payload,
                    }
                )
                return status
            proc = self._records.get(key)
            if proc and proc.poll() is None and status.get("status") != "stopping":
                status["status"] = "running"
                status.update(
                    {
                        "ok": True,
                        "source": source_payload,
                        "quality": quality_payload,
                    }
                )
                return status
            active_keys = self.active_keys()
            if key in active_keys:
                if status.get("status") != "stopping":
                    status["status"] = "running"
                    status.update(
                        {
                            "ok": True,
                            "source": source_payload,
                            "quality": quality_payload,
                        }
                    )
                    return status
                now = now_iso()
                return {
                    "ok": True,
                    "key": key,
                    "status": "queued",
                    "ready": False,
                    "queued_at": status.get("queued_at") or now,
                    "updated_at": now,
                    "playlist_url": f"/api/transcode/hls/{key}/index.m3u8",
                    "active_count": len(active_keys),
                    "max_active": self.settings.transcode_max_active,
                    "queue_reason": "当前转码正在释放，播放器会自动等待并重试",
                    "source": source_payload,
                    "quality": quality_payload,
                }
            if len(active_keys) >= self.settings.transcode_max_active:
                now = now_iso()
                queued_status = {
                    "ok": True,
                    "key": key,
                    "status": "queued",
                    "ready": False,
                    "queued_at": status.get("queued_at") or now,
                    "updated_at": now,
                    "playlist_url": f"/api/transcode/hls/{key}/index.m3u8",
                    "active_count": len(active_keys),
                    "max_active": self.settings.transcode_max_active,
                    "queue_reason": "当前实时转码槽位已满，播放器会自动等待并重试",
                    "source": source_payload,
                    "quality": quality_payload,
                }
                self.write_transcode_status(key, queued_status)
                return queued_status
            self.cache.reset_session(key)
            now = now_iso()
            running_status = {
                "ok": True,
                "key": key,
                "status": "running",
                "ready": False,
                "created_at": now,
                "updated_at": now,
                "playlist_url": f"/api/transcode/hls/{key}/index.m3u8",
                "_hls_generation": secrets.token_hex(16),
                "source": source_payload,
                "quality": quality_payload,
                **input_status,
                "encoder": {
                    "codec": "copy" if original_hls else "libx264",
                    "preset": self.settings.transcode_preset,
                    "threads": self.settings.transcode_threads,
                    "segment_seconds": self.settings.transcode_segment_seconds,
                },
            }
            if original_hls:
                running_status['encoder'] = {'codec': 'copy', 'audio_codec': 'copy', 'segment_seconds': self.settings.transcode_segment_seconds}
            elif measured is not None:
                actual = measured.recipe.settings
                running_status['encoder'] = {'codec': 'libx264', 'preset': actual.preset, 'threads': actual.threads,
                    'segment_seconds': actual.segment_seconds, 'encode_policy': actual.fingerprint}
            if decode.backend == 'cuda':
                running_status['_hardware_decode'] = asdict(decode)
                running_status['_hardware_capability'] = capability
            self.write_transcode_status(key, running_status)
            vf = f"scale=-2:'min({target_height},ih)'"
            filter_args = ["-vf", vf]
            video_map = "0:v:0"
            uploaded_fonts = self.cache.font_directory()
            if subtitle_stream_index is not None:
                if is_image_subtitle_codec(subtitle_codec):
                    filter_complex = f"[0:v:0][0:{subtitle_stream_index}]overlay,{vf}[v]"
                else:
                    subtitle_streams = self.embedded_subtitle_streams(path)
                    subtitle_ordinal = next(
                        (
                            index
                            for index, row in enumerate(subtitle_streams)
                            if int(row.get("stream_index") or -1) == subtitle_stream_index
                        ),
                        0,
                    )
                    subtitle_filter = ffmpeg_text_subtitle_filter(
                        path,
                        uploaded_fonts,
                        subtitle_codec,
                        source_width,
                        source_height,
                        stream_ordinal=subtitle_ordinal,
                    )
                    filter_complex = f"[0:v:0]{ffmpeg_subtitle_timeline_chain(subtitle_filter, vf, start_time)}[v]"
                filter_args = ["-filter_complex", filter_complex]
                video_map = "[v]"
            elif subtitle_file_path is not None:
                fonts_dir = (
                    self.ensure_subtitle_font_bundle(path)
                    if subtitle_codec in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS
                    else uploaded_fonts
                )
                subtitle_filter = ffmpeg_text_subtitle_filter(
                    subtitle_file_path,
                    fonts_dir,
                    subtitle_codec,
                    source_width,
                    source_height,
                )
                filter_args = ["-vf", ffmpeg_subtitle_timeline_chain(subtitle_filter, vf, start_time)]
            readrate_args = (
                ["-readrate", str(self.settings.transcode_readrate)] if self.settings.transcode_readrate > 0 else []
            )
            seek_args = ["-ss", f"{start_time:.3f}"] if start_time > 0.5 else []
            keyframe_seconds = str(self.settings.transcode_segment_seconds)
            gop_frames = str(max(24, self.settings.transcode_segment_seconds * 24))
            if original_hls:
                command = original_hls_command(self.settings.ffmpeg_path, path, directory,
                                               self.settings.transcode_segment_seconds, audio_map=audio_map or "0:a:0")
            elif measured is not None:
                command = aligned_variant_command(self.settings.ffmpeg_path, path, directory, measured.recipe,
                                                  source=measured.recipe.source, start_time=start_time,
                                                  decoder_codec=decoder_codec)
                if readrate_args:
                    command[command.index('-i'):command.index('-i')] = readrate_args
            elif multi_variant_tiers:
                # One decode pass, two aligned encodes: split keeps identical
                # timestamps so the master playlist can advertise real ABR.
                split_count = len(multi_variant_tiers)

                def scale_expr(height: int) -> str:
                    return f"scale=-2:'min({height},ih)'"

                chain = ["[0:v:0]split=" + str(split_count) + "".join(f"[s{index}]" for index in range(split_count))]
                for index, tier in enumerate(multi_variant_tiers):
                    chain.append(f"[s{index}]{scale_expr(tier['height'])}[v{index}]")
                filter_args = ["-filter_complex", ";".join(chain)]
                maps: list[str] = []
                encoding_args: list[str] = []
                for index, tier in enumerate(multi_variant_tiers):
                    maps.extend(["-map", f"[v{index}]"])
                    if variant_audio:
                        maps.extend(["-map", audio_map or "0:a:0?"])
                    encoding_args.extend(variant_encoding_options(
                        index, tier, audio=variant_audio, preset=self.settings.transcode_preset,
                        threads=self.settings.transcode_threads, segment_seconds=self.settings.transcode_segment_seconds,
                        source_height_adaptive=source_height_adaptive,
                    ))
                same_height = len({tier["height"] for tier in multi_variant_tiers}) == 1
                var_stream_map = " ".join(
                    f"v:{index}" + (f",a:{index}" if variant_audio else "") + f",name:{tier['height']}p"
                    + ("-low" if same_height and index > 0 else "")
                    for index, tier in enumerate(multi_variant_tiers)
                )
                command = [
                    self.settings.ffmpeg_path,
                    "-hide_banner",
                    "-nostdin",
                    "-y",
                    "-fflags",
                    "+genpts+discardcorrupt",
                    "-threads",
                    str(self.settings.transcode_threads),
                    "-filter_threads",
                    "1",
                    "-filter_complex_threads",
                    "1",
                    *readrate_args,
                    *seek_args,
                    "-i",
                    str(path),
                    *filter_args,
                    *maps,
                    "-sn",
                    "-dn",
                    *encoding_args,
                    "-max_muxing_queue_size",
                    "2048",
                    "-avoid_negative_ts",
                    "make_zero",
                    "-f",
                    "hls",
                    "-hls_time",
                    str(self.settings.transcode_segment_seconds),
                    "-hls_list_size",
                    "0",
                    "-hls_playlist_type",
                    "event",
                    "-hls_flags",
                    "independent_segments+temp_file",
                    "-var_stream_map",
                    var_stream_map,
                    "-master_pl_name",
                    "index.m3u8",
                    "-hls_segment_filename",
                    str(directory / "seg_%v_%05d.ts"),
                    str(directory / "stream_%v.m3u8"),
                ]
            else:
                encoder_rate_args: list[str]
                audio_bitrate = "160k"
                if profile is not None and profile_kind != "legacy":
                    # Bounded VBV ladder: average and peak bitrate stay within
                    # the declared tier so weak-network clients can trust it.
                    encoder_rate_args = [
                        "-b:v",
                        f"{profile['video_kbps']}k",
                        "-maxrate",
                        f"{profile['maxrate_kbps']}k",
                        "-bufsize",
                        f"{profile['bufsize_kbits']}k",
                    ]
                    audio_bitrate = f"{profile['audio_kbps']}k"
                else:
                    encoder_rate_args = ["-crf", "24"]
                command = [
                    self.settings.ffmpeg_path,
                    "-hide_banner",
                    "-nostdin",
                    "-y",
                    "-fflags",
                    "+genpts+discardcorrupt",
                    "-threads",
                    str(self.settings.transcode_threads),
                    "-filter_threads",
                    "1",
                    "-filter_complex_threads",
                    "1",
                    *readrate_args,
                    *seek_args,
                    "-i",
                    str(path),
                    *filter_args,
                    "-map",
                    video_map,
                    "-map",
                    audio_map or "0:a:0?",
                    "-sn",
                    "-dn",
                    "-c:v",
                    "libx264",
                    "-preset",
                    self.settings.transcode_preset,
                    "-tune",
                    "zerolatency",
                    *encoder_rate_args,
                    "-pix_fmt",
                    "yuv420p",
                    "-profile:v",
                    "main",
                    "-level",
                    "4.1",
                    "-threads",
                    str(self.settings.transcode_threads),
                    "-g",
                    gop_frames,
                    "-keyint_min",
                    gop_frames,
                    "-sc_threshold",
                    "0",
                    "-force_key_frames",
                    f"expr:gte(t,n_forced*{keyframe_seconds})",
                    "-x264-params",
                    f"threads={self.settings.transcode_threads}",
                    "-c:a",
                    "aac",
                    "-b:a",
                    audio_bitrate,
                    "-ac",
                    "2",
                    "-ar",
                    "48000",
                    "-af",
                    "aresample=async=1:first_pts=0",
                    "-max_muxing_queue_size",
                    "2048",
                    "-avoid_negative_ts",
                    "make_zero",
                    "-f",
                    "hls",
                    "-hls_time",
                    str(self.settings.transcode_segment_seconds),
                    "-hls_list_size",
                    "0",
                    # A growing manifest must declare EVENT so players do not
                    # treat the tail as a live edge; completion adds ENDLIST.
                    "-hls_playlist_type",
                    "event",
                    "-hls_flags",
                    "independent_segments+temp_file",
                    "-hls_segment_filename",
                    str(directory / "seg_%05d.ts"),
                    str(playlist),
                ]
            if measured is not None:
                reader = recipe_reader
                if reader is None or self._observe(lambda: reader(path)) != measured.recipe:
                    running_status.update(status='failed', ready=False, error='measured playback source or encoder changed')
                    self.write_transcode_status(key, running_status)
                    raise ValueError('measured playback source or encoder changed')
            def authorize_input_process() -> None:
                verified_input()
                self.authorize_process()

            authorize = authorize_input_process if input_status else self.authorize_process
            source_options: _SourceSpawnOptions = {"source_binding": TranscodeInputBinding(
                path, tuple(version),
                embedded_text_subtitles=subtitle_stream_index is not None and not is_image_subtitle_codec(subtitle_codec),
            )} if version is not None else {}
            if subtitle_binding is not None:
                source_options["subtitle_binding"] = subtitle_binding
            spawned = None
            try:
                if decode.backend == 'cuda':
                    if measured is None:
                        command[command.index('-i'):command.index('-i')] = decode.decoder_args(decoder_codec)
                    handle = self.processes.spawn(key, command, authorize=authorize, decode=decode, **source_options)
                else:
                    handle = self.processes.spawn(key, command, authorize=authorize, **source_options)
                spawned = handle
                verified_input()
                self.register_owned(handle)
                running_status["pid"] = handle.pid
                identity = self.restarts.capture(key, handle.pid, handle.generation)
                if identity is not None:
                    running_status["_process_identity"] = identity.to_payload()
                    with self._generation_lock:
                        self._identities[key] = identity
                if os.name == "posix":
                    running_status["pgid"] = handle.pid
                self.write_transcode_status(key, running_status)
                configuration = self.settings

                def watch_configured() -> None:
                    binding = self._session_configuration.set(configuration)
                    try:
                        self._watch(
                            handle, hardware_status=running_status if decode.backend == 'cuda' else None,
                            input_status=input_status,
                        )
                    finally:
                        self._session_configuration.reset(binding)

                def watch() -> None:
                    try:
                        Context().run(watch_configured)
                    finally:
                        with self._registry_lock:
                            self._watchers.pop(handle.generation, None)

                thread = threading.Thread(target=watch, name=f"ab-hls-{key[:8]}", daemon=True)
                with self._registry_lock:
                    self._watchers[handle.generation] = thread
                try:
                    thread.start()
                except BaseException:
                    with self._registry_lock:
                        self._watchers.pop(handle.generation, None)
                    raise
            except BaseException as error:
                if spawned is not None:
                    with suppress(Exception):
                        self._dispose_unreturned(spawned)
                if isinstance(error, (TranscodeInputChanged, TranscodeInputUnavailable)):
                    reject_transcode_input(running_status, error)
                    self.write_transcode_status(key, running_status)
                raise
        deadline = time.time() + 1.2
        while time.time() < deadline:
            status = self._read_transcode_status(key)
            if status.get("ready") or status.get("status") == "failed":
                return status
            self.execution.wait(0.4)
        return self._read_transcode_status(key)
