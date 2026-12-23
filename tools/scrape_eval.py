#!/usr/bin/env python3
"""Offline scrape-accuracy evaluator against a real production file listing.

Reads a production file listing (one video path per line, container paths
under the configured roots) plus a production media_items export, replays the
scanner's itemization + the scraper's bangumi candidate pipeline against the
live bangumi API (disk-cached), and reports per-item decisions so accuracy
can be compared against expected outcomes.

Usage:
  python tools/scrape_eval.py --files production_files.txt \
      [--expected expected.json] [--only SUBSTR] [--refresh]

Everything is read-only against production; the listing is captured
beforehand via ssh (see docs/handoffs/pending registration).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))

from ab_monitor.services.media_library import (  # noqa: E402
    MediaLibraryService,
    _refine_item_identity,
)

ROOTS = {  # container root -> (root_id, host alias used in listing)
    "/media": 1,
    "/mnt/library/Bangumi": 2,
}
CACHE_PATH = Path("/tmp/aniplayer-scrape-audit/bgm_search_cache.json")
USER_AGENT = "AniPlayer/0.1 (AutoBangumi status dashboard)"


class DiskSearchCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, namespace: str, key: str, ttl: float | None = None) -> dict | None:
        row = self.data.get(f"{namespace}:{key}")
        return row if isinstance(row, dict) else None

    def get_any(self, namespace: str, key: str) -> dict | None:
        return self.get(namespace, key)

    def set(self, namespace: str, key: str, payload: dict) -> None:
        self.data[f"{namespace}:{key}"] = payload

    def flush(self) -> None:
        self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")


def _build_opener() -> urllib.request.OpenerDirector:
    """Route through the LAN mihomo proxy when direct TLS keeps failing."""
    proxy = os.environ.get("SCRAPE_EVAL_PROXY", "http://192.0.2.10:7897")
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    ) if proxy else urllib.request.build_opener()


class CachedBangumi:
    """search_subject transport with on-disk caching; force bypasses cache."""

    def __init__(self, cache: DiskSearchCache) -> None:
        self.cache = cache
        self.calls = 0

    def search_subject(self, query: str, force_refresh: bool = False, types: list[int] | None = None) -> dict:
        import hashlib

        key = hashlib.sha256(json.dumps([query.casefold(), types], ensure_ascii=False).encode("utf-8")).hexdigest()
        if not force_refresh:
            hit = self.cache.get("media_bangumi_search", key)
            if hit is not None:
                return hit
        payload = {"keyword": query, "sort": "match", "filter": {"type": types or [2]}}
        request = urllib.request.Request(
            "https://api.bgm.tv/v0/search/subjects",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        opener = _build_opener()
        for attempt in range(4):
            try:
                with opener.open(request, timeout=20) as response:
                    value = json.loads(response.read().decode("utf-8"))
                self.calls += 1
                self.cache.set("media_bangumi_search", key, value)
                time.sleep(0.4)
                return value
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
                if attempt == 2:
                    raise
                print(f"  retry {query!r}: {exc}", file=sys.stderr)
                time.sleep(1.5)
        return {}


def build_service(cache: DiskSearchCache) -> Any:
    """Duck-typed self carrying only what _bangumi_candidates touches."""
    fake: Any = SimpleNamespace()
    fake.capabilities = SimpleNamespace(bangumi=CachedBangumi(cache), cache=cache)
    fake._scan_external = lambda operation, *args, **kwargs: operation(*args, **kwargs)
    fake._scan_commit = lambda operation, *args, **kwargs: operation(*args, **kwargs)
    fake._bangumi_candidates = MediaLibraryService._bangumi_candidates.__get__(fake)
    return fake


def load_files(listing: Path) -> dict[int, list[Path]]:
    files: dict[int, list[Path]] = {1: [], 2: []}
    for line in listing.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        for container_root, root_id in ROOTS.items():
            if line.startswith(container_root + "/"):
                files[root_id].append(Path(line))
                break
    return files


def layout_mode(root: Path, videos: list[Path]) -> str:
    direct = sum(1 for path in videos if path.parent == root)
    return "single" if direct and direct >= max(1, len(videos) // 2) else "library"


def itemize(root: Path, videos: list[Path]) -> dict[str, dict]:
    """Replay _item_folder/_item_identity grouping; returns rel-dir -> item."""
    mode = layout_mode(root, videos)
    grouped: dict[Path, list[Path]] = {}
    for path in videos:
        grouped.setdefault(MediaLibraryService._item_folder(root, path, mode), []).append(path)
    items: dict[str, dict] = {}
    for item_dir, item_videos in sorted(grouped.items(), key=lambda pair: str(pair[0]).casefold()):
        identity = MediaLibraryService._item_identity(root, item_dir)
        identity = _refine_item_identity(identity, [path.name for path in sorted(item_videos)])
        rel = "." if item_dir == root else item_dir.relative_to(root).as_posix()
        items[rel] = {
            "identity": identity,
            "files": [str(v.relative_to(item_dir)) for v in sorted(item_videos)],
        }
    return items


def evaluate_scrape(service: Any, items: dict[str, dict], only: str | None) -> list[dict]:
    report = []
    for rel, entry in items.items():
        if only and only not in rel:
            continue
        identity = entry["identity"]
        item = {
            "id": 0,
            "title": identity["title"],
            "folder_name": Path(rel).name,
            "year": identity.get("year"),
            "season": identity.get("season", 1),
            "installment_kind": identity.get("installment_kind", "tv"),
            "metadata": {},
        }
        try:
            candidates = service._bangumi_candidates(item, force=False)
        except Exception as exc:
            report.append({"rel": rel, "error": f"{type(exc).__name__}: {exc}", **summarize(identity)})
            continue
        top = candidates[0] if candidates else None
        auto = bool(top and float(top.get("score") or 0) >= 0.88)
        report.append({
            "rel": rel,
            "identity": {
                "title": identity.get("title"),
                "year": identity.get("year"),
                "season": identity.get("season"),
                "kind": identity.get("installment_kind"),
                "normalized": identity.get("normalized_title"),
            },
            "auto": auto,
            "top": describe(top),
            "runner_up": describe(candidates[1]) if len(candidates) > 1 else None,
            "candidates": [describe(row) for row in candidates[:5]],
            "files": len(entry["files"]),
        })
    return report


def describe(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "provider_id": row.get("provider_id"),
        "title": row.get("title"),
        "score": row.get("score"),
        "year": row.get("year"),
        "rank": row.get("search_rank"),
    }


def summarize(identity: dict) -> dict:
    return {"identity": {k: identity.get(k) for k in ("title", "year", "season", "installment_kind")}}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", default="/tmp/aniplayer-scrape-audit/production_files.txt")
    parser.add_argument("--out", default="/tmp/aniplayer-scrape-audit/eval_report.json")
    parser.add_argument("--only", default=None, help="substring filter on relative path")
    parser.add_argument("--refresh", action="store_true", help="ignore search cache")
    parser.add_argument("--skip-scrape", action="store_true", help="itemization-only pass")
    parser.add_argument("--grep", default=None, help="print report rows whose rel matches")
    args = parser.parse_args()

    cache = DiskSearchCache(CACHE_PATH)
    files = load_files(Path(args.files))
    all_items: dict[int, dict[str, dict]] = {}
    for root_id, videos in files.items():
        container_root = next(k for k, v in ROOTS.items() if v == root_id)
        root = Path(container_root)
        all_items[root_id] = itemize(root, videos)
        print(f"root{root_id} ({container_root}): {len(videos)} files -> {len(all_items[root_id])} items")

    if args.skip_scrape:
        for root_id, items in all_items.items():
            for rel, entry in sorted(items.items()):
                identity = entry["identity"]
                print(f"root{root_id}  {rel!r}  title={identity.get('title')!r} "
                      f"S{identity.get('season')} {identity.get('installment_kind')} "
                      f"year={identity.get('year')} files={len(entry['files'])}")
        return

    service = build_service(cache)
    report = []
    for root_id, items in all_items.items():
        rows = evaluate_scrape(service, items, args.only)
        for row in rows:
            row["root_id"] = root_id
        report.extend(rows)
    cache.flush()

    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    auto_count = sum(1 for row in report if row.get("auto"))
    print(f"\n{len(report)} items evaluated, {auto_count} would auto-match (>=0.88); "
          f"{service.capabilities.bangumi.calls} live searches")
    print(f"report: {args.out}")
    for row in report:
        if row.get("error"):
            print(f"ERR  {row['rel']}: {row['error']}")
        elif args.grep and args.grep in row["rel"]:
            top = row.get("top") or {}
            print(f"{'AUTO' if row.get('auto') else 'review'}  {row['rel'][:60]!r} "
                  f"S{row['identity']['season']} {row['identity']['kind']} "
                  f"-> {top.get('title')} ({top.get('provider_id')}, {top.get('score')})")


if __name__ == "__main__":
    main()
