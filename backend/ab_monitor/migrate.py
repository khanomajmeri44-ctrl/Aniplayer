from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import AppConfig
from .persistence.locks import ProcessFileRLock
from .repositories.state import StateRepository

LEGACY_FILES = ("auth.json", "app-settings.json", "cache.json", "status-cache.json", "overrides.json")


def _json_file(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _source_digest(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sources(config: AppConfig) -> dict[str, dict[str, Any] | None]:
    return {name: _json_file(config.root_dir / name) for name in LEGACY_FILES}


def _report(config: AppConfig, sources: dict[str, dict[str, Any] | None], dry_run: bool) -> dict[str, Any]:
    auth = sources["auth.json"]
    settings = sources["app-settings.json"]
    cache = sources["cache.json"] or {}
    status = sources["status-cache.json"]
    overrides = sources["overrides.json"]
    return {
        "ok": True,
        "dry_run": dry_run,
        "state_db_exists": config.state_db.exists(),
        "users": len((auth or {}).get("users") or []),
        "cache_entries": sum(len(section) for section in cache.values() if isinstance(section, dict)),
        "settings": bool(settings),
        "status": bool(status),
        "overrides": len(overrides or {}),
        "source_sha256": {
            name: digest
            for name in LEGACY_FILES
            if (digest := _source_digest(config.root_dir / name)) is not None
        },
    }


def _import_sources(repository: StateRepository, sources: dict[str, dict[str, Any] | None]) -> None:
    auth = sources["auth.json"]
    settings = sources["app-settings.json"]
    cache = sources["cache.json"] or {}
    status = sources["status-cache.json"]
    overrides = sources["overrides.json"]
    if auth:
        repository.save_auth(auth)
    if settings:
        repository.save_settings(settings)
    for namespace, entries in cache.items():
        if not isinstance(entries, dict):
            continue
        for key, entry in entries.items():
            if isinstance(entry, dict) and "value" in entry:
                repository.set_cache(
                    str(namespace),
                    str(key),
                    entry.get("value"),
                    ts=float(entry.get("ts") or time.time()),
                )
    if status:
        status_payload = status.get("payload")
        payload: dict[str, Any] = dict(status_payload) if isinstance(status_payload, dict) else dict(status)
        repository.save_status(payload, float(status.get("ts") or time.time()))
    if overrides:
        repository.set_cache("legacy_overrides", "items", overrides)


def _validate_import(repository: StateRepository, report: dict[str, Any]) -> None:
    auth = repository.load_auth() or {}
    if len(auth.get("users") or []) != int(report["users"]):
        raise RuntimeError("user count mismatch after migration")
    if len(repository.iter_cache()) < int(report["cache_entries"]):
        raise RuntimeError("cache entry count mismatch after migration")
    status, _generated_at = repository.load_status()
    if bool(status) != bool(report["status"]):
        raise RuntimeError("status snapshot mismatch after migration")


def _backup_database(source: Path, target: Path) -> None:
    with sqlite3.connect(source) as source_db, sqlite3.connect(target) as target_db:
        source_db.backup(target_db)
    os.chmod(target, 0o600)


def _migrate_locked(
    config: AppConfig,
    sources: dict[str, dict[str, Any] | None],
    report: dict[str, Any],
    force: bool,
) -> dict[str, Any]:
    if config.state_db.exists() and not force:
        current = StateRepository(config.state_db)
        current.initialize()
        try:
            if current.get_meta("legacy_import_complete"):
                return {**report, "skipped": True, "reason": "already imported"}
        finally:
            current.engine.dispose()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup: Path | None = None
    if config.state_db.exists():
        backup = config.state_db.with_name(f"{config.state_db.name}.bak-{stamp}")
        _backup_database(config.state_db, backup)

    staging = config.state_db.with_name(f".{config.state_db.name}.migrating-{os.getpid()}")
    staging.unlink(missing_ok=True)
    repository = StateRepository(staging)
    try:
        repository.initialize()
        _import_sources(repository, sources)
        _validate_import(repository, report)
        repository.set_meta("legacy_import_complete", str(time.time()))
        repository.set_meta("legacy_source_sha256", json.dumps(report["source_sha256"], sort_keys=True))
        with repository.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        repository.engine.dispose()
        for suffix in ("-wal", "-shm"):
            staging.with_name(staging.name + suffix).unlink(missing_ok=True)
        os.chmod(staging, 0o600)
        for suffix in ("-wal", "-shm"):
            config.state_db.with_name(config.state_db.name + suffix).unlink(missing_ok=True)
        os.replace(staging, config.state_db)
    except BaseException:
        repository.engine.dispose()
        staging.unlink(missing_ok=True)
        raise
    return {
        **report,
        "migrated": True,
        "backup": str(backup) if backup else None,
        "state_db": str(config.state_db),
    }


def migrate(config: AppConfig, *, dry_run: bool = False, force: bool = False) -> dict[str, Any]:
    sources = _sources(config)
    report = _report(config, sources, dry_run)
    if dry_run:
        return report
    config.ensure_directories()
    with ProcessFileRLock(config.state_db.with_name("migration.lock"), timeout=120):
        return _migrate_locked(config, sources, report, force)


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    result = migrate(AppConfig.from_env(), dry_run=args.dry_run, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
