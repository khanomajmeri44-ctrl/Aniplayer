"""Cross-process write locks for netdisk retrieval output directories.

Two jobs may legitimately target the same work (different shares/torrents or
different users).  Without a per-directory lock they stream into the same file
names, silently mixing or truncating media.  The lock is non-blocking: the
second job fails fast with a retryable business message instead of corrupting
the first job's files.
"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any

from ..persistence.locks import ProcessFileRLock


def netdisk_output_lock(repository: Any, output_dir: str) -> ProcessFileRLock:
    key = hashlib.sha256(str(output_dir).rstrip("/").encode("utf-8")).hexdigest()[:16]
    state_path = getattr(repository, "path", None)
    if state_path is not None:
        target = Path(state_path).with_name(f"netdisk-output-{key}.lock")
    else:
        # Test/fake stores may not expose the SQLite path; a host-level lock
        # still prevents concurrent writers in this process.
        base = Path(tempfile.gettempdir()) / "aniplayer-netdisk-locks"
        base.mkdir(parents=True, exist_ok=True)
        target = base / f"netdisk-output-{key}.lock"
    return ProcessFileRLock(target, blocking=False)
