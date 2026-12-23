"""Exercise the scheduler against real cache keys and isolated qB / subscription adapters."""

import datetime as dt
from types import SimpleNamespace

import pytest
from ab_monitor.downloads.backfill_guard import automatic_backfill, selected_source, unavailable
from ab_monitor.services.episode_batch import select_batch_source, title_forms
from test_download_execution_domain import HASH as TASK_HASH
from test_download_execution_domain import SAVE, SOURCE, Inputs, make
from test_episode_backfill import (
    FakeClock,
    FakeDownloadService,
    FakeRepository,
    FakeRetry,
    ep,
    episode_item,
    item,
    make_runtime,
)
from test_episode_batch_fill import (
    HASH,
    NEST,
    PREFERRED_1080,
    SAVE_PATH,
    FakeService,
    make_filler,
    qb_files,
    series_row,
)


@pytest.mark.parametrize("state", ["error", "missingFiles", "stalledDL", "queuedDL", "metaDL"])
def test_broken_cached_batch_is_not_reused_and_different_source_can_win(state, monkeypatch):
    from ab_monitor.services import episode_batch

    monkeypatch.setattr(episode_batch, "allocate_engine_ids", lambda repo, count: list(range(count)))
    service = FakeService(search_items=[NEST, PREFERRED_1080], files=qb_files())
    service.qb_torrents.append(dict(hash=HASH, state=state, save_path=SAVE_PATH, added_on=1, dlspeed=0))
    filler, _, cache = make_filler(service)
    cache.set("episode_backfill", "batch:40", dict(NEST, save_path=SAVE_PATH))
    cache.set("episode_backfill", "batch-search:40", {"source": NEST})
    assert filler.active_batch(series_row(), 4) is None
    result = filler.try_fill(series_row())
    assert result and result["hash"] == PREFERRED_1080["hash"]
    assert [x["info_hash"] for x in service.submitted] == [PREFERRED_1080["hash"]]
    assert service.qb_torrents[0]["state"] == state


def test_repeated_live_marker_not_a_new_download_and_failure_unlocks_fallback():
    clock = FakeClock()
    scheduler, retry, cards, cache = make_runtime(
        [item(40, "测试番剧", [ep(3, "missing")], save_path=SAVE_PATH)],
        retry=FakeRetry({3: ValueError("找不到可重新添加的种子来源")}),
        clock=clock,
    )
    service = FakeService(search_items=[], files=qb_files())
    service.qb_torrents.append(dict(hash=HASH, state="downloading", save_path=SAVE_PATH))
    scheduler.runtime.download_service = service
    scheduler.runtime.subscription_store = object()
    scheduler.runtime.downloads = SimpleNamespace(qb=service.qb, retry=retry)
    cache.set("episode_backfill", "batch:40", dict(NEST, save_path=SAVE_PATH))
    result = scheduler.run_once()
    assert result["backfilled"] == 0 and result["active"] == 1
    assert not retry.probes and not cards.store
    assert scheduler._attempt_count(40, "3") == 0
    service.qb_torrents[0]["state"] = "error"
    clock.advance(6 * 3600 + 1)
    assert scheduler.run_once()["notices"] == 1
    assert not service.submitted and not retry.submitted
    assert next(iter(cards.store.values()))["status"] == "waiting_input"


def test_skipped_files_decimal_special_and_priority():
    files = [*qb_files(), {"index": 20, "name": "Show - 01.5.mkv"}, {"index": 21, "name": "SP01.mkv"}]
    files[2]["priority"] = 0
    service = FakeService(search_items=[], files=files)
    service.qb_torrents.append(dict(hash=HASH, state="downloading", save_path=SAVE_PATH))
    filler, _, cache = make_filler(service)
    cache.set("episode_backfill", "batch:40", dict(NEST, skipped_episodes=[1]))
    for n in (1, 1.5, 3):
        assert filler.active_batch(series_row(), n) is None
    assert filler.active_batch(series_row(), 4)
    assert filler._skip_downloaded_files(dict(skip_numbers=[1.5]), HASH) == []
    assert filler._skip_downloaded_files(dict(skip_numbers=[1]), HASH) == [1]
    assert service.priorities == [(HASH, 0, 0)]


