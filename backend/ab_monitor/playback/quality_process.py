"""One owned measurement process group with bounded logs and real cleanup."""
from __future__ import annotations

import contextlib
import math
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO

from ..capabilities.external import ExecutionControl
from .hardware_policy import DecodePlan
from .quality_slot import analysis_slot_descriptors


class QualityAnalysisBusy(RuntimeError):
    """Background analysis is already admitted; leave the next job queued."""


class QualityProcessRunner:
    def __init__(self, *, output_limit: int = 64 * 1024) -> None:
        if type(output_limit) is not int or not 1024 <= output_limit <= 1024 * 1024:
            raise ValueError('invalid analysis output bound')
        self.output_limit = output_limit
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._busy = False
        self._process: subprocess.Popen[bytes] | None = None
        self._signalable = False

    def _check(self, execution: ExecutionControl) -> None:
        execution.checkpoint()
        if self._closed.is_set():
            raise InterruptedError('quality analysis is stopping')

    @staticmethod
    def _signal(process: subprocess.Popen[bytes], kind: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, kind)

    @staticmethod
    def _live_group(group: int) -> bool:
        # Linux production images need no ps package. Read only process state,
        # never command lines or environment. Zombies own no running work/fds.
        proc = Path('/proc')
        if proc.is_dir():
            for path in proc.glob('[0-9]*/stat'):
                try:
                    fields = path.read_text().rpartition(')')[2].split()
                    if int(fields[2]) == group and fields[0] not in {'Z', 'X'}:
                        return True
                except (OSError, ValueError, IndexError):
                    continue
            return False
        # macOS has no procfs and can report EPERM for an already exited group.
        try:
            result = subprocess.run(['/bin/ps', '-axo', 'pgid=,stat='], capture_output=True,
                                    text=True, timeout=1, check=True)
            return any(int(fields[0]) == group and not fields[1].startswith('Z')
                       for line in result.stdout.splitlines() if len(fields := line.split()) == 2)
        except (OSError, ValueError, subprocess.SubprocessError):
            return True  # Unknown ownership is never permission to admit more.

    def _signal_owned(self, process: subprocess.Popen[bytes], kind: signal.Signals) -> None:
        with self._lock:
            if self._process is process and self._signalable and process.returncode is None:
                if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
                    raise OSError('analysis child reaping authority changed')
                self._signal(process, kind)

    def _exited(self, process: subprocess.Popen[bytes]) -> bool:
        # Never poll()/reap the group leader while a signal is still possible.
        # Its reserved kernel PID prevents killing a recycled foreign group.
        try:
            if sys.platform == 'linux':
                result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                return result is not None and result.si_pid == process.pid
            # macOS Python does not expose waitid. Observe the still-unreaped
            # actual child state; ps gives liveness, never signal authority.
            result_ps = subprocess.run(['/bin/ps', '-o', 'stat=', '-p', str(process.pid)],
                                       capture_output=True, text=True, timeout=1)
            if result_ps.returncode or not result_ps.stdout.strip():
                raise ChildProcessError('analysis child identity was externally reaped')
            return result_ps.stdout.strip().startswith('Z')
        except ChildProcessError:
            with self._lock:
                self._signalable = False
            raise

    def _reap(self, process: subprocess.Popen[bytes]) -> None:
        # Helpers may retain stdout after their parent exits. Keep the zombie
        # leader unreaped until all group signals and concurrent close() calls
        # have crossed the signal fence. Then wait/join before freeing capacity.
        denied = False
        try:
            self._signal_owned(process, signal.SIGTERM)
        except OSError:
            denied = True
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            try:
                if self._exited(process):
                    break
            except ChildProcessError:
                denied = True
                break
            time.sleep(0.02)
        try:
            self._signal_owned(process, signal.SIGKILL)
        except OSError:
            denied = True
        with self._lock:
            self._signalable = False
        process.wait()
        while denied and self._live_group(process.pid):
            time.sleep(0.02)

    def run(self, command: list[str], *, cwd: Path, execution: ExecutionControl,
            timeout: float, decode: DecodePlan | None = None) -> subprocess.CompletedProcess[bytes]:
        if (not command or not all(isinstance(value, str) and value and '\0' not in value for value in command)
                or not cwd.is_absolute() or isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 0 < timeout <= 180):
            raise ValueError('invalid measurement process request')
        if os.name != 'posix' or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
            raise OSError('measured quality analysis requires POSIX process ownership')
        self._check(execution)
        with self._lock:
            self._check(execution)
            if self._busy:
                raise QualityAnalysisBusy('another quality measurement is active')
            self._busy = True
            self._idle.clear()
        process: subprocess.Popen[bytes] | None = None
        readers: list[threading.Thread] = []
        buffers = [bytearray(), bytearray()]
        overflow = threading.Event()
        read_errors: list[BaseException] = []
        deadline = time.monotonic() + timeout

        def drain(pipe: BinaryIO, target: bytearray) -> None:
            try:
                while chunk := pipe.read(8192):
                    remaining = max(0, self.output_limit + 1 - len(target))
                    target.extend(chunk[:remaining])
                    if len(target) > self.output_limit:
                        overflow.set()
                        break
            except BaseException as error:
                read_errors.append(error)
            finally:
                pipe.close()

        try:
            self._check(execution)
            process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=True, pass_fds=analysis_slot_descriptors(),
                                       env={**os.environ, **decode.environment} if decode is not None else None)
            with self._lock:
                self._process = process
                self._signalable = True
            assert process.stdout is not None and process.stderr is not None
            for label, pipe, target in [('stdout', process.stdout, buffers[0]), ('stderr', process.stderr, buffers[1])]:
                reader = threading.Thread(target=drain, args=(pipe, target), name='quality-' + label, daemon=True)
                reader.start()
                readers.append(reader)
            while not self._exited(process):
                self._check(execution)
                if overflow.is_set():
                    raise ValueError('quality measurement output exceeded its bound')
                if time.monotonic() >= deadline:
                    raise TimeoutError('quality measurement process timed out')
                execution.wait(0.02)
            self._check(execution)
        finally:
            cleaned = process is None
            try:
                if process is not None:
                    self._reap(process)
                    for reader in readers:
                        reader.join()
                    for stream in (process.stdout, process.stderr):
                        if stream is not None:
                            with contextlib.suppress(OSError):
                                stream.close()
                    cleaned = True
            finally:
                if cleaned:
                    with self._lock:
                        self._process = None
                        self._signalable = False
                        self._busy = False
                        self._idle.set()
        self._check(execution)
        if overflow.is_set():
            raise ValueError('quality measurement output exceeded its bound')
        if read_errors:
            raise read_errors[0]
        assert process is not None and process.returncode is not None
        return subprocess.CompletedProcess(command, process.returncode, bytes(buffers[0]), bytes(buffers[1]))

    def close(self, deadline: float) -> bool:
        """Revoke new work and signal an existing owner; respect caller's budget.

        False means native cleanup is still in flight. The run thread retains
        its admission until wait()/pipe cleanup actually finish; no false idle.
        """
        self._closed.set()
        with self._lock:
            process = self._process
        if process is not None:
            with contextlib.suppress(OSError):
                self._signal_owned(process, signal.SIGTERM)
        idle = self._idle.wait(max(0.0, deadline - time.monotonic()))
        if not idle and process is not None:
            with contextlib.suppress(OSError):
                self._signal_owned(process, signal.SIGKILL)
        return idle
