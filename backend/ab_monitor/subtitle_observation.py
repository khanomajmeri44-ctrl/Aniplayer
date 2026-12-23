"""Safe, best-effort stage timing for actual full subtitle preparation."""
from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TypeVar

_T = TypeVar('_T')
_LOG = logging.getLogger('uvicorn.error.subtitle_startup')


def observe_subtitle(stage: str, path: Path, operation: Callable[[], _T]) -> _T:
    # No path resolution/stat, title, subtitle body or exception message in logs.
    source = hashlib.sha256(str(path).encode('utf-8', 'surrogateescape')).hexdigest()[:16]
    base = {'stage': stage, 'source': source}
    def emit(fields: dict[str, object]) -> None:
        # A diagnostics handler must never change media results/cleanup.
        with suppress(Exception):
            _LOG.info('SubtitleStartup %s', json.dumps({**base, **fields}, separators=(',', ':')))
    started = None
    with suppress(Exception):
        started = time.monotonic()
    emit({'status': 'start'})
    result: dict[str, object] = {'status': 'ok'}
    try:
        value = operation()
        data = value.stdout if isinstance(value, subprocess.CompletedProcess) else value
        if isinstance(value, subprocess.CompletedProcess):
            result['returncode'] = value.returncode
        if isinstance(data, bytes):
            result['output_bytes'] = len(data)
        elif isinstance(data, str):
            result['output_chars'] = len(data)
        if stage == 'native':
            result['fallback'] = value is None
        if stage == 'cache':
            result['cache_hit'] = isinstance(value, str) and value.startswith('WEBVTT')
        return value
    except BaseException as error:
        message = ''
        with suppress(Exception):
            message = str(error).casefold()
        kind = type(error).__name__
        reason = ('timeout' if isinstance(error, (TimeoutError, subprocess.TimeoutExpired))
                  or any(word in message for word in ('超时', 'timeout', 'timed out')) else
                  'storage_busy' if kind == 'MediaStorageBusy' else
                  'storage_hang' if kind == 'MediaStorageHang' else 'error')
        result = {'status': 'error', 'error_type': kind, 'reason': reason}
        raise
    finally:
        with suppress(Exception):
            elapsed = round((time.monotonic() - started) * 1000, 1) if started is not None else None
            emit({**result, 'elapsed_ms': elapsed})