@pytest.mark.parametrize("start,total", [(3, 12), (1, 0), (1, 9)])
def test_reject_partial_unverified_and_conflicting_batches(start, total):
    assert not select_batch_source(
        [dict(NEST, name="星空漫游 1080p", episode_start=start, episode_end=12)],
        missing=[4, 8, 12],
        expected_count=total,
        season=1,
        forms=title_forms("星空漫游", "", 1, ""),
    )


def test_rotates_groups_instead_of_retrying_same_prefix():
    scheduler, _, _, _ = make_runtime([item(7, "星空漫游", [ep(3, "missing")])])
    service = FakeDownloadService(
        groups=[dict(id=i, rss_url=str(i), name=str(i)) for i in range(1, 13)],
        feeds={11: [episode_item("星空漫游 03 1080p", 3, "b")]},
        current_group_id=1,
    )
    scheduler.runtime.download_service = service
    args = (dict(bangumi_id=7), ep(3, "missing"))
    assert not scheduler._find_single_group_source(*args)["source"]
    assert scheduler._find_single_group_source(*args)["source"]["group_id"] == 11


def test_network_error_does_not_cache_negative_result():
    scheduler, _, _, _ = make_runtime([])
    service = FakeDownloadService(groups=[dict(id=1, rss_url="1")], feeds={}, current_group_id=1)
    scheduler.runtime.download_service = service

    def failed(*a, **kw):
        raise TimeoutError

    service.rss.feed_items = failed
    args = (dict(bangumi_id=7), ep(2, "missing"))
    assert not scheduler._find_single_group_source(*args)["supported"]
    service.rss.feed_items = lambda *a, **kw: [episode_item("星空漫游 02 1080p", 2, "b")]
    assert scheduler._find_single_group_source(*args)["source"]


def test_snapshot_loss_does_not_complete_waiting_card():
    scheduler, _, cards, _ = make_runtime(
        [item(7, "test", [ep(1, "missing")])], retry=FakeRetry({1: ValueError("找不到可重新添加的种子来源")})
    )
    scheduler.run_once()
    scheduler.runtime.repository = FakeRepository([])
    scheduler.run_once()
    assert next(iter(cards.store.values()))["status"] == "waiting_input"


@pytest.mark.parametrize("state", ["error", "missingFiles", "pausedDL", "downloading"])
def test_download_execution_respects_automatic_scope(state):
    inputs = Inputs(
        {"torrents": [dict(hash=TASK_HASH, state=state, save_path=SAVE, content_path=SAVE + "/Show.mkv", size=100)]}
    )
    owner = make(inputs)
    with automatic_backfill():
        if state in ("error", "missingFiles"):
            with pytest.raises(ValueError, match="保留"):
                owner.prepare_existing_qb_retry(TASK_HASH, SAVE, before_remove=lambda: pytest.fail())
        else:
            assert owner.prepare_existing_qb_retry(TASK_HASH, SAVE, before_remove=lambda: pytest.fail())["reused"]
    assert not {"resume", "force_start", "delete", "reannounce"}.intersection(r[0] for r in inputs.trace)


def test_replacement_is_bound_to_the_group_source_selected():
    rows = [dict(SOURCE, episode=4, name="Show 04", hash=k * 40) for k in ("a", "b")]
    owner = make(Inputs({"sources": rows}))
    args = ({"id": 7}, {"id": 2, "rss_url": "https://mikanani.me/rss"}, [4], [])
    with selected_source("b" * 40):
        assert owner.replacement_sources(*args)[0][4]["hash"] == "b" * 40
    assert owner.replacement_sources(*args)[0][4]["hash"] == "a" * 40


def test_queue_age_and_grace_boundary():
    now = 10**6
    assert not unavailable(dict(state="queuedDL", added_on=now - 3600), now)
    assert not unavailable(dict(state="queuedDL", added_on=1, progress=0.4), now)
    assert not unavailable(dict(state="stalledDL", added_on=1, last_activity=now - 1), now)
    scheduler, _, _, _ = make_runtime(
        [item(7, "Show", [ep(1, "missing", official_airdate="2026-01-01")])], today_fn=lambda: dt.date(2026, 1, 8)
    )
    assert scheduler.run_once()["backfilled"] == 1


