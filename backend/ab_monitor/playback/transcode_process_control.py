"""Owned native process handles; cached PIDs cannot authorize termination."""

from __future__ import annotations

import contextlib
import math
import os
import re
import secrets
import signal
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from contextvars import Context, copy_context
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard, MediaStorageHang
from .hardware_policy import DecodePlan
from .transcode_input import TranscodeFileBinding
from .transcode_input_fds import TranscodeInputBinding, bind_transcode_input, supports_transcode_input_binding
from .transcode_owned_groups import OwnedTranscodeProcessGroup


def require_process_phase() -> None:
    if EXTERNAL_EXECUTION_CHECK.get() is not None:
        raise RuntimeError("Scoped transcode process control requires a phase")


@dataclass(frozen=True, slots=True)
class TranscodeProcessHandle:
    key: str
    generation: str
    pid: int


class TranscodeProcessControl(Protocol):
    def spawn(
        self, key: str, command: Sequence[str], *, authorize: Callable[[], None] = require_process_phase,
        decode: DecodePlan | None = None,
        source_binding: TranscodeInputBinding | None = None,
        subtitle_binding: TranscodeFileBinding | None = None,
    ) -> TranscodeProcessHandle: ...
    def poll(self, handle: TranscodeProcessHandle) -> int | None: ...
    def stop(
        self, handle: TranscodeProcessHandle, *, authorize: Callable[[], None] = require_process_phase
    ) -> bool: ...
    def wait(self, handle: TranscodeProcessHandle, *, timeout: float) -> int: ...
    def active_handles(self) -> tuple[TranscodeProcessHandle, ...]: ...


@dataclass
class _OwnedProcess:
    handle: TranscodeProcessHandle
    process: subprocess.Popen[bytes]
    log: IO[bytes]
    owns_group: bool
    group: OwnedTranscodeProcessGroup | None = None
    mutex: Any = field(default_factory=threading.RLock)


