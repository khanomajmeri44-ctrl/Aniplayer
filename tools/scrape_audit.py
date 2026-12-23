"""Read-only scrape audit over the production state DB.

Usage (inside the deployed container, after the fixes are deployed):

    PYTHONPATH=/app/backend python3 tools/scrape_audit.py --db /opt/ab-bangumi-monitor/data/state.db

Never writes: the database is opened with ``mode=ro``. Exit code is 1 when any
confirmed scrape defect remains, so a deploy gate can assert on it.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ab_monitor.rules.folder_identity import parse_folder_identity
from ab_monitor.services.media_library import MediaLibraryService, is_spinoff_subdir


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def items(connection: sqlite3.Connection) -> list[dict]:
    rows = []
    for row in connection.execute("select * from media_items order by id"):
        item = dict(row)
        item["files"] = [dict(r) for r in connection.execute(
            "select relative_path, episode, season, episode_kind, available from media_files where item_id=? order by id",
            (item["id"],),
        )]
        rows.append(item)
    return rows


def roots(connection: sqlite3.Connection) -> dict[int, Path]:
    try:
        return {int(row["id"]): Path(row["host_path"]) for row in connection.execute(
            "select id, host_path from media_roots")}
    except sqlite3.OperationalError:
        return {}


def folder_identity(item: dict) -> dict:
    parts = PurePosixPath(str(item.get("relative_path") or "")).parts
    if not parts:
        return {"season": 1, "installment_kind": "tv"}
    name = parts[-2] if len(parts) >= 2 and parts[-1].lower().startswith(("season", "s0", "第")) else parts[-1]
    return parse_folder_identity(name)


def audit(connection: sqlite3.Connection) -> dict:
    rows = items(connection)
    root_paths = roots(connection)
    findings = {"unscraped": [], "identity_drift": [], "spinoff_as_tv": [], "episode_duplicates": [],
                "credit_as_tv": []}
    for item in rows:
        if item["scrape_state"] != "matched" or not item["bangumi_subject_id"]:
            findings["unscraped"].append({"id": item["id"], "title": item["title"], "state": item["scrape_state"]})
        root = root_paths.get(int(item.get("root_id") or 0))
        identity = (
            MediaLibraryService._item_identity(root, root / str(item.get("relative_path") or ""))
            if root is not None else folder_identity(item)
        )
        stored = (int(item.get("season") or 1), str(item.get("installment_kind") or "tv"))
        derived = (int(identity.get("season") or 1), str(identity.get("installment_kind") or "tv"))
        if stored != derived:
            findings["identity_drift"].append({
                "id": item["id"], "title": item["title"], "state": item["scrape_state"],
                "stored": stored, "folder": derived,
            })
        by_ep = defaultdict(list)
        for file in item["files"]:
            rel = str(file["relative_path"])
            parent = str(PurePosixPath(rel).parent)
            if file["episode_kind"] == "tv" and is_spinoff_subdir(parent):
                findings["spinoff_as_tv"].append({"id": item["id"], "title": item["title"], "file": rel[-100:]})
            if file["episode_kind"] == "tv" and file["episode"] is not None:
                by_ep[float(file["episode"])].append(rel)
        duplicates = {ep: paths for ep, paths in by_ep.items() if len(paths) > 1}
        if duplicates:
            findings["episode_duplicates"].append({
                "id": item["id"], "title": item["title"], "episodes": sorted(duplicates)[:10],
                "count": len(duplicates),
            })
    snapshot = connection.execute("select value_json from status_snapshots order by id desc limit 1").fetchone()
    payload = json.loads(snapshot["value_json"]) if snapshot else {}
    for item in payload.get("items") or []:
        for status in item.get("episode_statuses") or []:
            if status.get("status") == "complete" and not status.get("video_files"):
                findings["credit_as_tv"].append({
                    "id": item.get("id"), "title": item.get("title"), "episode": status.get("episode"),
                    "reason": "complete-without-video",
                })
            if status.get("status") == "missing" and status.get("video_files"):
                findings["credit_as_tv"].append({
                    "id": item.get("id"), "title": item.get("title"), "episode": status.get("episode"),
                    "reason": "missing-with-video",
                })
    return {"items": len(rows), "files": sum(len(item["files"]) for item in rows), "findings": findings}


def report(result: dict) -> int:
    findings = result["findings"]
    print(f"items={result['items']} files={result['files']}")
    hard = 0
    for key, rows in findings.items():
        print(f"\n{key}: {len(rows)}")
        for row in rows[:40]:
            print("  ", row)
        if key in {"spinoff_as_tv", "credit_as_tv"}:
            hard += len(rows)
    print(f"\nHARD_DEFECTS={hard}")
    return 1 if hard else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--json", action="store_true")
    arguments = parser.parse_args()
    result = audit(connect(arguments.db))
    if arguments.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    return report(result)


if __name__ == "__main__":
    raise SystemExit(main())
