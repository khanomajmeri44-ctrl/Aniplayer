from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from .config import AppConfig
from .repositories.state import StateRepository


def _atomic_json(path: Path, value: dict[str, Any], *, backup: bool) -> None:
    if backup and path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, path.with_name(f"{path.name}.pre-export-{stamp}"))
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def export_legacy(config: AppConfig, *, backup: bool = True) -> dict[str, Any]:
    repository = StateRepository(config.state_db)
    repository.initialize()
    auth = repository.load_auth()
    settings = repository.load_settings()
    status, generated_at = repository.load_status()
    cache: dict[str, dict[str, Any]] = {}
    for namespace, key, entry in repository.iter_cache():
        cache.setdefault(namespace, {})[key] = {"ts": entry["ts"], "value": entry["value"]}
    if auth:
        _atomic_json(config.root_dir / "auth.json", auth, backup=backup)
    if settings:
        _atomic_json(config.root_dir / "app-settings.json", settings, backup=backup)
    _atomic_json(config.root_dir / "cache.json", cache, backup=backup)
    if status:
        _atomic_json(
            config.root_dir / "status-cache.json",
            {"ts": generated_at, "payload": status},
            backup=backup,
        )
    overrides = repository.get_cache_entry("legacy_overrides", "items")
    if overrides and isinstance(overrides.get("value"), dict):
        _atomic_json(config.root_dir / "overrides.json", overrides["value"], backup=backup)
    repository.engine.dispose()
    return {
        "ok": True,
        "users": len((auth or {}).get("users") or []),
        "cache_entries": sum(len(section) for section in cache.values()),
        "status": bool(status),
    }


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()
    result = export_legacy(AppConfig.from_env(), backup=not args.no_backup)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
