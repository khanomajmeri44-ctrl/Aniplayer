from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest
from ab_monitor.repositories.state import StateRepository
from ab_monitor.rules.torrent_deletion import qb_media_path
from ab_monitor.subscriptions.engine import (
    ENGINE_ID_BASE,
    SubscriptionEngine,
    allocate_engine_ids,
    save_local_subscription,
)
from ab_monitor.subscriptions.store import SqliteSubscriptionStore

URL = "https://example.test/feed"
SAVE_PATH = "/downloads/Show/Season 1"


class MemoryCache:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], object] = {}

    def get(self, section: str, key: str, ttl: int):
        return copy.deepcopy(self.values.get((section, key)))

    def get_any(self, section: str, key: str):
        return copy.deepcopy(self.values.get((section, key)))

    def set(self, section: str, key: str, value: object) -> None:
        self.values[(section, key)] = copy.deepcopy(value)


def _store(tmp_path: Path) -> tuple[StateRepository, SqliteSubscriptionStore]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    return repository, SqliteSubscriptionStore(repository)


def _seed(store: SqliteSubscriptionStore, *, offset: int = 0, save_path: str = SAVE_PATH) -> None:
    store.upsert_rss({"id": 2, "url": URL, "name": "Show", "parser": "mikan", "enabled": True})
    store.upsert_bangumi({
        "id": 9,
        "rss_link": URL,
        "official_title": "Show",
        "save_path": save_path,
        "episode_offset": offset,
        "filter": "RAW",
        "deleted": False,
        "archived": False,
    })


def _item(title: str) -> dict[str, object]:
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()
    return {
        "name": title,
        "url": f"https://example.test/{digest}.torrent",
        "hash": digest,
        "magnet": f"magnet:?xt=urn:btih:{digest}",
        "is_collection": False,
    }


def _engine(store, cache, feed, add_source=None, *, shadow=True, torrents=None, confirm_submission=None):
    def match_paths(actual, expected):
        target = qb_media_path(expected)
        return target is not None and qb_media_path(actual) == target

    return SubscriptionEngine(
        store=store,
        feed=lambda url, **options: feed(url, **options) if callable(feed) else feed,
        add_source=add_source or (lambda **kwargs: None),
        save_paths_match=match_paths,
        confirm_submission=confirm_submission or (lambda info_hash, path: {"hash": info_hash, "save_path": path}),
        settings=lambda: {
            "subscription_engine_enabled": True,
            "subscription_engine_dry_run": shadow,
        },
        cache=cache,
        torrents=torrents,
        clock=lambda: 1000.0,
    )


