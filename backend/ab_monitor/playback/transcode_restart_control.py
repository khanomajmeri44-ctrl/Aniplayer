"""Restart control pinned to a verified Linux process and its original group."""

from __future__ import annotations

import hashlib
import math
import os
import re
import secrets
import select
import shutil
import signal
import stat
import sys
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, ContextExternalExecution, ExecutionControl
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorageGuard, MediaStorageHang

_T = TypeVar("_T")
_GROUP = 1 << 2  # Linux UAPI PIDFD_SIGNAL_PROCESS_GROUP, since Linux 6.9.


def require_restart_phase() -> None:
    if EXTERNAL_EXECUTION_CHECK.get() is not None:
        raise RuntimeError("Scoped transcode restart control requires a phase")


@dataclass(frozen=True, slots=True)
class TranscodeRestartIdentity:
    key: str
    pid: int
    generation: str
    boot_id: str
    start_ticks: int
    command_sha256: str
    executable_sha256: str

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_status(cls, key: str, status: dict[str, Any]) -> TranscodeRestartIdentity | None:
        value = status.get("_process_identity")
        if not isinstance(value, dict):
            return None
        try:
            identity = cls(**value)
        except TypeError:
            return None
        if (
            identity.key != key
            or not re.fullmatch("[a-f0-9]{64}", key or "")
            or type(identity.pid) is not int
            or identity.pid <= 1
            or status.get("pid") != identity.pid
            or type(identity.start_ticks) is not int
            or identity.start_ticks <= 0
            or not isinstance(identity.generation, str)
            or not re.fullmatch("[a-f0-9]{32}", identity.generation)
            or not isinstance(identity.boot_id, str)
            or not re.fullmatch("[a-f0-9-]{36}", identity.boot_id)
            or not isinstance(identity.command_sha256, str)
            or not re.fullmatch("[a-f0-9]{64}", identity.command_sha256)
            or not isinstance(identity.executable_sha256, str)
            or not re.fullmatch("[a-f0-9]{64}", identity.executable_sha256)
        ):
            return None
        return identity


class TranscodeRestartControl(Protocol):
    def capture(self, key: str, pid: int, generation: str) -> TranscodeRestartIdentity | None: ...
    def stop(
        self, key: str, status: dict[str, Any], *, authorize: Callable[[], None] = require_restart_phase
    ) -> bool: ...
    def active_keys(self) -> set[str]: ...


@dataclass
class _PinnedGroup:
    identity: TranscodeRestartIdentity
    descriptor: int
    mutex: Any = field(default_factory=threading.RLock)
    signaled: bool = False
    closed: bool = False
    preupgrade: bool = False


