"""Fixed operations adapting provider signatures to consuming domain ports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from ..integrations.qb import QbClient
from ..integrations.rss import RssClient


@dataclass(frozen=True, slots=True)
class CatalogQbOperations:
    provider: QbClient

    def torrents(self) -> list[dict[str, Any]]:
        return self.provider.torrents(validate_inventory=True)

    def server_state(self) -> dict[str, Any]:
        return self.provider.server_state()

    def torrent_files(self, info_hash: str) -> list[dict[str, Any]]:
        return self.provider.torrent_files(info_hash)

    def pause(self, info_hash: str) -> None:
        self.provider.pause(info_hash)


@dataclass(frozen=True, slots=True)
class RssOperations:
    provider: RssClient

    def registered_purpose(self, url: str) -> str:
        return self.provider.registered_purpose(url)

    def fetch_bytes(self, url: str, purpose: str | None = None) -> bytes:
        # Explicit None has always been forwarded by the original domain port.
        return self.provider.fetch_bytes(url, purpose=cast(str, purpose))

    def feed_items(self, url: str, *, force_refresh: bool = False,
                   purpose: str | None = None) -> list[dict[str, Any]]:
        return self.provider.feed_items(url, force_refresh=force_refresh, purpose=cast(str, purpose))

    def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.provider.episode_sources(ab, force_refresh=force_refresh)

    def last_feed_status(self, url: str) -> dict[str, Any] | None:
        return self.provider.last_feed_status(url)


@dataclass(frozen=True, slots=True)
class UploadEntryOperations:
    provider: QbClient

    def torrents(self) -> list[dict[str, Any]]:
        return self.provider.torrents()

    def add_torrent_bytes(self, data: bytes, name: str, save_path: str, *, tag: str | None = None) -> object:
        return self.provider.add_torrent_bytes(data, name, save_path, tag=tag)

    def delete_tag_definition(self, tag: str) -> None:
        self.provider.delete_tag_definition(tag)
