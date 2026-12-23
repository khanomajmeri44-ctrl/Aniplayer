"""Metadata-only refresh of available items, fenced against concurrent edits."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from ..repositories.media import RESCRAPE_SCOPE, MediaRepository, MediaScanScopeChanged

LOG = logging.getLogger("uvicorn.error.media_rescrape")


def rescrape_items(repository: MediaRepository, roots: list[int], scrape: Callable[..., dict[str, Any]],
                   checkpoint: Callable[[], None], progress: Callable[[int, str], Any]) -> dict[str, Any]:
    scope = set(roots)
    items = [i for i in repository.list_items(available_only=True) if i["root_id"] in scope]
    total = len(items)
    counts = dict(matched=0, review=0, unmatched=0, skipped=0, failed=0)
    failed_ids: list[int] = []
    for index, item in enumerate(items, 1):
        checkpoint()
        root = repository.get_root(item["root_id"])
        if not root or not root["enabled"]:
            counts["skipped"] += 1
        else:
            token = RESCRAPE_SCOPE.set((item["id"], item["updated_at"], root["id"], root["updated_at"]))
            try:
                result = scrape(item["id"], force=True) or {}
                state = result.get("scrape_state")
                if state not in {"matched", "review", "unmatched"} or (result.get("metadata") or {}).get("scrape_errors"):
                    counts["failed"] += 1
                    failed_ids.append(item["id"])
                else:
                    counts[state] += 1
            except InterruptedError:
                raise
            except MediaScanScopeChanged:
                counts["skipped"] += 1
            except Exception as exc:
                counts["failed"] += 1
                failed_ids.append(item["id"])
                LOG.warning("bulk rescrape failed item=%s type=%s", item["id"], type(exc).__name__)
            finally:
                RESCRAPE_SCOPE.reset(token)
        checkpoint()
        progress(4 + int(index / total * 90), f"正在重新刮削 {index}/{total}...")
    return {**counts, "total": total, "rescraped": total - counts["failed"] - counts["skipped"],
            "failed_item_ids": failed_ids[:100]}