class PidfdTranscodeRestartControl:
    """No cached pid/pgid or permissive /proc fallback can authorize a signal.

    A persisted stamp is checked against the live executable, complete command,
    boot/start identity and private generation environment. All group signals
    address the pinned kernel object, including after its leader is reaped.
    Unfinished groups retain their descriptor; completion never means only that
    the parent exited. Unsupported kernels fail before delivering a signal.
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
        if not math.isfinite(timeout) or timeout <= 6:
            raise ValueError("restart control timeout must exceed TERM/KILL waits")
        self.executable, self.directory = executable, directory
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.guard, self.timeout = guard, timeout
        self._mutex = threading.RLock()
        self._pending: dict[str, _PinnedGroup] = {}

    @staticmethod
    def _supported() -> bool:
        return sys.platform == "linux" and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")

    @staticmethod
    def _open(pid: int) -> int:
        return cast(Callable[[int], int], vars(os)["pidfd_open"])(pid)

    @staticmethod
    def _send(descriptor: int, sig: int) -> None:
        cast(Callable[[int, int, object, int], None], vars(signal)["pidfd_send_signal"])(descriptor, sig, None, _GROUP)

    def _bounded(self, key: str, operation: str, action: Callable[[Callable[[], None]], _T]) -> _T:
        self.execution.checkpoint()
        context, abandoned = copy_context(), threading.Event()
        deadline = time.monotonic() + self.timeout

        def check() -> None:
            self.execution.checkpoint()
            if abandoned.is_set() or time.monotonic() >= deadline:
                raise MediaStorageHang("转码恢复进程控制等待超时")

        try:
            value: _T = self.guard._run(
                Path(self.directory()) / key / ".restart-control",
                ("transcode-restart-" + operation, secrets.token_hex(16)),
                self.timeout,
                lambda: context.run(action, check),
                self.execution.checkpoint,
            )
            self.execution.checkpoint()
            return value
        except BaseException:
            abandoned.set()
            self.execution.checkpoint()
            raise

    @staticmethod
    def _exited(descriptor: int) -> bool:
        poller = select.poll()
        poller.register(descriptor, select.POLLIN | select.POLLHUP)
        return bool(poller.poll(0))

    @staticmethod
    def _stat(pid: int) -> list[str]:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()

    @staticmethod
    def _bytes(path: Path, limit: int) -> bytes:
        with path.open("rb") as handle:
            value = handle.read(limit + 1)
        if len(value) > limit:
            raise ValueError("oversized process identity")
        return value

    def _legacy_log(self, directory: Path, pid: int, check: Callable[[], None]) -> tuple[int, int]:
        """An old child must still own the exclusive, unchanged cache log inode."""
        check()
        root = Path(self.directory()).resolve(strict=True)
        if directory != root / directory.name:
            raise ValueError("unexpected legacy cache directory")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        root_fd = os.open(root, flags | os.O_DIRECTORY)
        directory_fd = log_fd = None
        try:
            root_stat = os.fstat(root_fd)
            check()
            directory_fd = os.open(directory.name, flags | os.O_DIRECTORY, dir_fd=root_fd)
            directory_stat = os.fstat(directory_fd)
            check()
            log_fd = os.open("ffmpeg.log", flags, dir_fd=directory_fd)
            log_stat = os.fstat(log_fd)
            if not stat.S_ISREG(log_stat.st_mode) or log_stat.st_nlink != 1 or log_stat.st_uid != os.geteuid():
                raise ValueError("legacy cache log is not exclusively owned")
            check()
            stdout_stat = os.stat(f"/proc/{pid}/fd/1")
            check()

            def inode(value: os.stat_result) -> tuple[int, int]:
                return value.st_dev, value.st_ino

            if (
                inode(stdout_stat) != inode(log_stat)
                or inode(root.lstat()) != inode(root_stat)
                or inode(os.stat(directory.name, dir_fd=root_fd, follow_symlinks=False)) != inode(directory_stat)
                or inode(os.stat("ffmpeg.log", dir_fd=directory_fd, follow_symlinks=False)) != inode(log_stat)
                or os.fstat(log_fd).st_nlink != 1
            ):
                raise ValueError("legacy stdout/cache log ownership changed")
            check()
            return inode(log_stat)
        finally:
            for descriptor in (log_fd, directory_fd, root_fd):
                if descriptor is not None:
                    os.close(descriptor)

    def _identity(
        self, key: str, pid: int, generation: str, check: Callable[[], None], *, legacy: bool = False
    ) -> TranscodeRestartIdentity:
        check()
        fields = self._stat(pid)
        if int(fields[2]) != pid or int(fields[3]) != pid or fields[0] in {"Z", "X"}:
            raise ValueError("process does not own its session/group")
        check()
        configured = self.executable()
        executable = Path(shutil.which(configured) or configured).resolve(strict=True)
        actual = Path(f"/proc/{pid}/exe").resolve(strict=True)
        if executable != actual:
            raise ValueError("unexpected restarted executable")
        root = Path(self.directory()).resolve()
        directory = (root / key).resolve()
        if directory != root / key:
            raise ValueError("cache key directory must not redirect to another session")
        command = self._bytes(Path(f"/proc/{pid}/cmdline"), 262144)
        argv = [os.fsdecode(part) for part in command.rstrip(b"\0").split(b"\0")]
        if not argv or argv[0] != configured:
            raise ValueError("unexpected restarted command")
        if Path(argv[-1]) not in {directory / "index.m3u8", directory / "stream_%v.m3u8"}:
            raise ValueError("unexpected restarted output")
        index = argv.index("-hls_segment_filename")
        if Path(argv[index + 1]) not in {directory / "seg_%05d.ts", directory / "seg_%v_%05d.ts"}:
            raise ValueError("unexpected restarted segment output")
        environment = self._bytes(Path(f"/proc/{pid}/environ"), 1048576)
        markers = [entry for entry in environment.split(b"\0") if entry.startswith(b"ANIPLAYER_TRANSCODE_GENERATION=")]
        if legacy:
            if markers:
                raise ValueError("modern process cannot use legacy ownership proof")
            log_identity = self._legacy_log(directory, pid, check)
            # Private only: binds both sides of authorization to the same old
            # log inode. This is never accepted as a persisted modern stamp.
            generation = "legacy-" + hashlib.sha256(repr(log_identity).encode()).hexdigest()
        elif markers != [("ANIPLAYER_TRANSCODE_GENERATION=" + generation).encode()]:
            raise ValueError("restarted generation mismatch")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        check()
        return TranscodeRestartIdentity(
            key,
            pid,
            generation,
            boot,
            int(fields[19]),
            hashlib.sha256(command).hexdigest(),
            hashlib.sha256(os.fsencode(str(actual))).hexdigest(),
        )

    def capture(self, key: str, pid: int, generation: str) -> TranscodeRestartIdentity | None:
        self.execution.checkpoint()
        if not self._supported() or not re.fullmatch("[a-f0-9]{64}", key or "") or pid <= 1:
            return None

        def inspect(check: Callable[[], None]) -> TranscodeRestartIdentity | None:
            descriptor = None
            try:
                check()
                descriptor = self._open(pid)
                result = self._identity(key, pid, generation, check)
                self._send(descriptor, 0)
                check()
                return None if self._exited(descriptor) else result
            except (OSError, ValueError, IndexError):
                check()
                return None
            finally:
                if descriptor is not None:
                    os.close(descriptor)

        return self._bounded(key, "capture", inspect)

    def _retire(self, group: _PinnedGroup) -> None:
        with self._mutex:
            if self._pending.get(group.identity.key) is group:
                self._pending.pop(group.identity.key, None)
        if not group.closed:
            group.closed = True
            os.close(group.descriptor)

    def _live(self, group: _PinnedGroup, check: Callable[[], None]) -> bool:
        if group.closed:
            return False
        check()
        try:
            self._send(group.descriptor, 0)
        except ProcessLookupError:
            return False
        # Group signals remain pinned. proc is only a liveness observation so
        # dead, unreaped descendants cannot keep a session falsely active.
        with os.scandir("/proc") as entries:
            for count, entry in enumerate(entries):
                if count >= 10000:
                    return True
                if not entry.name.isdecimal():
                    continue
                check()
                try:
                    fields = self._stat(int(entry.name))
                except FileNotFoundError:
                    continue
                if (
                    int(fields[2]) == group.identity.pid
                    and int(fields[3]) == group.identity.pid
                    and fields[0] not in {"Z", "X"}
                ):
                    return True
        check()
        return False

    def stop(self, key: str, status: dict[str, Any], *, authorize: Callable[[], None] = require_restart_phase) -> bool:
        self.execution.checkpoint()
        expected = TranscodeRestartIdentity.from_status(key, status)
        legacy = "_process_identity" not in status
        pid = status.get("pid")
        if (
            not self._supported()
            or (expected is None and not legacy)
            or not re.fullmatch("[a-f0-9]{64}", key or "")
            or type(pid) is not int
            or pid <= 1
        ):
            return False

        def stop_group(check: Callable[[], None]) -> bool:
            stamp = expected
            with self._mutex:
                group = self._pending.get(key)
            if stamp is None and group is not None and group.preupgrade and group.identity.pid == pid:
                stamp = group.identity
            if group is None:
                descriptor = None
                try:
                    check()
                    descriptor = self._open(pid)
                    actual = self._identity(key, pid, stamp.generation if stamp else "legacy", check, legacy=legacy)
                    if (stamp is not None and actual != stamp) or self._exited(descriptor):
                        return False
                    stamp = actual
                    self._send(descriptor, 0)
                    group = _PinnedGroup(stamp, descriptor, preupgrade=legacy)
                    with self._mutex:
                        previous = self._pending.setdefault(key, group)
                    if previous is not group:
                        os.close(descriptor)
                        descriptor = None
                        group = previous
                    else:
                        descriptor = None
                except (OSError, ValueError, IndexError):
                    check()
                    return False
                finally:
                    if descriptor is not None:
                        os.close(descriptor)
            with group.mutex:
                if group.closed or stamp is None or group.identity != stamp or group.preupgrade != legacy:
                    return False
                completed = False
                try:
                    check()
                    authorize()
                    check()
                    if not group.signaled:
                        try:
                            if (
                                self._exited(group.descriptor)
                                or self._identity(key, stamp.pid, stamp.generation, check, legacy=legacy) != stamp
                            ):
                                return False
                        except (OSError, ValueError, IndexError):
                            check()
                            return False
                    for sig in (signal.SIGTERM, signal.SIGKILL):
                        check()
                        try:
                            self._send(group.descriptor, sig)
                            group.signaled = True
                        except ProcessLookupError:
                            completed = True
                            return group.signaled
                        until = time.monotonic() + 3
                        while self._live(group, check):
                            if time.monotonic() >= until:
                                break
                            self.execution.wait(0.05)
                            check()
                        else:
                            completed = True
                            return True
                    return False
                finally:
                    # Loss after a delivered signal cannot start unchecked IO
                    # in a finally block or lose a still-active group. The next
                    # bounded liveness call owns its retirement.
                    if not group.signaled or completed:
                        self._retire(group)

        return self._bounded(key, "stop", stop_group)

    def active_keys(self) -> set[str]:
        with self._mutex:
            groups = tuple(self._pending.values())
        active = set()
        for group in groups:

            def inspect(check: Callable[[], None], group: _PinnedGroup = group) -> bool:
                with group.mutex:
                    live = self._live(group, check)
                    if not live:
                        self._retire(group)
                    return live

            if self._bounded(group.identity.key, "active", inspect):
                active.add(group.identity.key)
        return active

    def open_handle_count(self) -> int:
        with self._mutex:
            return sum(not group.closed for group in self._pending.values())
