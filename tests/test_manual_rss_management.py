from __future__ import annotations

from pathlib import Path

import pytest
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions.engine import save_local_subscription
from ab_monitor.subscriptions.manual_rss import (
    delete_manual_rss,
    manual_rss_subscriptions,
    update_manual_rss,
)
from ab_monitor.subscriptions.store import SqliteSubscriptionStore

URL = "https://example.test/feed"
MIKAN_URL = "https://example.test/mikan"
RSS_ID = 2_000_000_001
BANGUMI_ID = 2_000_000_002


def _store(tmp_path: Path) -> tuple[StateRepository, SqliteSubscriptionStore]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    return repository, SqliteSubscriptionStore(repository)


def _seed(store: SqliteSubscriptionStore) -> None:
    store.upsert_rss({"id": RSS_ID, "url": URL, "name": "Show", "parser": "rss", "enabled": True})
    store.upsert_bangumi({
        "id": BANGUMI_ID,
        "rss_link": URL,
        "official_title": "Show",
        "group_name": "Group",
        "season": 1,
        "filter": "720p,RAW",
        "cover": "/api/v1/media/image?purpose=metadata&url=cover",
        "save_path": "/downloads/Show/Season 1",
    })
    store.upsert_rss({"id": 2_000_000_010, "url": MIKAN_URL, "name": "Mikan", "parser": "mikan"})
    store.upsert_bangumi({"id": 2_000_000_011, "rss_link": MIKAN_URL, "official_title": "Mikan", "group_name": "Mikan Group"})
    store.upsert_torrent({"id": 2_000_000_020, "bangumi_id": BANGUMI_ID, "rss_id": RSS_ID, "hash": "a" * 40, "name": "Show - 01"})


def test_lists_only_manual_rss_without_server_paths_or_tokens(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        items = manual_rss_subscriptions(store)
        assert len(items) == 1
        item = items[0]
        assert item["rss_id"] == RSS_ID
        assert item["bangumi_id"] == BANGUMI_ID
        assert item["title"] == "Show"
        assert item["group_name"] == "Group"
        assert item["season"] == 1
        assert item["filters"] == ["720p", "RAW"]
        assert item["cover"].startswith("/api/v1/media/image?")
        assert item["source_host"] == "example.test"
        assert "url" not in item and "save_path" not in item
    finally:
        repository.engine.dispose()


def test_update_changes_display_and_filters_but_not_save_path(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        updated = update_manual_rss(store, RSS_ID, {
            "title": "New Show",
            "group_name": "New Group",
            "season": 2,
            "filters": ["1080p", "合集"],
        })
        assert updated["title"] == "New Show"
        assert updated["group_name"] == "New Group"
        assert updated["season"] == 2
        assert updated["filters"] == ["1080p", "合集"]
        row = store.bangumi_by_rss(URL)[0]
        assert row["official_title"] == "New Show"
        assert row["title_raw"] == "New Show"
        assert row["season"] == 2
        assert row["filter"] == "1080p,合集"
        assert row["save_path"] == "/downloads/Show/Season 1"
        assert store.rss_by_id(RSS_ID)[0]["name"] == "New Show"
    finally:
        repository.engine.dispose()


def test_delete_stops_subscription_without_deleting_download_history(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        result = delete_manual_rss(store, RSS_ID)
        assert result["rss_id"] == RSS_ID
        assert "已下载" in result["message"]
        assert store.rss_by_id(RSS_ID) == []
        assert store.bangumi_by_rss(URL) == []
        assert [row for row in store.torrent_items() if row.get("bangumi_id") == BANGUMI_ID]
        assert len(store.torrent_items()) == 1

        readded = save_local_subscription(store, {"url": URL, "name": "Show", "parser": "rss"}, {"official_title": "Show", "rss_link": URL, "save_path": "/downloads/Show/Season 1"})
        assert readded["already_subscribed"] is False
        assert len(store.rss_by_url(URL)) == 1
        assert len(manual_rss_subscriptions(store)) == 1
    finally:
        repository.engine.dispose()


def test_rejects_missing_or_mikan_rows(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        with pytest.raises(ValueError, match="不存在"):
            update_manual_rss(store, 2_000_000_010, {"title": "X"})
        with pytest.raises(ValueError, match="不存在"):
            delete_manual_rss(store, 999)
    finally:
        repository.engine.dispose()
