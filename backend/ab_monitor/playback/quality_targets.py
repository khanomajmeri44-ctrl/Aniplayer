"""Queue identities and bounded catalogue hints for background quality measurement."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .files import parse_media_source_version


@dataclass(frozen=True, slots=True)
class QualityTarget:
    bangumi_id: int
    episode: float
    file_index: int = 0
    episode_kind: str = "tv"
    source_version: str | None = None

    def __post_init__(self) -> None:
        if type(self.bangumi_id) is not int or not 1 <= self.bangumi_id < 2 ** 63:
            raise ValueError("invalid quality media id")
        if type(self.episode) not in (int, float) or not 0 <= self.episode <= 100_000:
            raise ValueError("invalid quality episode")
        if type(self.file_index) is not int or not 0 <= self.file_index <= 10_000:
            raise ValueError("invalid quality media selection")
        if self.episode_kind not in ("tv", "sp"):
            raise ValueError("invalid quality episode kind")
        if self.source_version is not None:
            parse_media_source_version(self.source_version)

    @classmethod
    def from_payload(cls, payload: object) -> QualityTarget:
        required = {"bangumi_id", "episode", "file_index"}
        if (not isinstance(payload, dict) or not required <= payload.keys()
                or payload.keys() - required - {"episode_kind", "source_version"}):
            raise ValueError("invalid quality job media selection")
        if "source_version" in payload:
            parse_media_source_version(payload["source_version"])
        return cls(**payload)

    def payload(self) -> dict[str, Any]:
        # Old, unpinned TV jobs stay readable across upgrades.
        row: dict[str, Any] = {"bangumi_id": self.bangumi_id, "episode": self.episode, "file_index": self.file_index}
        if self.episode_kind != "tv":
            row["episode_kind"] = self.episode_kind
        if self.source_version is not None:
            row["source_version"] = self.source_version
        return row

    def key(self) -> str:
        # An index is a selection hint. A file that moves in the ordering keeps
        # its own cooldown, and a replacement at the same index starts fresh.
        selection = self.source_version or str(self.file_index)
        kind = "sp:" if self.episode_kind == "sp" else ""
        return f"{kind}{self.bangumi_id}:{self.episode:.6f}:{selection}"

    def matches(self, payload: object) -> bool:
        try:
            return self.key() == self.from_payload(payload).key()
        except ValueError:
            return False


def _episode(raw: object, aliases: dict[str, Any]) -> float | None:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not 0 <= raw <= 100_000:
        return None
    value = float(raw)
    key = str(int(value)) if value.is_integer() else str(value)
    mapped = aliases.get(key, aliases.get(str(value), value))
    if isinstance(mapped, bool):
        return None
    try:
        episode = float(mapped)
    except (ValueError, TypeError, OverflowError):
        return None
    return episode if math.isfinite(episode) and 0 <= episode <= 100_000 else None


def scheduled_targets(snapshot: dict[str, Any] | None) -> tuple[QualityTarget, ...]:
    """Create index hints only. Authorization and final ordering belong to PlaybackSourcesService."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("items"), (list, tuple)):
        return ()
    newest: dict[tuple[int, str, float], int] = {}
    locations: dict[tuple[int, str, float], set[tuple[str, str]]] = {}
    for item in snapshot["items"]:
        if not isinstance(item, dict) or isinstance(item.get("id"), bool):
            continue
        try:
            bangumi_id = int(item.get("id") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if not 1 <= bangumi_id < 2 ** 63:
            continue
        local = item.get("local")
        if not isinstance(local, dict) or not isinstance(local.get("files"), (list, tuple)):
            continue
        numbering = item.get("numbering")
        aliases = numbering.get("episode_aliases") if isinstance(numbering, dict) else None
        for row in local["files"]:
            if not isinstance(row, dict) or row.get("kind") != "video" or row.get("completed") is not True:
                continue
            info = row.get("media_info")
            if row.get("truncated") is True or (isinstance(info, dict) and info.get("truncated") is True):
                continue
            kind = row.get("episode_kind") or "tv"
            episode = _episode(row.get("episode"), aliases if isinstance(aliases, dict) else {})
            if episode is None or kind not in ("tv", "sp"):
                continue
            try:
                mtime = int(row.get("mtime_ns") or 0)
            except (TypeError, ValueError, OverflowError):
                mtime = 0
            key = (bangumi_id, kind, episode)
            newest[key] = max(newest.get(key, mtime), mtime)
            relative = row.get("path_relative") or row.get("relative") or row.get("name") or ""
            locations.setdefault(key, set()).add((str(row.get("scan_path_index") or 0), str(relative)))
    # Paths never enter the queue. The authority may filter files after the
    # snapshot, in which case an out-of-range hint simply yields no work.
    ordered = sorted(newest, key=lambda k: (-newest[k], k[0], k[2], k[1] != "tv"))
    return tuple(
        QualityTarget(key[0], key[2], index, key[1])
        for key in ordered for index in range(min(len(locations[key]), 10_001))
    )