def test_manual_rss_polls_with_general_purpose(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        store.upsert_rss({"id": 2, "url": URL, "name": "Show", "parser": "rss", "enabled": True})
        purposes: list[str | None] = []

        def feed(_url, **options):
            purposes.append(options.get("purpose"))
            return []

        summary = _engine(store, MemoryCache(), feed).run_once()
        assert summary["feeds"] == 1
        assert purposes == ["general"]

        # Legacy rows without a parser keep the historical Mikan route.
        store.upsert_rss({"id": 2, "url": URL, "name": "Show", "enabled": True})
        purposes.clear()
        _engine(store, MemoryCache(), feed).run_once()
        assert purposes == ["mikan"]
    finally:
        repository.engine.dispose()


def test_shadow_mode_computes_decisions_with_zero_side_effects(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        duplicate_title = "[G] Show - 01 [1080p][CHS]"
        duplicate = _item(duplicate_title)
        store.upsert_torrent({
            "id": ENGINE_ID_BASE + 1,
            "bangumi_id": 9,
            "rss_id": 2,
            "hash": duplicate["hash"],
            "name": duplicate_title,
            "url": duplicate["url"],
        })
        feed = [
            _item("[G] Show - 03 [1080p][CHS]"),
            duplicate,
            _item("[G] Show - 04 [RAW][1080p]"),
            _item("[G] Show 没有集数的标题"),
            _item("[G] Show - 05-06 [1080p][CHS]"),
            _item("[G] Show NCED [1080p]"),
        ]
        calls: list[dict[str, object]] = []
        cache = MemoryCache()
        summary = _engine(store, cache, feed, lambda **kwargs: calls.append(kwargs)).run_once()

        assert summary["mode"] == "shadow"
        assert summary["subscriptions"] == 1
        assert summary["feeds"] == 1
        assert summary["polled"] == 6
        assert summary["new_episodes"] == 1
        assert summary["submitted"] == 0
        assert summary["skipped"] == 4
        assert summary["parse_failures"] == 1
        assert summary["errors"] == 0
        assert any(sample.get("decision") == "download" for sample in summary["samples"])
        assert calls == []
        assert len(store.torrent_items()) == 1
        assert cache.get("subscription_engine", "last", 0) == summary

        second = _engine(store, cache, feed, lambda **kwargs: calls.append(kwargs)).run_once()
        assert second["new_episodes"] == 0
        assert second["skipped"] == 6
        assert second["parse_failures"] == 0
        assert calls == []
    finally:
        repository.engine.dispose()


@pytest.mark.parametrize("save_path", [SAVE_PATH, f"{SAVE_PATH} "])
def test_live_mode_adds_once_and_dedupes_from_the_table(tmp_path: Path, save_path: str) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store, offset=12, save_path=save_path)
        feed = [_item("[G] Show - 03 [1080p][CHS]")]
        calls: list[dict[str, object]] = []
        cache = MemoryCache()
        engine = _engine(store, cache, feed, lambda **kwargs: calls.append(kwargs), shadow=False)
        first = engine.run_once()

        assert first["mode"] == "live"
        assert first["submitted"] == 1
        assert first["errors"] == 0
        assert len(calls) == 1
        assert calls[0]["save_path"] == save_path
        rows = store.torrent_items()
        assert len(rows) == 1
        row = rows[0]
        assert row["id"] >= ENGINE_ID_BASE
        assert row["bangumi_id"] == 9
        assert row["rss_id"] == 2
        assert row["episode"] == 15
        assert row["episode_kind"] == "tv"
        assert row["save_path"] == save_path
        assert row["engine"] is True
        assert row["hash"] == feed[0]["hash"]

        second = engine.run_once()
        assert second["submitted"] == 0
        assert second["skipped"] == 1
        assert len(calls) == 1
        assert len(store.torrent_items()) == 1
    finally:
        repository.engine.dispose()


def test_live_mode_records_episode_already_in_qb_without_adding_it(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        feed = [_item("[G] Show - 02 [1080p][CHS]")]
        calls: list[dict[str, object]] = []
        cache = MemoryCache()
        engine = _engine(
            store, cache, feed, lambda **kwargs: calls.append(kwargs), shadow=False,
            torrents=lambda: [{"hash": feed[0]["hash"], "save_path": SAVE_PATH}],
        )
        summary = engine.run_once()
        assert summary["submitted"] == 0
        assert summary["skipped"] == 1
        assert calls == []
        rows = store.torrent_items()
        assert len(rows) == 1
        assert rows[0]["hash"] == feed[0]["hash"]
        assert any(sample.get("decision") == "already_in_qb" for sample in summary["samples"])
    finally:
        repository.engine.dispose()


def test_live_mode_failure_writes_nothing_and_waits_for_cooldown(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        feed = [_item("[G] Show - 07 [1080p][CHS]")]
        calls: list[dict[str, object]] = []

        def fail(**kwargs):
            calls.append(kwargs)
            raise OSError("qB unavailable")

        cache = MemoryCache()
        engine = _engine(store, cache, feed, fail, shadow=False)
        first = engine.run_once()
        assert first["errors"] == 1
        assert first["submitted"] == 0
        assert store.torrent_items() == []
        assert len(calls) == 1

        second = engine.run_once()
        assert second["skipped"] == 1
        assert second["errors"] == 0
        assert len(calls) == 1
        assert store.torrent_items() == []
    finally:
        repository.engine.dispose()




def test_engine_ids_are_monotonic_and_reserved(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        first = allocate_engine_ids(repository, 2)
        assert first[0] >= ENGINE_ID_BASE
        assert first[1] == first[0] + 1
        store.upsert_torrent({"id": first[1], "bangumi_id": 9, "rss_id": 2, "episode": 1})
        following = allocate_engine_ids(repository, 1)
        assert following[0] > first[1]
        assert store.torrent_by_id(first[1])[0]["id"] == first[1]
    finally:
        repository.engine.dispose()


def test_engine_namespace_stays_clear_of_media_virtual_ids(tmp_path: Path) -> None:
    # 目录把订阅 id 当公共卡 id 发布, 媒体卡虚拟 id = 1e9+media.id。两段共线
    # 时目录出现重复 id(生产 2026-10-26 佐藤订阅卡/银之匙媒体卡同 id, 前端
    # React key 冲突复制卡片), 引擎命名空间必须整段让出 1e9。
    from ab_monitor.rules.media_catalog import MEDIA_ID_OFFSET

    assert ENGINE_ID_BASE >= MEDIA_ID_OFFSET + 500_000_000
    repository, store = _store(tmp_path)
    try:
        ids = allocate_engine_ids(repository, 4)
        assert all(value >= ENGINE_ID_BASE for value in ids)
        # 已存在的 1e9 段存量行不会把新分配拉回旧段。
        store.upsert_bangumi({"id": MEDIA_ID_OFFSET + 1, "rss_link": URL, "official_title": "Legacy"})
        following = allocate_engine_ids(repository, 1)
        assert following[0] >= ENGINE_ID_BASE
    finally:
        repository.engine.dispose()


def test_local_subscription_is_idempotent_and_uses_engine_ids(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        rss = {"name": "Show", "url": URL, "aggregate": False, "parser": "mikan", "enabled": True}
        bangumi = {
            "official_title": "Show",
            "rss_link": URL,
            "save_path": SAVE_PATH,
            "deleted": False,
            "archived": False,
            "added": True,
        }
        first = save_local_subscription(store, rss, bangumi)
        assert first["local"] is True
        assert first["already_subscribed"] is False
        assert first["rss_id"] >= ENGINE_ID_BASE
        assert first["bangumi_id"] >= ENGINE_ID_BASE
        second = save_local_subscription(store, rss, bangumi)
        assert second["already_subscribed"] is True
        assert second["rss_id"] == first["rss_id"]
        assert len(store.rss_items()) == 1
        assert len(store.bangumi_items()) == 1
        assert store.rss_by_url(URL)[0]["id"] == first["rss_id"]
        assert store.bangumi_by_rss(URL)[0]["id"] == first["bangumi_id"]
    finally:
        repository.engine.dispose()


def test_engine_deduplicates_same_episode_variants_and_picks_highest_quality(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        item_720 = _item("[黒ネズミたち] Show - 08 (ABEMA 1280x720 AVC AAC MKV)")
        item_1080 = _item("[黒ネズミたち] Show - 08 (B-Global 1920x1080 HEVC AAC MKV)")
        submitted: list[str] = []
        cache = MemoryCache()
        engine = _engine(
            store,
            cache,
            [item_720, item_1080],
            add_source=lambda **kwargs: submitted.append(str(kwargs.get("title") or "")),
            shadow=False,
        )
        first = engine.run_once()
        assert first["submitted"] == 1
        assert len(submitted) == 1
        assert "1920x1080" in submitted[0]
        # 第二轮轮询时同集 720p 已被标记为 seen, 不应重复下载。
        second = engine.run_once()
        assert second["submitted"] == 0
        assert len(submitted) == 1
    finally:
        repository.engine.dispose()


def test_live_mode_does_not_record_another_download_directory(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        feed = [_item("[G] Show - 02 [1080p][CHS]")]
        calls: list[dict[str, object]] = []
        engine = _engine(
            store, MemoryCache(), feed, lambda **kwargs: calls.append(kwargs), shadow=False,
            torrents=lambda: [{"hash": feed[0]["hash"], "save_path": "/downloads/Other"}],
        )
        summary = engine.run_once()
        assert summary["errors"] == 1
        assert calls == []
        assert store.torrent_items() == []
    finally:
        repository.engine.dispose()


def test_live_mode_waits_for_confirmation_before_recording(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        item = _item("[G] Show - 02 [1080p][CHS]")
        calls: list[tuple[str, str]] = []

        def confirm(info_hash, path):
            calls.append((info_hash, path))
            return None

        engine = _engine(store, MemoryCache(), [item], shadow=False, confirm_submission=confirm)
        summary = engine.run_once()
        assert calls == [(item["hash"], SAVE_PATH)]
        assert summary["submitted"] == 0 and summary["errors"] == 1
        assert store.torrent_items() == []
    finally:
        repository.engine.dispose()


def test_live_mode_binds_and_records_the_verified_hash_of_a_hashless_source(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        source = {**_item("[G] Show - 02 [1080p][CHS]"), "hash": None, "magnet": None}
        actual_hash = "f" * 40
        checked = []
        engine = _engine(
            store, MemoryCache(), [source], shadow=False,
            add_source=lambda **kwargs: {"hash": actual_hash, "submit_source_type": "torrent"},
            confirm_submission=lambda digest, directory: (
                checked.append((digest, directory)) or {"hash": digest, "save_path": directory}
            ),
        )
        summary = engine.run_once()
        assert summary["submitted"] == 1
        assert checked == [(actual_hash, SAVE_PATH)]
        assert store.torrent_items()[0]["hash"] == actual_hash
    finally:
        repository.engine.dispose()


@pytest.mark.parametrize("foreign_path", [False, True])
def test_live_poll_matches_hybrid_metadata_without_resubmitting(tmp_path: Path, foreign_path: bool) -> None:
    repository, store = _store(tmp_path)
    try:
        _seed(store)
        source = _item("[G] Show - 02 [1080p][CHS]")
        legacy = source["hash"]
        v2 = "c" * 64
        task = {
            "hash": v2[:40], "save_path": "/downloads/Other" if foreign_path else SAVE_PATH,
            "magnet_uri": f"magnet:?xt=urn:btih:{legacy}&xt=urn:btmh:1220{v2}",
        }
        calls = []
        engine = _engine(
            store, MemoryCache(), [source], shadow=False, torrents=lambda: [task],
            add_source=lambda **kwargs: calls.append(kwargs), confirm_submission=lambda *_: task,
        )
        result = engine.run_once()
        assert calls == []
        assert result["errors"] == int(foreign_path)
        if foreign_path:
            assert store.torrent_items() == []
        else:
            row, = store.torrent_items()
            assert row["qb_hash"] == task["hash"]
            assert row["hash"] == legacy
    finally:
        repository.engine.dispose()