class NativeTranscodeProcessControl:
    """Only actual child handles can reach wait or a signal syscall.

    Restart adoption is a separate authority. Status pid/pgid and lookalike
    cmdlines never grant this port permission to stop a foreign process.
    All operations that may touch cache storage use a bounded caller wait.
    A late native spawn cleans up its own child before releasing its slot.
    """

    def __init__(
        self,
        *,
        executable: Callable[[], str],
        directory: Callable[[], Path],
        execution: ExecutionControl | None = None,
        guard: MediaStorageGuard = MEDIA_STORAGE_GUARD,
        timeout: float = 8.0,
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("invalid process control timeout")
        self.executable = executable
        self.directory = directory
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.guard, self.timeout = guard, timeout
        self._mutex = threading.RLock()
        self._entries: dict[str, _OwnedProcess] = {}
        self._launching: set[str] = set()
        self._retired: OrderedDict[int, tuple[TranscodeProcessHandle, int, bool]] = OrderedDict()

    def _entry(self, handle: TranscodeProcessHandle) -> _OwnedProcess | None:
        with self._mutex:
            entry = self._entries.get(handle.key)
            return entry if entry is not None and entry.handle is handle else None

    def _bounded(
        self, key: str, operation: str, action: Callable[[Callable[[], None]], Any], *,
        trip_root_on_timeout: bool = True,
    ) -> Any:
        self.execution.checkpoint()
        context, abandoned = copy_context(), threading.Event()
        nonce = secrets.token_hex(16)
        deadline = time.monotonic() + self.timeout

        def check() -> None:
            self.execution.checkpoint()
            if abandoned.is_set() or time.monotonic() >= deadline:
                raise MediaStorageHang("转码进程操作等待超时")

        try:
            value = self.guard._run(
                Path(self.directory()) / key / ".process-control",
                (operation, nonce),
                self.timeout,
                lambda: context.run(action, check),
                self.execution.checkpoint,
                trip_root_on_timeout=trip_root_on_timeout,
            )
            self.execution.checkpoint()
            return value
        except BaseException:
            abandoned.set()
            self.execution.checkpoint()
            raise

    def _retire(self, entry: _OwnedProcess, code: int) -> None:
        # Called under entry.mutex, never under the registry mutex.
        if entry.group is not None:
            with contextlib.suppress(OSError):
                entry.group.close()
        with contextlib.suppress(OSError):
            entry.log.close()
        with self._mutex:
            if self._entries.get(entry.handle.key) is entry:
                self._entries.pop(entry.handle.key, None)
            self._retired[id(entry.handle)] = (entry.handle, code, entry.log.closed)
            while len(self._retired) > 128:
                self._retired.popitem(last=False)

    def poll(self, handle: TranscodeProcessHandle) -> int | None:
        self.execution.checkpoint()
        code: int | None
        entry = self._entry(handle)
        if entry is None:
            with self._mutex:
                retired = self._retired.get(id(handle))
                if retired is None or retired[0] is not handle:
                    raise ValueError("unowned transcode process handle")
                code = retired[1]
            self.execution.checkpoint()
            return code
        # Popen.poll is a nonblocking waitpid observation. An active child has
        # no storage work to delegate; a concurrent stop is conservatively
        # active until it releases the owned handle. Log retirement still runs
        # through the bounded producer below when the child has actually exited.
        if not entry.mutex.acquire(blocking=False):
            self.execution.checkpoint()
            return None
        try:
            code = entry.process.poll()
        finally:
            entry.mutex.release()
        self.execution.checkpoint()
        if code is None:
            return None

        def read(check: Callable[[], None]) -> int | None:
            check()
            observed_code: int | None
            entry = self._entry(handle)
            if entry is None:
                with self._mutex:
                    retired = self._retired.get(id(handle))
                    if retired is None or retired[0] is not handle:
                        raise ValueError("unowned transcode process handle")
                    observed_code = retired[1]
            else:
                with entry.mutex:
                    observed_code = entry.process.poll()
                    if observed_code is not None and self._group_alive(entry, check):
                        observed_code = None
                    elif observed_code is not None:
                        self._retire(entry, observed_code)
            check()
            return observed_code

        result: int | None = self._bounded(handle.key, "poll", read)
        return result

    def active_handles(self) -> tuple[TranscodeProcessHandle, ...]:
        self.execution.checkpoint()
        with self._mutex:
            handles = tuple(e.handle for e in self._entries.values())
        return tuple(handle for handle in handles if self.poll(handle) is None)

    def log_closed(self, handle: TranscodeProcessHandle) -> bool:
        with self._mutex:
            entry = self._entry(handle)
            if entry is not None:
                return entry.log.closed
            retired = self._retired.get(id(handle))
            if retired is None or retired[0] is not handle:
                raise ValueError("unowned transcode process handle")
            return retired[2]

    def spawn(
        self, key: str, command: Sequence[str], *, authorize: Callable[[], None] = require_process_phase,
        decode: DecodePlan | None = None,
        source_binding: TranscodeInputBinding | None = None,
        subtitle_binding: TranscodeFileBinding | None = None,
    ) -> TranscodeProcessHandle:
        self.execution.checkpoint()
        if not re.fullmatch("[a-f0-9]{64}", key or ""):
            raise ValueError("invalid transcode key")
        if authorize is require_process_phase:
            require_process_phase()
        argv, generation = tuple(command), secrets.token_hex(16)
        published: list[_OwnedProcess] = []

        def launch(check: Callable[[], None]) -> TranscodeProcessHandle:
            check()
            executable = str(self.executable())
            root = Path(self.directory()).resolve()
            directory = (root / key).resolve()
            try:
                directory.relative_to(root)
            except ValueError:
                raise ValueError("invalid transcode directory") from None
            if not argv or argv[0] != executable:
                raise ValueError("unexpected transcode executable")
            if Path(argv[-1]) not in {directory / "index.m3u8", directory / "stream_%v.m3u8"}:
                raise ValueError("invalid transcode output")
            try:
                segment = Path(argv[argv.index("-hls_segment_filename") + 1])
            except (ValueError, IndexError):
                raise ValueError("invalid transcode segment output") from None
            if segment not in {directory / "seg_%05d.ts", directory / "seg_%v_%05d.ts"}:
                raise ValueError("invalid transcode segment output")
            check()
            with self._mutex:
                previous = self._entries.get(key)
            if previous is not None:
                with previous.mutex:
                    previous_code = previous.process.poll()
                    if previous_code is None or self._group_alive(previous, check):
                        raise ValueError("transcode process already active")
                    self._retire(previous, previous_code)
            with self._mutex:
                if key in self._launching or key in self._entries:
                    raise ValueError("transcode process already active")
                self._launching.add(key)
            log = None
            entry = None
            directory_fd = None
            try:
                directory.mkdir(parents=True, exist_ok=True)
                check()
                before = directory.stat()
                if os.name == "posix":
                    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
                    opened_directory = os.fstat(directory_fd)
                    if (opened_directory.st_dev, opened_directory.st_ino) != (before.st_dev, before.st_ino):
                        raise ValueError("transcode directory changed")
                flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                fd = (
                    os.open("ffmpeg.log", flags, 0o666, dir_fd=directory_fd)
                    if directory_fd is not None
                    else os.open(directory / "ffmpeg.log", flags, 0o666)
                )
                try:
                    log_info = os.fstat(fd)
                    if not stat.S_ISREG(log_info.st_mode) or log_info.st_nlink != 1:
                        raise ValueError("invalid transcode log file")
                    os.ftruncate(fd, 0)
                    log = os.fdopen(fd, "wb", buffering=0)
                except BaseException:
                    os.close(fd)
                    raise
                check()
                directory.resolve(strict=True).relative_to(root)
                authorize()
                check()
                directory.resolve(strict=True).relative_to(root)
                current = directory.stat()
                if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError("transcode directory changed")
                current_log = (directory / "ffmpeg.log").lstat()
                if (
                    not stat.S_ISREG(current_log.st_mode)
                    or current_log.st_nlink != 1
                    or (current_log.st_dev, current_log.st_ino) != (log_info.st_dev, log_info.st_ino)
                ):
                    raise ValueError("transcode log file changed")
                with bind_transcode_input(
                    argv, source_binding, checkpoint=check, subtitle_binding=subtitle_binding,
                ) as (args, descriptors):
                    check()
                    process = subprocess.Popen(
                        args,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        close_fds=True,
                        pass_fds=descriptors,
                        start_new_session=os.name == "posix",
                        env={**os.environ, "ANIPLAYER_TRANSCODE_GENERATION": generation,
                             **(decode.environment if decode is not None else {})},
                    )
                    handle = TranscodeProcessHandle(key, generation, process.pid)
                    entry = _OwnedProcess(handle, process, log, os.name == "posix")
                with entry.mutex:
                    if entry.owns_group:
                        entry.group = OwnedTranscodeProcessGroup.capture(process)
                    with self._mutex:
                        self._entries[key] = entry
                        published.append(entry)
                    # Retain the original encoder niceness while the actual
                    # unreaped child is protected from every native poll/stop.
                    if os.name == "posix":
                        with contextlib.suppress(AttributeError, OSError):
                            os.setpriority(os.PRIO_PROCESS, process.pid, 10)
                    check()
                return handle
            except BaseException:
                if entry is not None:
                    # Cleanup is not a new task-authorized signal; this producer
                    # must reap the child it just created after the caller left.
                    with entry.mutex:
                        stopped = False
                        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                            stopped = Context().run(self._terminate, entry)
                        code = entry.process.poll()
                        if stopped and code is not None:
                            self._retire(entry, code)
                elif log is not None:
                    log.close()
                raise
            finally:
                if directory_fd is not None:
                    os.close(directory_fd)
                with self._mutex:
                    self._launching.discard(key)

        try:
            # Bound launches cross the cache and source mounts. The launch
            # deadline cannot attribute a hang to the cache mount alone.
            handle: TranscodeProcessHandle = self._bounded(
                key, "spawn", launch, trip_root_on_timeout=(source_binding is None and subtitle_binding is None)
                or not supports_transcode_input_binding(),
            )
            return handle
        except BaseException:
            # The producer may have completed just before the caller's final
            # checkpoint failed. The caller received no handle, so it cannot
            # own shutdown. Clean only this nonce's actual child, asynchronously
            # so D-state cleanup cannot hold the canceled caller indefinitely.
            with self._mutex:
                orphan = published[0] if published else None
            if orphan is not None:

                def cleanup() -> None:
                    with orphan.mutex:
                        stopped = False
                        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                            stopped = Context().run(self._terminate, orphan)
                        code = orphan.process.poll()
                        if stopped and code is not None:
                            self._retire(orphan, code)

                threading.Thread(target=cleanup, name="transcode-orphan-cleanup", daemon=True).start()
            raise

    @staticmethod
    def _signal(entry: _OwnedProcess, *, force: bool) -> None:
        if entry.group is not None:
            with contextlib.suppress(ProcessLookupError):
                entry.group.signal(signal.SIGKILL if force else signal.SIGTERM)
            return
        # entry.mutex serializes every reap and signal of this actual child.
        # If the child exits after poll, it remains unreaped until this operation
        # finishes: its pid cannot be reused for a different process meanwhile.
        if entry.process.poll() is not None:
            return
        grouped = False
        if entry.owns_group and os.name == "posix":
            try:
                if os.getpgid(entry.process.pid) == entry.process.pid:
                    os.killpg(entry.process.pid, signal.SIGKILL if force else signal.SIGTERM)
                    grouped = True
            except ProcessLookupError:
                return
            except OSError:
                pass
        if not grouped:
            if force:
                entry.process.kill()
            else:
                entry.process.terminate()

    @staticmethod
    def _group_alive(entry: _OwnedProcess, check: Callable[[], None]) -> bool:
        check()
        if entry.group is not None:
            return entry.group.alive(check)
        if entry.owns_group and os.name == "posix":
            try:
                # Read-only conservative fallback. It can keep a slot occupied
                # but never authorize a signal after the actual parent exits.
                os.killpg(entry.process.pid, 0)
            except ProcessLookupError:
                return False
            except OSError:
                return True
            return True
        return entry.process.poll() is None

    def _terminate(self, entry: _OwnedProcess, check: Callable[[], None] = lambda: None) -> bool:
        check()
        if entry.owns_group:
            for force in (False, True):
                check()
                self._signal(entry, force=force)
                deadline = time.monotonic() + 3
                while self._group_alive(entry, check):
                    entry.process.poll()
                    if time.monotonic() >= deadline:
                        break
                    self.execution.wait(0.05)
                    check()
                else:
                    return entry.process.poll() is not None
            return False
        self._signal(entry, force=False)
        try:
            entry.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            check()
            self._signal(entry, force=True)
            with contextlib.suppress(subprocess.TimeoutExpired):
                entry.process.wait(timeout=3)
        return entry.process.poll() is not None

    def stop(self, handle: TranscodeProcessHandle, *, authorize: Callable[[], None] = require_process_phase) -> bool:
        self.execution.checkpoint()
        if self._entry(handle) is None:
            return False

        def terminate(check: Callable[[], None]) -> bool:
            entry = self._entry(handle)
            if entry is None:
                return False
            with entry.mutex:
                code = entry.process.poll()
                if code is not None and not self._group_alive(entry, check):
                    self._retire(entry, code)
                    return False
                authorize()
                stopped = self._terminate(entry, check)
                if stopped:
                    code = entry.process.poll()
                    assert code is not None
                    self._retire(entry, code)
                check()
                return stopped

        stopped: bool = self._bounded(handle.key, "stop", terminate)
        return stopped

    def wait(self, handle: TranscodeProcessHandle, *, timeout: float) -> int:
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("invalid transcode wait timeout")
        deadline = time.monotonic() + timeout
        while True:
            code = self.poll(handle)
            if code is not None:
                return code
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("owned-transcode", timeout)
            self.execution.wait(min(0.05, remaining))
