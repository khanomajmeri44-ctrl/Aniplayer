"""Shared analysis capacity retained by its actual native children."""
from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_SLOT: ContextVar[int | None] = ContextVar('owned_quality_analysis_slot', default=None)


def analysis_slot_descriptors() -> tuple[int, ...]:
    descriptor = _SLOT.get()
    return () if descriptor is None else (descriptor,)


@contextmanager
def analysis_slot(path: Path, *, reuse: bool = False) -> Iterator[None]:
    """Reserve one host/shared-volume slot, without a separate scheduler.

    close(), never LOCK_UN: an orphan native child retaining the inherited
    open description must keep the slot even after its parent dies.
    """
    if os.name != 'posix':
        raise OSError('quality analysis requires POSIX native ownership')
    import fcntl
    if not path.is_absolute():
        raise ValueError('analysis slot requires an owned absolute path')
    current = _SLOT.get()
    if current is not None and reuse:
        owned, observed = os.fstat(current), path.stat(follow_symlinks=False)
        if not stat.S_ISREG(observed.st_mode) or (owned.st_dev, owned.st_ino) != (observed.st_dev, observed.st_ino):
            raise ValueError('analysis slot identity changed')
        yield
        return
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    binding = None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError('invalid analysis slot file')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        binding = _SLOT.set(descriptor)
        yield
    finally:
        if binding is not None:
            _SLOT.reset(binding)
        os.close(descriptor)
