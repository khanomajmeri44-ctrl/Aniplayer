"""Restrict positive-only imports to a proven work subtree. Missing checks need a complete inventory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .root_scan import traversable_scan_directory


def import_scope(roots: list[dict[str, Any]], job: dict[str, Any] | None) -> dict[str, list[str]]:
    result = (job or {}).get("result") or {}
    paths = result.get("output_dirs")
    if not isinstance(paths, list) or not paths:
        return {}
    return scope_for_paths(roots, paths, "host_path")


def scope_for_paths(roots: list[dict[str, Any]], paths: list[str], field: str) -> dict[str, list[str]]:
    scopes: dict[str, list[str]] = {}
    for value in paths:
        if not isinstance(value, str) or not Path(value).is_absolute() or ".." in Path(value).parts:
            return {}
        matched = False
        for row in roots:
            base = Path(row.get(field) or ".")
            path = Path(value)
            if not path.is_relative_to(base):
                continue
            parts = path.relative_to(base).parts
            if not parts:
                return {}
            matched = True
            names = scopes.setdefault(str(row["id"]), [])
            if parts[0] not in names:
                names.append(parts[0])
        if not matched:
            return {}
    return scopes


def import_dirs(root: Path, names: list[str], mode: str, depth: int, patterns: list[str]) -> list[Path]:
    if mode != "library" or not names:
        return []
    dirs = []
    for name in names:
        path = root / name
        if (
            not name
            or Path(name).name != name
            or name in {".", ".."}
            or not path.is_dir()
            or path.resolve(strict=True) != path
            or not traversable_scan_directory(path, root, depth, patterns)
        ):
            return []
        dirs.append(path)
    return dirs


def summary(rows: list[dict[str, Any]]) -> str:
    def count(key: str) -> int:
        return sum(int(row.get(key, 0)) for row in rows)

    return (
        f"扫描完成：{count('items')} 部作品，{count('files')} 个视频。"
        f"新增 {count('added')}，文件变化 {count('modified')}，复用 {count('reused')}，"
        f"探测更新 {count('changed_files')}，探测待重试 {count('probe_pending')}。"
    )


def reusable(row: dict[str, Any], fingerprint: str, parsed: tuple[Any, ...], now: float) -> bool:
    if (
        not row
        or not row["available"]
        or row["missing_scans"]
        or row["fingerprint"] != fingerprint
        or (row["episode"], row["season"], row["episode_kind"]) != parsed
    ):
        return False
    return bool(row["media_info"]) or now < row.get("retry_at", 0)
