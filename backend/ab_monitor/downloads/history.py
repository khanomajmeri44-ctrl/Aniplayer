"""Replacement record rules and projections over a fixed history store."""

from __future__ import annotations

import copy
from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.clock import now_iso
from ..rules.resources import historical_episode
from ..rules.sources import magnet_from_source, mikan_rss_ids
from .ports import AtomicRecordCache, ReplacementHistoryStore

_T = TypeVar("_T")
_TORRENT_FILE_CHOICE_FIELDS = ("selected_video_path", "qb_selected_video_path", "qb_excluded_video_paths")


class CacheReplacementHistoryStore:
    def __init__(self, cache: AtomicRecordCache) -> None:
        self.cache = cache

    def read(self, bangumi_key: str) -> Any:
        return self.cache.get_any("replacement_history", bangumi_key)

    def update(self, bangumi_key: str, mutation: Callable[[Any], dict[str, Any]]) -> Any:
        return self.cache.update("replacement_history", bangumi_key, mutation)


class ReplacementHistoryService:
    def __init__(
        self,
        store: ReplacementHistoryStore,
        *,
        timestamp: Callable[[], str] = now_iso,
        execution: ExecutionControl | None = None,
    ) -> None:
        self.store, self.timestamp = store, timestamp
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    @staticmethod
    def _normalize(value: Any) -> dict[str, Any]:
        value = value or {}
        if not isinstance(value, dict):
            return {"episodes": {}}
        history = copy.deepcopy(value)
        if not isinstance(history.get("episodes"), dict):
            history["episodes"] = {}
        return history

    def replacement_history(self, bangumi_id: int) -> dict[str, Any]:
        self.execution.checkpoint()
        key = str(int(bangumi_id))
        return self._normalize(self._observe(partial(self.store.read, key)))

    def record_replacement_history(
        self, ab: dict[str, Any], group: dict[str, Any], submitted: list[dict[str, Any]]
    ) -> None:
        self.execution.checkpoint()
        key = str(int(ab["id"]))

        def mutation(current: Any) -> dict[str, Any]:
            self.execution.checkpoint()
            history = self._normalize(current)
            episodes = history.setdefault("episodes", {})
            file_choices = history.get("file_choices")
            if not isinstance(file_choices, dict):
                file_choices = {}
            for item in submitted:
                ep = historical_episode(item.get("episode"))
                if ep is None:
                    continue
                episode_kind = "sp" if item.get("episode_kind") == "sp" else "tv"
                key = f"sp:{ep}" if episode_kind == "sp" else str(ep)
                record = {
                    "episode": ep,
                    "group_id": int(group["id"]),
                    "group_name": group.get("name"),
                    "rss_url": group.get("rss_url"),
                    "hash": item.get("hash"),
                    "title": item.get("title"),
                    "submitted_at": self._observe(self.timestamp),
                }
                if item.get("url"):
                    record["url"] = item.get("url")
                if item.get("magnet"):
                    record["magnet"] = item.get("magnet")
                for field in _TORRENT_FILE_CHOICE_FIELDS:
                    if item.get(field):
                        record[field] = item[field]
                if episode_kind == "sp":
                    record["episode_kind"] = "sp"
                if record.get("qb_selected_video_path") and record.get("hash"):
                    file_choices[str(record["hash"]).lower()] = record
                episodes[key] = record
            if file_choices:
                history["file_choices"] = file_choices
            history["updated_at"] = self._observe(self.timestamp)
            self.execution.checkpoint()
            return history

        # Both existing cache implementations read the latest value and replace
        # it under their mutation lock. The callback checks after lock waiting.
        self._observe(partial(self.execution.commit, partial(self.store.update, key, mutation)))

    def subtitle_info_for(self, ab: dict[str, Any]) -> dict[str, Any]:
        return self._observe(partial(self._subtitle_info, ab))

    def _subtitle_info(self, ab: dict[str, Any]) -> dict[str, Any]:
        mikan_id, subgroup_id = mikan_rss_ids(ab.get("rss_link"))
        history = self.replacement_history(int(ab["id"]))
        value = history.get("episodes")
        raw_replacements = value if isinstance(value, dict) else {}
        replacements = []
        for key, entry in raw_replacements.items():
            if not isinstance(entry, dict):
                continue
            ep = historical_episode(entry.get("episode") or str(key).removeprefix("sp:"))
            if ep is None:
                continue
            projected = {
                "episode": ep,
                "group_id": entry.get("group_id"),
                "group_name": entry.get("group_name"),
                "rss_url": entry.get("rss_url"),
                "hash": entry.get("hash"),
                "title": entry.get("title"),
                "submitted_at": entry.get("submitted_at"),
            }
            if entry.get("episode_kind") == "sp" or str(key).startswith("sp:"):
                projected["episode_kind"] = "sp"
            for field in _TORRENT_FILE_CHOICE_FIELDS:
                if entry.get(field):
                    projected[field] = entry[field]
            replacements.append(projected)
        replacements.sort(key=lambda item: (item.get("episode_kind") == "sp", item["episode"]))
        return {
            "current": {
                "group_name": ab.get("group_name"),
                "subgroup_id": subgroup_id,
                "mikan_id": mikan_id,
                "rss_link": ab.get("rss_link"),
            },
            "replacements": replacements,
            "updated_at": history.get("updated_at"),
        }

    def replacement_history_sources(self, ab: dict[str, Any]) -> list[dict[str, Any]]:
        return self._observe(partial(self._sources, ab))

    def _sources(self, ab: dict[str, Any]) -> list[dict[str, Any]]:
        history = self.replacement_history(int(ab["id"]))
        value = history.get("episodes")
        raw_replacements = value if isinstance(value, dict) else {}
        sources = []
        known_hashes = {str(entry.get("hash") or "").lower() for entry in raw_replacements.values()
                        if isinstance(entry, dict) and entry.get("qb_selected_video_path")}
        archived = history.get("file_choices")
        archived_choices = ([(str(key), entry) for key, entry in archived.items() if key not in known_hashes]
                            if isinstance(archived, dict) else [])
        for key, entry in [*raw_replacements.items(), *archived_choices]:
            if not isinstance(entry, dict):
                continue
            ep = historical_episode(entry.get("episode") or str(key).removeprefix("sp:"))
            if ep is None:
                continue
            title = entry.get("title") or ""
            info_hash = (entry.get("hash") or "").lower().strip()
            source = {
                "episode": ep,
                "source_type": "replacement_history",
                "name": title,
                "hash": info_hash or None,
                "url": entry.get("url") or "",
                "magnet": entry.get("magnet") or magnet_from_source(title, entry.get("url"), info_hash),
                "rss_url": entry.get("rss_url"),
                "group_id": entry.get("group_id"),
                "group_name": entry.get("group_name"),
                "submitted_at": entry.get("submitted_at"),
                "bangumi_id": int(ab["id"]),
            }
            if entry.get("episode_kind") == "sp" or str(key).startswith("sp:"):
                source["episode_kind"] = "sp"
            for field in _TORRENT_FILE_CHOICE_FIELDS:
                if entry.get(field):
                    source[field] = entry[field]
            if source.get("hash") or source.get("url") or source.get("magnet"):
                sources.append(source)
        return sources
