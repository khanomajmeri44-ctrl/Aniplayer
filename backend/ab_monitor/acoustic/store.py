"""Persistent state helpers for acoustic settings, episode scans, fingerprints & song cache."""
from __future__ import annotations

import hashlib
import math
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..repositories.state import StateRepository

NS_SETTINGS = "acoustic_settings"
NS_EPISODE = "acoustic_episode"
NS_FP = "acoustic_fp"
NS_SERIES_SONG = "acoustic_series_song"
NS_STATUS = "acoustic_status"


def file_fingerprint_key(path: Path, *, observed: os.stat_result | None = None) -> str:
    """Identity of this file version, including replacements that retain mtime."""
    stat = path.stat() if observed is None else observed
    fields = (path.resolve(), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return hashlib.sha256("\0".join(map(str, fields)).encode("utf-8", "surrogateescape")).hexdigest()[:24]


class AcousticStore:
    """Thin WAL-safe storage facade backed by StateRepository cache namespaces."""

    def __init__(self, repository: StateRepository) -> None:
        self._repo = repository

    # ---- settings ----

    def get_settings(self) -> dict[str, Any]:
        entry = self._repo.get_cache_entry(NS_SETTINGS, "config")
        val = entry.get("value") if isinstance(entry, dict) else None
        raw = val if isinstance(val, dict) else {}
        enabled = bool(raw.get("enabled", False))
        song_enabled = bool(raw.get("song_recognize_enabled", False))
        return {
            "enabled": enabled,
            "song_recognize_enabled": song_enabled,
            "effective_song_recognize": enabled and song_enabled,
            "updated_at": float(raw.get("updated_at") or 0.0),
        }

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        song_recognize_enabled: bool | None = None,
    ) -> dict[str, Any]:
        current = self.get_settings()
        next_enabled = current["enabled"] if enabled is None else bool(enabled)
        next_song = current["song_recognize_enabled"] if song_recognize_enabled is None else bool(song_recognize_enabled)
        payload = {
            "enabled": next_enabled,
            "song_recognize_enabled": next_song,
            "updated_at": time.time(),
        }
        self._repo.set_cache(NS_SETTINGS, "config", payload)
        return self.get_settings()

    # ---- episode acoustic & song results ----

    def get_episode(self, file_key: str) -> dict[str, Any] | None:
        entry = self._repo.get_cache_entry(NS_EPISODE, file_key)
        val = entry.get("value") if isinstance(entry, dict) else None
        return dict(val) if isinstance(val, dict) else None

    def save_episode(self, file_key: str, record: dict[str, Any]) -> None:
        self._repo.set_cache(NS_EPISODE, file_key, record)

    def all_episode_records(self) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for _ns, key, entry in self._repo.iter_cache(NS_EPISODE):
            val = entry.get("value")
            if isinstance(val, dict):
                records[key] = val
        return records

    # ---- compact 2 Hz cross-episode fingerprints ----

    def save_fingerprint(
        self,
        bangumi_id: int,
        file_key: str,
        *,
        fp_b64: str,
        steps: int,
        duration: float,
    ) -> None:
        if bangumi_id <= 0 or not fp_b64 or steps <= 0:
            return
        self._repo.set_cache(
            NS_FP,
            f"{bangumi_id}:{file_key}",
            {
                "bangumi_id": int(bangumi_id),
                "file_key": file_key,
                "fp_b64": fp_b64,
                "steps": int(steps),
                "duration": float(duration),
                "ts": time.time(),
            },
        )

    def list_series_fingerprints(
        self,
        bangumi_id: int,
        *,
        aliases: Sequence[int] = (),
        exclude_file_key: str = "",
        exclude_path: str = "",
        exclude_episode: float | None = None,
        limit: int = 8,
    ) -> list[tuple[str, str, int, float]]:
        prefixes = tuple(f"{sid}:" for sid in (bangumi_id, *aliases) if sid > 0)
        if not prefixes:
            return []
        peers: list[tuple[float, str, str, int, float]] = []
        for _ns, key, entry in self._repo.iter_cache(NS_FP):
            if not key.startswith(prefixes):
                continue
            val = entry.get("value")
            if not isinstance(val, dict):
                continue
            fk = str(val.get("file_key") or "")
            if not fk or fk == exclude_file_key:
                continue
            fp_b64 = str(val.get("fp_b64") or "")
            steps = int(val.get("steps") or 0)
            dur = float(val.get("duration") or 0.0)
            if fp_b64 and steps > 0 and dur > 0:
                peers.append((float(val.get("ts") or 0.0), fk, fp_b64, steps, dur))
        peers.sort(key=lambda item: -item[0])
        if not exclude_path and exclude_episode is None:
            return [(fk, fp, st, du) for _, fk, fp, st, du in peers[:limit]]
        distinct: list[tuple[str, str, int, float]] = []
        seen_episodes: set[float] = set()
        for _, fk, fp, steps, duration in peers:
            if len(distinct) >= limit:
                break
            record = self.get_episode(fk)
            if record is None or record.get("path") == exclude_path:
                continue
            try:
                episode = float(record.get("episode") or 0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(episode) or episode <= 0 or episode == exclude_episode or episode in seen_episodes:
                continue
            seen_episodes.add(episode)
            distinct.append((fk, fp, steps, duration))
        return distinct

    # ---- cross-episode OP/ED song cache ----

    def get_series_song(self, bangumi_id: int, kind: str) -> dict[str, Any] | None:
        if bangumi_id <= 0 or kind not in {"op", "ed"}:
            return None
        entry = self._repo.get_cache_entry(NS_SERIES_SONG, f"{int(bangumi_id)}:{kind}")
        val = entry.get("value") if isinstance(entry, dict) else None
        return dict(val) if isinstance(val, dict) else None

    def save_series_song(
        self,
        bangumi_id: int,
        kind: str,
        song: dict[str, Any],
        *,
        source_file_key: str,
    ) -> None:
        if bangumi_id <= 0 or kind not in {"op", "ed"}:
            return
        self._repo.set_cache(
            NS_SERIES_SONG,
            f"{int(bangumi_id)}:{kind}",
            {
                "bangumi_id": int(bangumi_id),
                "kind": kind,
                "song": song,
                "source_file_key": source_file_key,
                "cached_at": time.time(),
            },
        )

    # ---- live scan status ----

    def get_status(self) -> dict[str, Any]:
        entry = self._repo.get_cache_entry(NS_STATUS, "progress")
        val = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(val, dict):
            return dict(val)
        return {
            "state": "idle",
            "reason": "",
            "scanned": 0,
            "total": 0,
            "segments_found": 0,
            "songs_matched": 0,
            "current_title": "",
            "updated_at": 0.0,
        }

    def save_status(self, status: dict[str, Any]) -> dict[str, Any]:
        payload = {**status, "updated_at": time.time()}
        self._repo.set_cache(NS_STATUS, "progress", payload)
        return payload

    # ---- cross-process scan trigger (web -> worker) ----

    def set_scan_trigger(self, *, bangumi_id: int | None = None) -> None:
        self._repo.set_cache(
            NS_STATUS,
            "trigger",
            {"ts": time.time(), "bangumi_id": int(bangumi_id) if bangumi_id else None},
        )

    def consume_scan_trigger(self) -> tuple[bool, int | None]:
        entry = self._repo.get_cache_entry(NS_STATUS, "trigger")
        val = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(val, dict) or not val.get("ts"):
            return False, None
        bid = val.get("bangumi_id")
        self._repo.delete_cache_entry(NS_STATUS, "trigger")
        return True, int(bid) if bid else None
