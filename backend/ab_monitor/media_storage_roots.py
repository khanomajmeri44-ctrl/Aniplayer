"""Lexical mount scopes without touching a possibly hung media filesystem."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_MOUNTS: tuple[str, ...] = ()
_EXPIRES = 0.0
_MAX_BYTES = 1024 * 1024


def _snapshot() -> tuple[str, ...]:
    global _MOUNTS, _EXPIRES
    now = time.monotonic()
    with _LOCK:
        if now < _EXPIRES:
            return _MOUNTS
        try:
            with Path('/proc/self/mountinfo').open(encoding='utf-8') as stream:
                text = stream.read(_MAX_BYTES + 1)
            if len(text) > _MAX_BYTES:
                raise ValueError('mount snapshot exceeds bound')
            mounts = set()
            for row in text.splitlines()[:4096]:
                fields = row.split()
                if len(fields) < 7 or '-' not in fields[6:]:
                    continue
                point = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), fields[4])
                if point.startswith('/') and point != '/' and '\0' not in point:
                    mounts.add(str(Path(point)))
            _MOUNTS = tuple(sorted(mounts, key=lambda value: (-len(value), value)))
        except (OSError, ValueError):
            # Keep an already known snapshot during transient kernel-read errors.
            # On platforms without mountinfo, the compatibility scope is used.
            pass
        _EXPIRES = now + 30
        return _MOUNTS


def storage_root(path: Path | str) -> str:
    value = Path(path)
    text = str(value)
    if value.is_absolute():
        for point in _snapshot():
            if text == point or text.startswith(point + '/'):
                return point
    parts = value.parts
    return str(Path(*parts[:3])) if len(parts) >= 3 else str(value.anchor or value)
