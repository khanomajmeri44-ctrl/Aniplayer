"""Bounded media I/O, shared by modern services and the compatibility core."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import math
import os
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from .capabilities.external import ExecutionControl
from .file_identity import FileVersion, media_file_version
from .matroska_text import (
    CONTAINER_TRUNCATION_SUFFIXES,
    extract_matroska_text,
    media_container_is_truncated,
)
from .media_input import MediaInputChanged, bind_media_command
from .media_storage_roots import storage_root
from .rules.smb_locations import open_linux_mount_root, stat_linux_mount_root
from .subtitle_observation import observe_subtitle

_LOG = logging.getLogger("uvicorn.error.media_storage")


class SubtitleSnapshotChanged(ValueError):
    def __init__(self, *, video: bool = False) -> None:
        super().__init__("字幕关联的片源已变化，请重新选择" if video else "字幕文件已变化，请重新选择字幕")


class MediaStorageHang(RuntimeError):
    """An actual operation exceeded its deadline, or its root is cooling down."""


class MediaStorageBusy(RuntimeError):
    """A healthy operation still owns the file; waiting exceeded our budget."""


class MediaStorage(Protocol):
    def probe_readable(self, path: Path | str, timeout: float = 12.0) -> None: ...
    def run_probe(self, cmd: list[str], path: Path | str,
                  timeout: float | None = None) -> subprocess.CompletedProcess[bytes]: ...
    def stat_path(self, path: Path | str, *, follow_symlinks: bool = True,
                  timeout: float | None = None) -> os.stat_result: ...
    def resolve_path(self, path: Path | str, *, strict: bool = False,
                     timeout: float | None = None) -> Path: ...
    def run_thumbnail(self, cmd: list[str], path: Path | str, *, temporary: Path,
                      timeout: float) -> subprocess.CompletedProcess[bytes]: ...


@dataclass
class _Flight:
    operation: tuple[str, ...]
    deadline: float
    done: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: BaseException | None = None
    timed_out: bool = False
    opens_root: bool = True
    root: str = ""
    budget: float = 0
    watchdog: threading.Timer | None = None


class MediaStorageGuard:
    """Retain one producer per file/lane, even after an unkillable timeout.

    Identical operations share their result. Different operations wait at most
    their own budget for the owner, then receive Busy rather than poisoning the
    whole root. Only the owner's I/O deadline opens the circuit. Subprocess
    cleanup may itself hang in CIFS D state, so caller deadlines use daemon
    threads and never wait for process termination. Short stat/resolve/head
    probes have one independent lane per file. Full subtitle work has at most
    two producers across files; its processing deadline retains the owner but
    does not diagnose a whole-root storage failure.
    """

    RECOVERY_DELAY = 2.0
    RECOVERY_TIMEOUT = 1.0
    _RECOVERY_OPERATIONS = frozenset({"stat", "resolve", "read", "transcode-cache-resolve",
                                      "transcode-cache-is-file", "transcode-cache-size"})

    def __init__(self, probe_timeout: float = 8.0, root_cooldown: float = 300.0) -> None:
        self._probe_timeout = probe_timeout
        self._root_cooldown = root_cooldown
        self._lock = threading.Lock()
        self._blocked_until: dict[str, float] = {}
        self._retry_after: dict[str, float] = {}
        self._recovering: dict[str, _Flight] = {}
        self._inflight: dict[str, _Flight] = {}
        self._metadata_inflight: dict[str, _Flight] = {}

    @staticmethod
    def root_key(path: Path | str) -> str:
        return storage_root(path)

    def check_blocked(self, path: Path | str) -> bool:
        with self._lock:
            return self._circuit_open(self.root_key(path), time.monotonic())

    def note_success(self, path: Path | str) -> None:
        with self._lock:
            root = self.root_key(path)
            self._blocked_until.pop(root, None)
            self._retry_after.pop(root, None)

    def _hung(self, root: str) -> bool:
        return any(item.timed_out and item.opens_root and item.root == root
                   for pool in (self._inflight, self._metadata_inflight) for item in pool.values())

    def _circuit_open(self, root: str, now: float) -> bool:
        if root not in self._blocked_until:
            return False
        if now < self._blocked_until[root] or root in self._recovering or self._hung(root):
            return True
        self._blocked_until.pop(root, None)
        self._retry_after.pop(root, None)
        return False

    def _trip(self, root: str, flight: _Flight) -> None:
        first = not flight.timed_out
        flight.timed_out = True
        if flight.opens_root:
            now = time.monotonic()
            self._blocked_until[root] = now + self._root_cooldown
            self._retry_after.setdefault(root, now + self.RECOVERY_DELAY)
            if first:
                kind = ''.join(c for c in flight.operation[0] if c.isalnum() or c in '-_')[:64]
                _LOG.warning('Media storage circuit opened root=%s operation=%s budget_s=%.3f recovery=%s',
                             hashlib.sha256(root.encode()).hexdigest()[:12], kind, flight.budget,
                             self._recovering.get(root) is flight)

    def _run(self, path: Path | str, operation: tuple[str, ...],
             timeout: float, execute: Callable[[], Any],
             checkpoint: Callable[[], None] | None = None, *, trip_root_on_timeout: bool = True) -> Any:
        path_key, root_key = str(path), self.root_key(path)
        pool = self._metadata_inflight if operation[0] in {"stat", "resolve", "read"} else self._inflight
        wait_deadline = time.monotonic() + timeout
        while True:
            if checkpoint is not None:
                checkpoint()
            with self._lock:
                now = time.monotonic()
                flight = pool.get(path_key)
                recovering = False
                if self._circuit_open(root_key, now):
                    current_recovery = self._recovering.get(root_key)
                    if (operation[0] not in self._RECOVERY_OPERATIONS
                            or now < self._retry_after.get(root_key, 0) or self._hung(root_key)
                            # Never borrow an older producer's longer budget.
                            # Join only this root's already-owned recovery.
                            or current_recovery is not flight):
                        raise MediaStorageHang("媒体存储处于超时冷却期")
                    recovering = True
                    wait_deadline = min(wait_deadline, now + self.RECOVERY_TIMEOUT)
                owner = flight is None
                if flight is None:
                    if operation[0] == "subtitle" and sum(
                        item.operation[0] == "subtitle" for item in self._inflight.values()
                    ) >= 2:
                        raise MediaStorageBusy("字幕正在准备，请稍后重试")
                    budget = min(timeout, self.RECOVERY_TIMEOUT) if recovering else timeout
                    flight = _Flight(operation, now + budget, opens_root=trip_root_on_timeout and operation[0] != "subtitle",
                                     root=root_key, budget=budget)
                    pool[path_key] = flight
                elif flight.timed_out:
                    raise MediaStorageHang("媒体存储探测超时后仍未结束")
                if recovering:
                    self._recovering[root_key] = flight
            assert flight is not None
            if owner:
                try:
                    if checkpoint is not None:
                        checkpoint()
                except BaseException:
                    with self._lock:
                        # A different caller may already be waiting on this
                        # reserved flight. Wake it to retry its own operation,
                        # without exporting this caller's cancellation error.
                        flight.operation = ("aborted-before-start",)
                        pool.pop(path_key, None)
                        if self._recovering.get(root_key) is flight:
                            self._recovering.pop(root_key, None)
                        flight.done.set()
                    raise
                def worker(current: _Flight) -> None:
                    result, error = None, None
                    try:
                        result = execute()
                    except BaseException as exc:
                        error = exc
                    with self._lock:
                        current.result, current.error = result, error
                        if current.opens_root and isinstance(error, subprocess.TimeoutExpired):
                            self._trip(root_key, current)
                        pool.pop(path_key, None)
                        recovery = self._recovering.get(root_key) is current
                        if recovery:
                            self._recovering.pop(root_key, None)
                            self._retry_after[root_key] = time.monotonic() + self.RECOVERY_DELAY
                            if error is not None:
                                _LOG.warning('Media storage recovery deferred root=%s error_type=%s',
                                             hashlib.sha256(root_key.encode()).hexdigest()[:12], type(error).__name__[:64])
                        if error is None and (current.timed_out or recovery) and current.opens_root and not self._hung(root_key):
                            self._blocked_until.pop(root_key, None)
                            self._retry_after.pop(root_key, None)
                            if recovery:
                                _LOG.info('Media storage circuit recovered root=%s', hashlib.sha256(root_key.encode()).hexdigest()[:12])
                        if current.watchdog is not None:
                            current.watchdog.cancel()
                        current.done.set()

                thread = threading.Thread(target=worker, args=(flight,), name="media-storage-probe", daemon=True)
                try:
                    if checkpoint is not None:
                        # A canceled caller may leave while CIFS I/O is still
                        # unkillable. The producer must retain its deadline,
                        # independently of every caller's execution context.
                        def expire_cancellable(current: _Flight) -> None:
                            with self._lock:
                                if not current.done.is_set():
                                    self._trip(root_key, current)
                        flight.watchdog = threading.Timer(max(0.0, flight.deadline - time.monotonic()), expire_cancellable, args=(flight,))
                        flight.watchdog.daemon = True
                        flight.watchdog.start()
                    thread.start()
                except BaseException as launch_error:
                    with self._lock:
                        if flight.watchdog is not None:
                            flight.watchdog.cancel()
                        flight.error = launch_error
                        flight.done.set()
                        pool.pop(path_key, None)
                        if self._recovering.get(root_key) is flight:
                            self._recovering.pop(root_key, None)
                    raise
            remaining = max(0.0, min(wait_deadline, flight.deadline) - time.monotonic())
            if checkpoint is None:
                flight.done.wait(remaining)
            else:
                caller_deadline = time.monotonic() + remaining
                while not flight.done.is_set():
                    checkpoint()
                    remaining = caller_deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    flight.done.wait(min(0.05, remaining))
                checkpoint()
            with self._lock:
                # Completion and deadline publication share a lock: a late
                # successful probe cannot leave a newly marked stale cooldown.
                if not flight.done.is_set():
                    if time.monotonic() >= flight.deadline:
                        self._trip(root_key, flight)
                        raise MediaStorageHang("媒体存储探测未在期限内返回")
                    if owner:
                        # The queue consumed part of this caller's budget.
                        # Its I/O still has a full operation deadline. Publish
                        # any later genuine hang even after the caller leaves.
                        def expire(current: _Flight) -> None:
                            with self._lock:
                                if not current.done.is_set():
                                    self._trip(root_key, current)
                        flight.watchdog = threading.Timer(max(0, flight.deadline - time.monotonic()), expire, args=(flight,))
                        flight.watchdog.daemon = True
                        flight.watchdog.start()
                    raise MediaStorageBusy("媒体正在准备，请稍后重试")
                if flight.timed_out:
                    raise MediaStorageHang("媒体存储探测未在期限内返回")
                same_operation = flight.operation == operation
                result, error = flight.result, flight.error
            if same_operation:
                if error is not None:
                    raise error
                return result
            # A metadata result is not a readability result, and a subtitle
            # command must not reuse the result of a different ffprobe command.
            if time.monotonic() >= wait_deadline:
                raise MediaStorageBusy("媒体正在准备，请稍后重试")

    def run_probe(self, cmd: list[str], path: Path | str,
                  timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
        deadline = self._probe_timeout if timeout is None else timeout
        return cast(subprocess.CompletedProcess[bytes], self._run(
            path, ("command", *cmd), deadline,
            lambda: subprocess.run(cmd, capture_output=True, timeout=deadline, check=False)))

    def run_playback_inspection(
        self, cmd: list[str], path: Path | str, *, timeout: float, version: FileVersion | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        # Keep a bounded slot for checking the input after a reaped ffprobe
        # times out. An unkillable child or a hanging read still trips _run's
        # storage circuit at its original deadline.
        command_deadline = time.monotonic() + timeout - min(1.0, timeout / 2)

        def inspect() -> subprocess.CompletedProcess[bytes]:
            with bind_media_command(cmd, Path(path), -1, version) as (args, descriptors):
                remaining = command_deadline - time.monotonic()
                if remaining <= 0:
                    raise MediaStorageBusy("媒体信息探测超时，请稍后重试")
                try:
                    return subprocess.run(args, capture_output=True, timeout=remaining, check=False, pass_fds=descriptors)
                except subprocess.TimeoutExpired as error:
                    try:
                        if descriptors:
                            os.pread(descriptors[0], 1, 0)
                        else:
                            self._read_first_byte(path)
                    except OSError:
                        raise error from None
                    _LOG.info("Playback inspection timed out on a readable source")
                    raise MediaStorageBusy("媒体信息探测超时，请稍后重试") from error

        return cast(subprocess.CompletedProcess[bytes], self._run(
            path, ("playback-inspection", *cmd, repr(version)), timeout, inspect))

    def run_thumbnail(self, cmd: list[str], path: Path | str, *, temporary: Path,
                      timeout: float) -> subprocess.CompletedProcess[bytes]:
        # The only deletable output is the caller's explicitly owned temporary
        # JPEG. Input files and published cache files are never cleanup targets.
        if (not cmd or cmd[-1] != str(temporary) or Path(path) == temporary
                or not temporary.name.startswith(".") or not temporary.name.endswith(".tmp.jpg")):
            raise ValueError("invalid thumbnail temporary output")
        deadline = time.monotonic() + timeout
        def render() -> subprocess.CompletedProcess[bytes]:
            try:
                return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                      timeout=timeout, check=False)
            except subprocess.TimeoutExpired as exc:
                # A terminated renderer is a failed thumbnail command, not
                # evidence that the source filesystem is unresponsive. Keep
                # the original timed seek fallback available on healthy media.
                return subprocess.CompletedProcess(cmd, 1, b"", exc.stderr or b"")
            finally:
                # A D-state producer may finish after the waiting caller has
                # left. Remove its late temporary output in the producer itself.
                if time.monotonic() >= deadline:
                    with contextlib.suppress(OSError):
                        temporary.unlink(missing_ok=True)
        return cast(subprocess.CompletedProcess[bytes], self._run(
            path, ("thumbnail", *cmd), timeout, render))
    def run_subtitle(
        self, path: Path, *, index: int, format: str, ffmpeg: str, timeout: float,
        execution: ExecutionControl | None = None, version: FileVersion | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if (not path.is_absolute() or isinstance(index, bool) or not isinstance(index, int) or index < 0
                or format not in {"ass", "srt", "webvtt"} or not ffmpeg
                or isinstance(timeout, bool) or not math.isfinite(timeout) or not 0 < timeout <= 180):
            raise ValueError("invalid subtitle extraction request")
        command = [ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", f"0:{index}",
                   "-c:s", "copy" if format in {"ass", "srt"} else "webvtt", "-f", format, "pipe:1"]
        deadline = time.monotonic() + timeout

        def ffmpeg_extract(args: list[str], descriptors: tuple[int, ...] = ()) -> subprocess.CompletedProcess[bytes]:
            if deadline <= time.monotonic():
                raise ValueError("内封字幕提取超时，请稍后重试")
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=descriptors)
            buffers: list[bytearray] = [bytearray(), bytearray()]
            oversized, read_error = threading.Event(), []

            def drain(pipe: Any, target: bytearray, limit: int, enforce: bool) -> None:
                try:
                    while chunk := pipe.read(64 * 1024):
                        available = max(0, limit + 1 - len(target))
                        target.extend(chunk[:available])
                        if enforce and len(target) > limit:
                            oversized.set()
                            break
                except Exception as error:
                    read_error.append(error)
                finally:
                    pipe.close()

            readers = [threading.Thread(target=drain, args=(process.stdout, buffers[0], 16 * 1024 * 1024, True), daemon=True),
                       threading.Thread(target=drain, args=(process.stderr, buffers[1], 64 * 1024, False), daemon=True)]
            try:
                for reader in readers:
                    reader.start()
                while process.poll() is None:
                    if oversized.is_set():
                        raise ValueError("内封字幕数据过大")
                    if time.monotonic() >= deadline:
                        raise ValueError("内封字幕提取超时，请稍后重试")
                    time.sleep(0.01)
                for reader in readers:
                    reader.join(max(0.0, deadline - time.monotonic()))
                if any(reader.is_alive() for reader in readers):
                    raise ValueError("内封字幕提取超时，请稍后重试")
                if oversized.is_set():
                    raise ValueError("内封字幕数据过大")
                if read_error:
                    raise read_error[0]
                return subprocess.CompletedProcess(command, process.returncode, bytes(buffers[0]), bytes(buffers[1]))
            finally:
                if process.poll() is None:
                    with contextlib.suppress(OSError):
                        process.kill()
                # The outer flight bounds even an unkillable CIFS process; the
                # producer retains its flight until cleanup actually completes.
                process.wait()

        def native_extract() -> bytes | None:
            if version is None:
                return extract_matroska_text(path, index=index, format=format, deadline=deadline)
            return extract_matroska_text(path, index=index, format=format, deadline=deadline, version=version)

        def extract() -> subprocess.CompletedProcess[bytes]:
            try:
                text = observe_subtitle('native', path, native_extract)
                if text is not None:
                    return subprocess.CompletedProcess(command, 0, text, b'')
                with bind_media_command(command, path, 5, version) as (args, descriptors):
                    return ffmpeg_extract(args, descriptors)
            except MediaInputChanged as error:
                if version is None:
                    raise
                raise SubtitleSnapshotChanged(video=True) from error

        operation = ("subtitle", *command, repr(version))
        return observe_subtitle('guarded_extraction', path, lambda: cast(subprocess.CompletedProcess[bytes], self._run(
            path, operation, timeout, extract, execution.checkpoint if execution else None)))

    def run_font_bundle(
        self, cmd: list[str], path: Path | str, *, staging: Path, timeout: float, version: FileVersion | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        # Only the explicitly owned hidden staging directory may be removed.
        tail = ["-i", str(path), "-t", "0", "-f", "null", "-"]
        pairs = cmd[5:-7]
        valid_pairs = bool(pairs) and len(pairs) % 2 == 0 and all(
            argument.startswith("-dump_attachment:") and argument.removeprefix("-dump_attachment:").isdigit()
            for argument in pairs[::2])
        targets = [Path(target) for target in pairs[1::2]]
        if (not staging.name.startswith(".") or not staging.name.endswith(".tmp")
                or Path(path) == staging or not valid_pairs
                or cmd[1:5] != ["-nostdin", "-hide_banner", "-loglevel", "error"] or cmd[-7:] != tail
                or any(target.parent != staging or not target.name.startswith("att-") for target in targets)):
            raise ValueError("invalid font bundle staging output")
        deadline = time.monotonic() + timeout
        def render() -> subprocess.CompletedProcess[bytes]:
            try:
                with bind_media_command(cmd, Path(path), -6, version) as (args, descriptors):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return subprocess.CompletedProcess(cmd, 1, b"", b"font extraction deadline expired")
                    return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                          timeout=remaining, check=False, pass_fds=descriptors)
            except subprocess.TimeoutExpired as exc:
                return subprocess.CompletedProcess(cmd, 1, b"", exc.stderr or b"")
            finally:
                if time.monotonic() >= deadline:
                    with contextlib.suppress(OSError):
                        shutil.rmtree(staging)
        return cast(subprocess.CompletedProcess[bytes], self._run(
            path, ("font-bundle", *cmd, repr(version)), timeout, render))

    def list_subtitle_paths(self, root: Path, *, execution: ExecutionControl | None = None,
                            timeout: float = 8) -> tuple[Path, ...]:
        if not root.is_absolute():
            raise ValueError("invalid subtitle directory")
        return cast(tuple[Path, ...], self._run(root, ("subtitle-directory",), timeout,
                    lambda: tuple(root.iterdir()), execution.checkpoint if execution else None))

    def read_subtitle_bytes(
        self, path: Path, root: Path, *, execution: ExecutionControl | None = None, timeout: float = 8,
        version: FileVersion | None = None,
    ) -> bytes:
        if not root.is_absolute() or not path.is_absolute():
            raise ValueError("字幕路径越界")

        def resolved_subtitle(parent: Path) -> Path:
            try:
                resolved = path.resolve(strict=True)
            except RuntimeError:
                # Python 3.12 raises RuntimeError for a cyclic symlink.
                if version is not None:
                    raise SubtitleSnapshotChanged from None
                raise
            if not resolved.is_relative_to(parent):
                if version is not None:
                    raise SubtitleSnapshotChanged
                raise ValueError("字幕路径越界")
            return resolved

        def read() -> bytes:
            try:
                parent = root.resolve(strict=True)
                target = resolved_subtitle(parent)
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                descriptor = os.open(target, flags)
            except OSError as error:
                if version is not None and error.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
                    raise SubtitleSnapshotChanged from None
                raise
            with os.fdopen(descriptor, "rb") as handle:
                identity = os.fstat(handle.fileno())
                if not stat.S_ISREG(identity.st_mode):
                    if version is not None:
                        raise SubtitleSnapshotChanged
                    raise ValueError("invalid subtitle file")
                observed = media_file_version(identity)
                if version is not None and version != observed:
                    raise SubtitleSnapshotChanged

                def validate() -> None:
                    try:
                        current = resolved_subtitle(parent)
                        current_version = media_file_version(current.lstat())
                    except OSError as error:
                        if error.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
                            raise SubtitleSnapshotChanged from None
                        raise
                    if current != target or current_version != observed:
                        raise SubtitleSnapshotChanged

                validate()
                content = handle.read(identity.st_size + 1)
                if len(content) != identity.st_size or media_file_version(os.fstat(handle.fileno())) != observed:
                    raise SubtitleSnapshotChanged
                validate()
                return content

        # A request for a new version must never join a read of the old one.
        operation = ("subtitle-read", str(root), repr(version))
        return cast(bytes, self._run(path, operation, timeout, read, execution.checkpoint if execution else None))

    @staticmethod
    def _read_first_byte(path: Path | str) -> None:
        with open(path, "rb") as handle:
            handle.read(1)

    _MATROSKA_SUFFIXES = CONTAINER_TRUNCATION_SUFFIXES

    def probe_readable(self, path: Path | str, timeout: float = 12.0, *, check_matroska: bool = False) -> None:
        # Matroska/WebM 与 MP4/M4V/MOV 均做容器级截断预拒, 避免损坏源进入转码/播放。
        suffix = Path(path).suffix.lower()
        if not check_matroska or suffix not in self._MATROSKA_SUFFIXES:
            self._run(path, ("read",), timeout, lambda: self._read_first_byte(path))
            return

        def truncated() -> bool:
            with open(path, "rb", buffering=0) as handle:
                return media_container_is_truncated(handle, suffix)

        if self._run(path, ("read", "matroska"), timeout, truncated):
            raise ValueError("源文件不完整，请重新取回完整的媒体文件")

    def stat_path(self, path: Path | str, *, follow_symlinks: bool = True,
                  timeout: float | None = None) -> os.stat_result:
        deadline = self._probe_timeout if timeout is None else timeout
        return cast(os.stat_result, self._run(
            path, ("stat", str(follow_symlinks)), deadline,
            lambda: Path(path).stat(follow_symlinks=follow_symlinks)))

    def album_tracks(self, base: Path, read: Callable[[], list[Path]]) -> list[Path]:
        return cast(list[Path], self._run(base, ("read", "album-tracks"), self._probe_timeout, read))

    def stat_mount_root(self, path: Path, mount_id: str) -> os.stat_result:
        return cast(os.stat_result, self._run(
            path, ("stat", "mount-root", mount_id), self._probe_timeout,
            lambda: stat_linux_mount_root(path, mount_id)))

    def directory_permissions(self, path: Path) -> tuple[bool, bool]:
        def check() -> tuple[bool, bool]:
            if not stat.S_ISDIR(path.stat().st_mode):
                return False, False
            return os.access(path, os.R_OK | os.X_OK), os.access(path, os.W_OK | os.X_OK)

        return cast(tuple[bool, bool], self._run(path, ("directory-permissions",), self._probe_timeout, check))

    def inspect_mount_root(
        self, path: Path, mount_id: str, timeout: float, inspect: Callable[[int], bool], *, write: bool = False,
    ) -> bool:
        def operation() -> bool:
            with open_linux_mount_root(path, mount_id) as descriptor:
                return inspect(descriptor)

        key = ("smb-write-probe", mount_id) if write else ("stat", "smb-access", mount_id)
        return cast(bool, self._run(path, key, timeout, operation, trip_root_on_timeout=False))

    def resolve_path(self, path: Path | str, *, strict: bool = False,
                     timeout: float | None = None) -> Path:
        deadline = self._probe_timeout if timeout is None else timeout
        return cast(Path, self._run(path, ("resolve", str(strict)), deadline,
                                   lambda: Path(path).resolve(strict=strict)))


MEDIA_STORAGE_GUARD = MediaStorageGuard()
