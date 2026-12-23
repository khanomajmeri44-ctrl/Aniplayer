"""Lazy encoder build identity; native probing never occurs on recipe reads."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from ..capabilities.external import ExecutionControl
from ..media_storage import MediaStorageBusy, MediaStorageHang
from .files import GuardedMediaFiles
from .ports import MediaFiles
from .quality_probe import probe_command, probe_passed
from .quality_process import QualityProcessRunner
from .quality_recipes import EncoderSettings


def _first_line(value: bytes) -> str:
    text = value.decode('utf-8', errors='replace').strip()
    return text.splitlines()[0][:160] if text else ''


class QualityEncoderIdentity:
    def __init__(self, *, ffmpeg: Callable[[], str], runner: QualityProcessRunner,
                 directory: Path, policy: Callable[[], EncoderSettings], files: MediaFiles | None = None) -> None:
        self.ffmpeg, self.runner, self.directory, self.policy = ffmpeg, runner, directory, policy
        self.files = files if files is not None else GuardedMediaFiles()
        self._lock = threading.Lock()
        self._observed: tuple[tuple[str | int, ...], str] | None = None
        self._capable = False

    def _binary(self) -> tuple[Path, tuple[str | int, ...]]:
        command = self.ffmpeg()
        path = Path(command) if Path(command).is_absolute() else Path(shutil.which(command) or '')
        if not path.is_absolute():
            raise FileNotFoundError('configured quality encoder is unavailable')
        value = self.files.stat(path)
        # Static production builds are routinely larger than 64 MiB; a
        # streaming SHA-256 keeps the identity real without guessing a build.
        if not stat.S_ISREG(value.st_mode) or not 0 < value.st_size <= 256 * 1024 * 1024:
            raise ValueError('encoder executable exceeds identity budget')
        return path, (str(path), value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)

    @property
    def capable(self) -> bool:
        with self._lock:
            return self._capable

    def settings(self) -> EncoderSettings:
        try:
            _, signature = self._binary()
        except InterruptedError:
            raise
        except (OSError, ValueError, MediaStorageBusy, MediaStorageHang):
            return replace(self.policy(), runtime_build='unverified')
        with self._lock:
            observed = self._observed
        build = observed[1] if observed is not None and observed[0] == signature else 'unverified'
        return replace(self.policy(), runtime_build=build)

    def prime(self, execution: ExecutionControl) -> None:
        execution.checkpoint()
        path, signature = self._binary()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='encoder-', dir=self.directory) as owned:
            version = self.runner.run([str(path), '-version'], cwd=Path(owned), execution=execution, timeout=10)
            if version.returncode or not version.stdout.startswith(b'ffmpeg version 7.1.5'):
                raise ValueError(f'unverified metric runtime version: {_first_line(version.stdout)}')
            # Read/hash in an owned cancellable process, not an uninterruptible
            # Python file read in the Worker thread. Never read media here.
            code = ('import hashlib,sys\n'
                    'h=hashlib.sha256()\n'
                    'with open(sys.argv[1],"rb") as p:\n'
                    ' while chunk:=p.read(1048576): h.update(chunk)\n'
                    'print(h.hexdigest())')
            hashed = self.runner.run([sys.executable, '-I', '-c', code, str(path)],
                                     cwd=Path(owned), execution=execution, timeout=10)
            if hashed.returncode or not re.fullmatch(rb'[a-f0-9]{64}\s*', hashed.stdout):
                raise ValueError(f'missing actual encoder executable hash (rc={hashed.returncode}): {_first_line(hashed.stderr)}')
            # XPSNR is a measurement capability, not recipe identity: a
            # verified binary may still serve recipes it measured even while
            # a fresh probe is unavailable. Scheduling checks capable below.
            metric = self.runner.run(probe_command(str(path)), cwd=Path(owned), execution=execution, timeout=10)
            metric_probe = metric.stdout + metric.stderr
            capable = probe_passed(metric.returncode, metric_probe)
        execution.checkpoint()
        if self._binary()[1] != signature:
            raise InterruptedError('encoder build changed during inspection')
        build = hashlib.sha256(json.dumps([
            hashed.stdout.decode().strip(), hashlib.sha256(version.stdout + version.stderr).hexdigest()
        ]).encode()).hexdigest()
        def publish() -> None:
            execution.checkpoint()
            if self._binary()[1] != signature:
                raise InterruptedError('encoder build changed before publication')
            with self._lock:
                self._observed = signature, build
                self._capable = capable
        execution.commit(publish)
        if not capable:
            raise ValueError(f'xpsnr metric filter is unavailable (rc={metric.returncode}): {_first_line(metric_probe)}')