@pytest.mark.parametrize("live, expected", [("queuedDL", 1), ("downloading", 0), ("pausedDL", 0)])
def test_long_queue_needs_live_confirmation(live, expected):
    clock = FakeClock()
    stale = dict(hash=HASH, state="queuedDL", progress=0, added_on=1)
    scheduler, retry, _, _ = make_runtime([item(40, "example", [ep(2, "downloading", qb_tasks=[stale])])], clock=clock)
    service = FakeService(search_items=[])
    service.qb_torrents = [dict(stale, state=live)]
    scheduler.runtime.download_service = service
    scheduler.runtime.downloads = SimpleNamespace(qb=service.qb, retry=retry)
    scheduler.runtime.subscription_store = object()
    assert scheduler.run_once()["backfilled"] == expected


def test_recovery_from_failed_pack_to_other_group_with_real_scheduler():
    clock = FakeClock()
    retry = FakeRetry({n: ValueError("找不到可重新添加的种子来源") for n in (3, 4, 5)})
    scheduler, _, cards, cache = make_runtime(
        [
            item(
                40,
                "星空漫游",
                [ep(n, "missing") for n in (3, 4, 5)],
                save_path=SAVE_PATH,
                bangumi_tv=dict(expected_count=5, aired_count=5),
            )
        ],
        retry=retry,
        clock=clock,
    )
    batch = dict(NEST, name="星空漫游 [01-05Fin] [1080p]", episode_end=5, save_path=SAVE_PATH)
    service = FakeService(search_items=[batch], files=qb_files())
    service.qb_torrents = [dict(hash=HASH, state="error", progress=0.01, save_path=SAVE_PATH)]
    groups = FakeDownloadService(
        groups=[dict(id=1, name="test", rss_url="1")],
        feeds={1: [episode_item("星空漫游 03 [1080p]", 3, "a")]},
        current_group_id=2,
    )
    service.replacement_context = groups.replacement_context
    service.replacement_download_payload = groups.replacement_download_payload
    service.rss.feed_items = lambda url, **kw: groups.feeds[1] if url == "1" else [batch]
    scheduler.runtime.download_service = service
    scheduler.runtime.downloads = SimpleNamespace(qb=service.qb, retry=retry)
    scheduler.runtime.subscription_store = object()
    cache.set("episode_backfill", "batch:40", batch)
    cache.set("episode_backfill", "batch-search:40", dict(source=batch))
    result = scheduler.run_once()
    assert result["backfilled"] == 1 and result["notices"] == 1
    assert len(groups.submitted) == 1 and groups.submitted[0][0]["episode"] == 3
    assert not service.submitted and not service.priorities
    assert all("已自动补全" not in c["message"] for c in cards.store.values())


def test_cancellation_does_not_start_a_different_source():
    scheduler, _, cards, _ = make_runtime(
        [item(4, "test", [ep(2, "missing")])], retry=FakeRetry({2: InterruptedError()})
    )
    with pytest.raises(InterruptedError):
        scheduler.run_once()
    assert not cards.store


def test_full_pack_cannot_bypass_final_episode_grace():
    service = FakeService(search_items=[NEST], files=qb_files())
    filler, _, _ = make_filler(service)
    assert filler.try_fill(dict(series_row(), excluded={"10": "finished_within_7_days"})) is None
    assert not service.submitted and not service.feeds


def test_missing_confirmation_prevents_second_submission_in_same_sweep():
    batch = dict(NEST, name="星空漫游 [01-05Fin] [1080p]", episode_end=5, save_path=SAVE_PATH)
    service = FakeService(search_items=[batch], files=qb_files())
    service.finalize_qb_download = lambda *a, **kw: {"finalize_warning": "not visible"}
    retry = FakeRetry({n: ValueError("找不到可重新添加的种子来源") for n in (3, 4, 5)})
    scheduler, _, cards, _ = make_runtime(
        [
            item(
                40,
                "星空漫游",
                [ep(n, "missing") for n in (3, 4, 5)],
                save_path=SAVE_PATH,
                bangumi_tv=dict(expected_count=5, aired_count=5),
            )
        ],
        retry=retry,
    )
    scheduler.runtime.download_service = service
    scheduler.runtime.downloads = SimpleNamespace(qb=service.qb, retry=retry)
    scheduler.runtime.subscription_store = object()
    result = scheduler.run_once()
    assert result["backfilled"] == 0 and result["errors"] == 1
    assert len(service.submitted) == 1 and not retry.submitted
    assert next(iter(cards.store.values()))["status"] == "waiting_input"
