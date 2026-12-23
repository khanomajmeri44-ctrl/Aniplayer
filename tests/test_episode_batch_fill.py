"""整季包自动补种: 选择规则与提交/跳过优先级回归。"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.services import episode_batch
from ab_monitor.services.episode_batch import (
    WholeSeasonBatchFiller,
    resolution_rank,
    search_url,
    select_batch_source,
    title_forms,
)

HASH = "b744a16734daa97451eef8c6f8272b4e733f62ad"
SAVE_PATH = "/downloads/赛博朋克：边缘行者 2/Season 1"


def batch_item(name: str, start: int | None, end: int | None, *, digest: str = HASH,
               url: str | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "url": url or f"https://mikanani.me/Download/20261023/{digest}.torrent",
        "hash": digest,
        "episode_start": start,
        "episode_end": end,
        "pubdate": "Mon, 23 Oct 2026 00:00:00 +0800",
    }


def cyberpunk_forms():
    return title_forms("赛博朋克：边缘行者 2", "赛博朋克：边缘行者 2", 2, SAVE_PATH)


NEST = batch_item(
    "[NEST] 赛博朋克：边缘行者 第二季 / Cyberpunk: Edgerunners [01-10Fin] "
    "[NF WEB-DL 2160p HEVC DDP5.1][简繁日内封]",
    1,
    10,
)
S1_BATCH = batch_item(
    "[DBD-Raws][赛博朋克：边缘行者/Cyberpunk: Edgerunners][01-10TV全集][1080P][BDRip]"
    "[HEVC-10bit][简繁日双语外挂][FLACx2][MKV]",
    None,
    None,
    digest="a" * 40,
)
S1_SINGLE = batch_item(
    "[猎户不鸽发布组] 赛博朋克：边缘行者 / 边缘跑手 Cyberpunk Edgerunners [02] "
    "[1080p] [简中内嵌＆英日音轨]",
    None,
    None,
    digest="b" * 40,
)
LOW_RES_BATCH = batch_item(
    "[某组] 赛博朋克：边缘行者 第二季 [01-10][720P][MP4]",
    1,
    10,
    digest="c" * 40,
)
SHORT_BATCH = batch_item(
    "[某组] 赛博朋克：边缘行者 第二季 [01-06][1080p][MKV]",
    1,
    6,
    digest="d" * 40,
)
LONG_BATCH = batch_item(
    "[某组] 赛博朋克：边缘行者 第二季 [01-12][1080p][MKV]",
    1,
    12,
    digest="e" * 40,
)
PREFERRED_1080 = batch_item(
    "[某组] 赛博朋克：边缘行者 第二季 [01-10][1080p][MKV]",
    1,
    10,
    digest="f" * 40,
)


def test_resolution_rank_reads_quality_tags() -> None:
    assert resolution_rank("[NEST] 某番 [01-10][2160p]") == 2160
    assert resolution_rank("某番 [01-10][1080P][BDRip]") == 1080
    assert resolution_rank("某番 [01-10][720p]") == 720
    assert resolution_rank("某番 [01-10][WEB-DL]") == 0


def test_search_url_uses_subscription_host() -> None:
    url = search_url("https://mikanani.me/RSS/Bangumi?bangumiId=4120&subgroupid=1231", "赛博朋克 2")
    assert url == "https://mikanani.me/RSS/Search?searchstr=%E8%B5%9B%E5%8D%9A%E6%9C%8B%E5%85%8B+2"
    assert search_url("not a url", "x") is None


def test_title_forms_strip_season_marker() -> None:
    base, full = cyberpunk_forms()
    assert base == {"赛博朋克边缘行者", "赛博朋克边缘行者2"}
    assert full == {"赛博朋克边缘行者2"}


def test_batch_selection_prefers_1080p_covering_all_missing() -> None:
    chosen = select_batch_source(
        [S1_BATCH, S1_SINGLE, LOW_RES_BATCH, SHORT_BATCH, LONG_BATCH, NEST, PREFERRED_1080],
        missing=[2, 3, 4, 5, 6, 7, 8, 9],
        expected_count=10,
        season=2,
        forms=cyberpunk_forms(),
    )
    assert chosen is not None
    assert chosen["hash"] == "f" * 40
    assert chosen["resolution"] == 1080
    assert (chosen["episode_start"], chosen["episode_end"]) == (1, 10)


def test_batch_selection_falls_back_to_2160_and_rejects_first_season_pack() -> None:
    chosen = select_batch_source(
        [S1_BATCH, S1_SINGLE, LOW_RES_BATCH, SHORT_BATCH, LONG_BATCH, NEST],
        missing=[2, 3, 4],
        expected_count=10,
        season=2,
        forms=cyberpunk_forms(),
    )
    assert chosen is not None and chosen["hash"] == HASH
    assert chosen["resolution"] == 2160


def test_batch_selection_requires_three_missing_episodes() -> None:
    assert select_batch_source(
        [NEST], missing=[2, 3], expected_count=10, season=2, forms=cyberpunk_forms()
    ) is None


def test_half_season_pack_is_not_treated_as_whole_season() -> None:
    """01-06 半季包即使覆盖当前缺集, 也不是用户要的整季包。"""
    assert select_batch_source(
        [SHORT_BATCH], missing=[2, 3, 4], expected_count=10, season=2, forms=cyberpunk_forms()
    ) is None


def test_second_season_rejects_unmarked_pack_even_if_title_matches() -> None:
    """第二季的包必须带季号; 否则无法与第一季全集合集区分。"""
    unmarked = batch_item(
        "[某组] 赛博朋克：边缘行者 [01-10][1080p][BDRip]",
        1,
        10,
        digest="1" * 40,
    )
    assert select_batch_source(
        [unmarked], missing=[2, 3, 4], expected_count=10, season=2, forms=cyberpunk_forms()
    ) is None


class FakeCache:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], Any] = {}
        self.stamps: dict[tuple[str, str], float] = {}

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        stamp = self.stamps.get((section, key))
        if stamp is not None and time.time() - stamp > ttl:
            return None
        return self.entries.get((section, key))

    def set(self, section: str, key: str, value: Any) -> None:
        self.entries[(section, key)] = value
        self.stamps[(section, key)] = time.time()


class FakeStore:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def torrent_items(self) -> list[dict[str, Any]]:
        return list(self.rows)

    def upsert_torrent(self, row: dict[str, Any]) -> None:
        self.rows.append(dict(row))


class FakeService:
    def __init__(self, *, search_items: list[dict[str, Any]], singles: list[dict[str, Any]] | None = None,
                 files: list[dict[str, Any]] | None = None) -> None:
        self.search_items = search_items
        self.singles = singles or []
        self.files = files or []
        self.qb_torrents: list[dict[str, Any]] = []
        self.submitted: list[dict[str, Any]] = []
        self.priorities: list[tuple[str, int, int]] = []
        self.feeds: list[tuple[str, bool, str | None]] = []
        self.prepare_result: dict[str, Any] = {"found": False, "reused": False, "removed": False}
        self.add_raises: Exception | None = None
        self.rss = SimpleNamespace(
            feed_items=self._feed_items,
            episode_sources=self._episode_sources,
        )
        self.qb = SimpleNamespace(
            torrents=lambda: list(self.qb_torrents),
            torrent_files=lambda info_hash: [row for row in self.files if row.get("hash", HASH) == info_hash],
            set_file_priority=self._set_priority,
        )

    def _feed_items(self, url: str, *, force_refresh: bool = False, purpose: str | None = None):
        self.feeds.append((url, force_refresh, purpose))
        return list(self.search_items)

    def _episode_sources(self, ab: dict[str, Any], *, force_refresh: bool = False):
        return list(self.singles)

    def ab_bangumi_row(self, bangumi_id: int) -> dict[str, Any]:
        return {"id": bangumi_id, "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=4120&subgroupid=1231",
                "save_path": SAVE_PATH, "filter": "720p,720,480p,480"}

    def retry_or_submit_download(self, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        existing = self.prepare_existing_qb_retry(kwargs["info_hash"], kwargs["save_path"])
        return existing, {} if existing.get("reused") else self.add_download_source_to_qb(**kwargs)

    def prepare_existing_qb_retry(self, info_hash: str, save_path: str) -> dict[str, Any]:
        return dict(self.prepare_result)

    def add_download_source_to_qb(self, **kwargs: Any) -> dict[str, Any]:
        if self.add_raises is not None:
            raise self.add_raises
        self.submitted.append(dict(kwargs))
        self.qb_torrents.append({"hash": kwargs["info_hash"], "save_path": kwargs["save_path"], "state": "downloading"})
        return {"submit_source_type": "torrent"}

    def qb_save_paths_match(self, actual: object, expected: str) -> bool:
        return actual == expected

    def finalize_qb_download(self, info_hash: str, save_path: str, *, force_start: bool = False) -> dict[str, Any]:
        return {}

    def _set_priority(self, info_hash: str, index: int, priority: int) -> None:
        self.priorities.append((info_hash, index, priority))


def make_filler(service: FakeService, *, rows: list[dict[str, Any]] | None = None):
    cache = FakeCache()
    store = FakeStore()
    store.rows = list(rows or [])
    runtime = SimpleNamespace(
        download_service=service,
        subscription_store=store,
        downloads=SimpleNamespace(qb=service.qb),
        cache=cache,
        repository=object(),
    )
    return WholeSeasonBatchFiller(runtime, clock=time.time, wait=lambda _seconds: None), store, cache


def series_row() -> dict[str, Any]:
    return {
        "bangumi_id": 40,
        "title": "赛博朋克：边缘行者 2",
        "raw_title": "赛博朋克：边缘行者 2",
        "season": 2,
        "save_path": SAVE_PATH,
        "expected_count": 10,
        "airing": False,
        "eligible_numbers": [float(number) for number in range(2, 10)],
        "skip_numbers": [1.0],
        "rss": {"id": 39},
    }


def qb_files() -> list[dict[str, Any]]:
    files = [
        {"index": index, "name": f"[NEST] 赛博朋克 [01-10Fin]/Cyberpunk - {index + 1:02d}.mkv", "hash": HASH}
        for index in range(10)
    ]
    files.append({"index": 10, "name": "[NEST] 赛博朋克 [01-10Fin]/fonts.ass", "hash": HASH})
    return files


@pytest.mark.parametrize("save_path", [SAVE_PATH, f"{SAVE_PATH} "])
def test_filler_submits_batch_skips_landed_episode_and_records_rows(monkeypatch, save_path) -> None:
    monkeypatch.setattr(episode_batch, "allocate_engine_ids", lambda repo, count: list(range(9000, 9000 + count)))
    service = FakeService(search_items=[S1_BATCH, S1_SINGLE, NEST], files=qb_files())
    bangumi = {**service.ab_bangumi_row(40), "save_path": save_path}
    monkeypatch.setattr(service, "ab_bangumi_row", lambda _id: bangumi)
    filler, store, cache = make_filler(service)
    result = filler.try_fill(series_row())
    assert result is not None
    assert result["episode_start"] == 1 and result["episode_end"] == 10
    assert result["resolution"] == 2160
    # 只提交一次, 用种子文件而不是磁力(元数据立即可用, 才能按集跳过)。
    assert len(service.submitted) == 1
    submitted = service.submitted[0]
    assert submitted["info_hash"] == HASH
    assert submitted["magnet"] is None
    assert submitted["save_path"] == save_path
    # 已落盘的第 1 集设为不下载; 其余集保持默认优先级。
    assert service.priorities == [(HASH, 0, 0)]
    # 覆盖的 2-9 集都写入 torrent 行, 供目录状态与去重使用。
    assert sorted(int(row["episode"]) for row in store.rows) == list(range(2, 10))
    assert all(row["hash"] == HASH and row["bangumi_id"] == 40 for row in store.rows)
    assert all(row["engine"] is True for row in store.rows)
    marker = cache.get("episode_backfill", "batch:40", 7 * 24 * 3600)
    assert marker["hash"] == HASH and marker["skipped_episodes"] == [1]
    # 搜索走订阅 RSS 的主机与 mikan 代理目的。
    assert service.feeds and service.feeds[0][0].startswith("https://mikanani.me/RSS/Search?")
    assert service.feeds[0][1] is True and service.feeds[0][2] == "mikan"


def test_filler_does_not_batch_when_group_still_has_singles() -> None:
    single = {"name": "[NEST] 赛博朋克：边缘行者 2 - 02 [1080p]", "episode": 2, "episode_kind": "tv"}
    service = FakeService(search_items=[NEST], singles=[single], files=qb_files())
    filler, store, _cache = make_filler(service)
    assert filler.try_fill(series_row()) is None
    assert service.submitted == [] and store.rows == []
    assert service.feeds == []


def test_filler_skips_airing_season_and_small_gaps() -> None:
    service = FakeService(search_items=[NEST], files=qb_files())
    filler, _store, _cache = make_filler(service)
    airing = series_row()
    airing["airing"] = True
    assert filler.try_fill(airing) is None
    small_gap = series_row()
    small_gap["eligible_numbers"] = [8.0, 9.0]
    assert filler.try_fill(small_gap) is None
    assert service.submitted == []


def test_filler_returns_none_when_qb_submit_fails() -> None:
    service = FakeService(search_items=[NEST], files=qb_files())
    service.add_raises = RuntimeError("qB down")
    filler, store, cache = make_filler(service)
    assert filler.try_fill(series_row()) is None
    assert store.rows == []
    assert cache.get("episode_backfill", "batch:40", 7 * 24 * 3600) is None


def test_active_batch_requires_qb_task_and_covers_episode(monkeypatch) -> None:
    monkeypatch.setattr(episode_batch, "allocate_engine_ids", lambda repo, count: list(range(9000, 9000 + count)))
    service = FakeService(search_items=[NEST], files=qb_files())
    filler, _store, _cache = make_filler(service)
    assert filler.active_batch(series_row(), 2.0) is None
    assert filler.try_fill(series_row()) is not None
    filler.reset_sweep()
    assert filler.active_batch(series_row(), 2.0)["hash"] == HASH
    assert filler.active_batch(series_row(), 11.0) is None
    service.qb_torrents[0]["save_path"] = "/downloads/Other"
    filler.reset_sweep()
    assert filler.active_batch(series_row(), 2.0) is None
    # qB 任务被删除后不再认定覆盖, 允许重新提交。
    service.qb_torrents.clear()
    filler.reset_sweep()
    assert filler.active_batch(series_row(), 2.0) is None
    assert filler.try_fill(series_row()) is not None
    assert len(service.submitted) == 2


def test_filler_reuses_existing_batch_without_resubmitting(monkeypatch) -> None:
    monkeypatch.setattr(episode_batch, "allocate_engine_ids", lambda repo, count: list(range(9000, 9000 + count)))
    service = FakeService(search_items=[NEST], files=qb_files())
    service.prepare_result = {"found": True, "reused": True, "removed": False}
    service.qb_torrents.append({"hash": HASH, "save_path": SAVE_PATH, "state": "downloading"})
    filler, _store, _cache = make_filler(service)
    result = filler.try_fill(series_row())
    assert result is not None and result["reused"] is True
    assert service.submitted == []
    # 复用任务时仍要补设优先级并补写缺失的 torrent 行。
    assert service.priorities == [(HASH, 0, 0)]


def test_filler_does_not_write_rows_or_priorities_until_qb_confirms_task(monkeypatch) -> None:
    service = FakeService(search_items=[NEST], files=qb_files())
    monkeypatch.setattr(
        service, "finalize_qb_download", lambda *args, **kwargs: {"finalize_warning": "qB task was not visible"}
    )
    filler, store, cache = make_filler(service)
    assert filler.try_fill(series_row()) is None
    assert service.submitted
    assert service.priorities == []
    assert store.rows == []
    assert cache.get("episode_backfill", "batch:40", 7 * 24 * 3600) is None
