"""Recoverable transactions for the historical image .bin/.type cache pair."""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import secrets
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from .ports import ImageExecution


def _temporary(path: Path) -> Path:
    return path.with_name(f'.{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp')


@contextlib.contextmanager
def pair_lock(directory: Path, execution: ImageExecution) -> Iterator[None]:
    """Lock local disk decisions only; POSIX hits open the directory read-only.

    Locking the directory avoids creating a lock file on a cache hit. Windows
    has no directory flock; its coordination file lives outside the image cache.
    Acquisition is cancellable and never wraps the network request.
    """
    handle: BinaryIO | None = None
    descriptor: int | None = None
    if os.name != 'nt':
        api = importlib.import_module('fcntl')
        descriptor = os.open(directory, os.O_RDONLY)
        def acquire() -> None:
            assert descriptor is not None
            api.flock(descriptor, api.LOCK_EX | api.LOCK_NB)
        def release() -> None:
            assert descriptor is not None
            api.flock(descriptor, api.LOCK_UN)
    else:
        api = importlib.import_module('msvcrt')
        digest = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()
        locks = Path(tempfile.gettempdir()) / 'aniplayer-image-locks'
        locks.mkdir(mode=0o700, exist_ok=True)
        handle = (locks / digest).open('a+b')
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b'\0')
            handle.flush()
        def acquire() -> None:
            assert handle is not None
            handle.seek(0)
            api.locking(handle.fileno(), api.LK_NBLCK, 1)
        def release() -> None:
            assert handle is not None
            handle.seek(0)
            api.locking(handle.fileno(), api.LK_UNLCK, 1)
    locked = False
    try:
        while True:
            execution.checkpoint()
            try:
                acquire()
                locked = True
                break
            except OSError as exc:
                if exc.errno not in (11, 13, 35, 36):
                    raise
                execution.wait(.05)
        yield
    finally:
        if locked:
            release()
        if descriptor is not None:
            os.close(descriptor)
        if handle is not None:
            handle.close()


def _journal_path(data: Path) -> Path:
    return data.with_name(f'.{data.stem}.transaction')


def recover_pair(data: Path, kind: Path) -> None:
    """Under the directory lock, roll back an uncommitted writer's generation."""
    journal = _journal_path(data)
    if not journal.exists():
        return
    previous = json.loads(journal.read_text(encoding='ascii'))
    for path in (data, kind):
        value = previous[path.suffix]
        if value is None:
            path.unlink(missing_ok=True)
        else:
            temporary = _temporary(path)
            try:
                temporary.write_bytes(bytes.fromhex(value))
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    journal.unlink()
    for path in (data, kind):
        for temporary in path.parent.glob(f'.{path.name}.*.tmp'):
            temporary.unlink(missing_ok=True)


def store_pair(data: Path, kind: Path, content: bytes, content_type: str, execution: ImageExecution) -> None:
    """Stage both files, journal the previous pair, then publish under one lock.

    Readers use the same lock and recover a writer killed between replacements.
    A successful transaction leaves exactly the historical .bin/.type files.
    """
    data.parent.mkdir(parents=True, exist_ok=True)
    with pair_lock(data.parent, execution):
        recover_pair(data, kind)
        data_tmp, kind_tmp = _temporary(data), _temporary(kind)
        journal = _journal_path(data)
        journal_tmp = _temporary(journal)
        try:
            data_tmp.write_bytes(content)
            kind_tmp.write_text(content_type, encoding='ascii')
            previous = {p.suffix: p.read_bytes().hex() if p.exists() else None for p in (data, kind)}
            journal_tmp.write_text(json.dumps(previous), encoding='ascii')
            execution.checkpoint()
            journal_tmp.replace(journal)
            try:
                execution.checkpoint()
                kind_tmp.replace(kind)
                execution.checkpoint()
                data_tmp.replace(data)
                execution.checkpoint()
                journal.unlink()
            except BaseException:
                recover_pair(data, kind)
                raise
        finally:
            for temporary in (data_tmp, kind_tmp, journal_tmp):
                temporary.unlink(missing_ok=True)
