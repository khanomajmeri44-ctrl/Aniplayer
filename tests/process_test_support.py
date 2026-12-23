"""Independent exit checks for subprocess tests, including minimal Linux images."""

import os
import subprocess
import sys
from pathlib import Path


def _confirm_missing(pid: int) -> bool:
    # Signal zero probes existence without delivering a signal. Permission or
    # observation errors must never turn a live process into a green test.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    raise RuntimeError(f"Missing process metadata for existing PID {pid}")


def proc_stopped(pid: int, stat: Path) -> bool:
    try:
        record = stat.read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return _confirm_missing(pid)
    # comm can contain arbitrary bytes, spaces, newlines and closing parentheses.
    identity, delimiter, tail = record.rpartition(b") ")
    fields = tail.split()
    if not delimiter or not identity.startswith(f"{pid} (".encode()) or not fields or len(fields[0]) != 1:
        raise ValueError(f"Invalid process record for PID {pid}")
    return fields[0] in {b"Z", b"X"}


def ps_stopped(pid: int) -> bool:
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=2)
    if result.returncode or not result.stdout.strip():
        return _confirm_missing(pid)
    states = result.stdout.split()
    if len(states) != 1:
        raise ValueError(f"Ambiguous status for PID {pid}")
    return states[0].startswith("Z")


def process_stopped(pid: int) -> bool:
    if pid <= 0:
        raise ValueError("Expected a positive PID")
    if sys.platform.startswith("linux"):
        return proc_stopped(pid, Path(f"/proc/{pid}/stat"))
    return ps_stopped(pid)
