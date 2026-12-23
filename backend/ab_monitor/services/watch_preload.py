"""Expose only the watch route's critical build chunks to the HTML preload scanner."""

from __future__ import annotations

import json
import re
from pathlib import Path

_CHUNK = re.compile(r"assets/(?:WatchPage|player-lite)-[A-Za-z0-9_-]+\.js\Z")


def watch_preload_tags(dist: Path) -> str:
    # Read the current build manifest, never guess a hash or reuse a cached path
    # from a previous deployment. Older builds without a manifest still work.
    try:
        manifest = json.loads((dist / ".vite" / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(manifest, dict):
        return ""
    assets: set[str] = set()
    for entry in manifest.values():
        name = entry.get("file") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not _CHUNK.fullmatch(name):
            continue
        target = (dist / name).resolve()
        if not target.is_relative_to(dist.resolve()) or not target.is_file():
            continue
        assets.add(name)
    return "".join(f'<link rel="modulepreload" crossorigin href="/{name}">\n' for name in sorted(assets))
