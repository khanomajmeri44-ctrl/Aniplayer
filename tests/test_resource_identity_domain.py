from __future__ import annotations

import copy
from pathlib import Path

import pytest
from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
from ab_monitor.subscriptions.selection import (
    SubscriptionSelectionService,
    auto_variant_filters_for_selected_sources,
    initial_episode_sources,
)
from replacement_history_parity_scenarios import HistoryCache
from subscription_selection_parity_scenarios import resource


def selection_owner(feeds=None):
    return SubscriptionSelectionService(
        requirements=lambda: {},
        prompt=lambda: None,
        filters=lambda: [],
        rss_rows=lambda: [],
        bangumi_rows=lambda: [],
        feed=lambda url, **kw: copy.deepcopy((feeds or {}).get(url, [])),
        model=lambda: None,
    )


def test_single_group_resource_queue_preserves_decimal_between_normal_episodes():
    rows = [resource(1), resource(1.5), resource(2), resource(3)]
    selected, debug = initial_episode_sources(rows, "1080p 中文", [], 4)
    assert [row["episode"] for row in selected] == [1, 1.5, 2, 3]
    assert debug["selected_episodes"] == [1, 1.5, 2, 3]
    assert debug["start_episode"] == 1 and debug["missing_after_start"] is None


def test_only_decimal_resource_is_never_reported_as_integer_episode():
    selected, debug = initial_episode_sources([resource("1.5")], "", [], 3)
    assert len(selected) == 1 and selected[0]["episode"] == "1.5"
    assert debug["start_episode"] == 1.5 and debug["selected_episodes"] == [1.5]
    assert debug["missing_after_start"] == 2


def test_decimal_resource_does_not_fill_missing_integer_or_skip_gap():
    selected, debug = initial_episode_sources([resource(1), resource(1.5), resource(3)], "", [], 10)
    assert [row["episode"] for row in selected] == [1, 1.5]
    assert debug["available_episodes"] == [1, 1.5, 3] and debug["missing_after_start"] == 2


def test_fractional_resources_count_toward_download_limit():
    selected, debug = initial_episode_sources([resource(1), resource(1.1), resource(1.5), resource(2)], "", [], 2)
    assert [row["episode"] for row in selected] == [1, 1.1]
    assert debug["missing_after_start"] is None


def test_variant_rules_cannot_confuse_different_decimal_identity():
    rows = [resource(1, "CHS"), resource(1.5, "CHT")]
    assert auto_variant_filters_for_selected_sources(rows, rows) == []


def test_global_variant_filter_must_not_reject_selected_fractional_fallback():
    normal = resource(1, "CHS")
    decimal = resource(1.5, "CHT")
    assert auto_variant_filters_for_selected_sources([normal, resource(1, "CHT"), decimal], [normal, decimal]) == []


def test_cross_group_selection_and_debug_preserve_fractional_primary_and_fallback():
    primary = {
        "group_id": 1,
        "group": {"id": 1, "rss_url": "https://example.test/primary"},
        "items": [resource(1), resource(1.5), resource(3)],
    }
    fallback = {
        "group_id": 2,
        "group": {"id": 2, "rss_url": "https://example.test/fallback"},
        "items": [resource(2), resource(1.5, "CHT")],
    }
    selected, debug = selection_owner().initial_sources_across_candidates(
        [primary, fallback], "1080p 中文", [], preferred_group_id=1, limit=4
    )
    assert [(row["episode"], row["group_id"]) for row in selected] == [(1, 1), (1.5, 1), (2, 2), (3, 1)]
    assert debug["selected_episodes"] == [1, 1.5, 2, 3]
    assert debug["selected_groups"] == [
        {"group_id": 1, "group_name": None, "episodes": [1, 1.5, 3]},
        {"group_id": 2, "group_name": None, "episodes": [2]},
    ]


def test_scoring_preserves_decimal_latest_and_string_parser_numbers():
    result = selection_owner().score_group_items({"id": 1}, [resource("1.5")], "1080p 中文", [])
    assert result["latest_episode"] == 1.5 and result["first_episode"] == 1.5
    assert result["initial_episodes"] == [1.5] and result["acceptable"] is True


def test_group_sources_keep_normal_decimal_and_special_queues_distinct():
    group = {"id": 1, "rss_url": "https://example.test/feed"}
    owner = selection_owner(
        {
            group["rss_url"]: [
                resource(1),
                resource(1.5),
                resource(2),
                resource(1, name="Show SP01 1080p CHS", episode_kind="sp"),
            ]
        }
    )
    selected, debug = owner.initial_sources_for_group(group, "1080p 中文", [])
    assert [(row["episode"], row.get("episode_kind", "tv")) for row in selected] == [
        (1, "tv"),
        (1.5, "tv"),
        (2, "tv"),
        (1, "sp"),
    ]
    assert debug["selected_episodes"] == [1, 1.5, 2] and debug["selected_special_episodes"] == [1]


def test_decimal_history_write_never_overwrites_existing_normal_record():
    sentinel = {
        "episodes": {"2": {"episode": 2, "hash": "a" * 40, "extension": {"keep": True}}},
        "extension": {"keep": True},
    }
    cache = HistoryCache(sentinel, [])
    owner = ReplacementHistoryService(CacheReplacementHistoryStore(cache), timestamp=lambda: "now")
    owner.record_replacement_history({"id": 7}, {"id": 3}, [{"episode": 2.5, "hash": "b" * 40, "title": "decimal"}])
    stored = cache.rows[("replacement_history", "7")]
    assert stored["episodes"]["2"] == sentinel["episodes"]["2"]
    assert stored["episodes"]["2.5"]["episode"] == 2.5 and stored["episodes"]["2.5"]["hash"] == "b" * 40
    assert stored["extension"] == {"keep": True}
    assert [row["episode"] for row in owner.replacement_history_sources({"id": 7})] == [2, 2.5]


def test_decimal_history_read_and_subtitle_projection_keep_numeric_sort_order():
    history = {
        "episodes": {
            "3": {"episode": 3, "hash": "c" * 40},
            "2.5": {"episode": "2.5", "hash": "b" * 40},
            "2": {"episode": 2, "hash": "a" * 40},
        }
    }
    cache = HistoryCache(history, [])
    owner = ReplacementHistoryService(CacheReplacementHistoryStore(cache))
    projected = owner.subtitle_info_for({"id": 7})
    assert [row["episode"] for row in projected["replacements"]] == [2, 2.5, 3]
    assert owner.replacement_history_sources({"id": 7})[1]["episode"] == 2.5
    assert cache.rows[("replacement_history", "7")] == history


def test_sp_history_does_not_overwrite_normal_with_same_numeric_episode():
    cache = HistoryCache({"episodes": {"1": {"episode": 1, "hash": "a" * 40}}}, [])
    owner = ReplacementHistoryService(CacheReplacementHistoryStore(cache), timestamp=lambda: "now")
    owner.record_replacement_history(
        {"id": 7}, {"id": 3}, [{"episode": 1, "episode_kind": "sp", "hash": "b" * 40, "title": "Show SP01"}]
    )
    saved = cache.rows[("replacement_history", "7")]["episodes"]
    assert saved["1"]["hash"] == "a" * 40
    assert saved["sp:1"]["hash"] == "b" * 40
    sources = owner.replacement_history_sources({"id": 7})
    assert [(row["episode"], row.get("episode_kind", "tv")) for row in sources] == [(1, "tv"), (1, "sp")]


def test_public_plan_preserves_decimal_identity_and_orders_numeric_values():
    from ab_monitor.subscriptions.service import SubscriptionService

    owner = SubscriptionService.__new__(SubscriptionService)
    result = owner.public_download_plan([resource(2), resource(1.5), resource(1), resource(1, episode_kind="sp")])
    assert [(row["episode"], row["episode_kind"]) for row in result] == [(1, "tv"), (1.5, "tv"), (2, "tv"), (1, "sp")]


def test_resource_proposal_result_keeps_optional_decimal_resource_episode(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.services.agent import AgentService
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        result = {"resources": [{"url": "https://example.test/x.torrent", "title": "Show", "episode": 1.5}]}
        assert (
            AgentService(runtime)._prepare_resource_proposals(
                result, run_id="run", owner_id="owner", allowed_urls={"https://example.test/x.torrent"}
            )
            == 1
        )
        assert result["resources"][0]["episode"] == 1.5
    finally:
        runtime.close()


def test_replacement_submission_preserves_sp_kind_for_history():
    from download_execution_parity_scenarios import SAVE, SOURCE, Inputs
    from test_download_execution_domain import make

    result = make(Inputs()).submit_replacement_source({**SOURCE, "episode_kind": "sp"}, SAVE, True)
    assert result["episode"] == 1 and result["episode_kind"] == "sp"


@pytest.mark.parametrize(
    "relative",
    ["subscriptions/selection.py", "subscriptions/service.py", "downloads/history.py", "downloads/execution.py"],
)
@pytest.mark.parametrize(
    "source",
    [
        "from ab_monitor.rules.episodes import safe_episode_int as resource_number",
        "from ..rules.episodes import safe_episode_int as resource_number",
        "import ab_monitor.catalog.projection as display\nx = display.safe_episode_int(value)",
        'from ab_monitor.rules import episodes as display\nx = getattr(display, "safe_episode_int")(value)',
    ],
)
def test_resource_domains_cannot_reintroduce_display_integer_conversion(tmp_path, relative, source):
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor" / relative
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_actual_runtime_selection_download_history_and_retry_keep_resource_identity(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from download_execution_parity_scenarios import SAVE, SOURCE, Inputs
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    sources = [
        {**resource(1), "hash": "a" * 40, "magnet": "magnet:?xt=urn:btih:" + "a" * 40},
        {**resource(1.5), "hash": "b" * 40, "magnet": "magnet:?xt=urn:btih:" + "b" * 40},
        {**resource(2), "hash": "c" * 40, "magnet": "magnet:?xt=urn:btih:" + "c" * 40},
    ]
    inputs = Inputs({"sources": sources})
    rows_by_hash = {row["hash"]: row for row in sources}

    def add(magnet, save_path):
        info_hash = magnet.rsplit(":", 1)[1]
        row = rows_by_hash[info_hash]
        inputs.state.append(
            {
                "hash": info_hash,
                "name": row["name"],
                "save_path": save_path,
                "content_path": save_path + "/Show.mkv",
                "state": "downloading",
                "size": 100,
            }
        )
        inputs.trace.append(["added", info_hash])

    inputs.qb.add_url = add
    runtime.repository.set_cache("unrelated", "sentinel", {"keep": True})
    original = {"episodes": {"9": {"episode": 9, "hash": "d" * 40}}, "extension": {"keep": True}}
    runtime.repository.set_cache("replacement_history", "7", original)
    owner = runtime.download_service
    owner._qb, owner._rss, owner.read_model = lambda: inputs.qb, lambda: inputs.rss, inputs.ab
    owner.clock, owner.execution, owner._phase = inputs.clock, inputs, inputs.begin
    owner.downloader_path, owner.refresh = inputs.path, inputs.refresh
    try:
        selected, debug = runtime.subscription_selection.initial_sources_across_candidates(
            [{"group_id": 2, "group": {"id": 2, "rss_url": "https://example.test/feed"}, "items": sources}],
            "1080p 中文",
            [],
            preferred_group_id=2,
            limit=3,
        )
        assert debug["selected_episodes"] == [1, 1.5, 2]
        assert [row["episode"] for row in runtime.subscription_service.public_download_plan(selected)] == [1, 1.5, 2]
        submitted = owner.ensure_initial_downloads(selected, SAVE)["submitted"]
        assert [row["episode"] for row in submitted] == [1, 1.5, 2]
        assert [row[1] for row in inputs.trace if row[0] == "added"] == ["a" * 40, "b" * 40, "c" * 40]
        owner.record_replacement_history({"id": 7}, {"id": 2}, submitted)
        special = owner.submit_replacement_source({**SOURCE, "episode_kind": "sp"}, SAVE, False)
        owner.record_replacement_history({"id": 7}, {"id": 2}, [special])
        stored = runtime.repository.get_cache_entry("replacement_history", "7")["value"]
        assert set(stored["episodes"]) == {"9", "1", "1.5", "2", "sp:1"}
        assert stored["episodes"]["1.5"]["hash"] == "b" * 40
        assert stored["episodes"]["9"] == original["episodes"]["9"] and stored["extension"] == {"keep": True}
        sources_from_history = runtime.replacement_records.replacement_history_sources({"id": 7})
        assert next(row for row in sources_from_history if row["episode"] == 1.5)["hash"] == "b" * 40
        before = len([row for row in inputs.trace if row[0] == "added"])
        retried = owner.retry_download_payload({"bangumi_id": 7, "episode": 1.5, "source_hash": "b" * 40})
        assert retried["episode"] == 1.5 and retried["hash"] == "b" * 40
        assert len([row for row in inputs.trace if row[0] == "added"]) == before
        assert runtime.repository.get_cache_entry("unrelated", "sentinel")["value"] == {"keep": True}
    finally:
        runtime.close()


def test_independent_processes_merge_decimal_and_special_history_without_lost_records(tmp_path):
    import json
    import os
    import subprocess
    import sys

    from ab_monitor.repositories.state import StateRepository

    root = Path(__file__).resolve().parents[1]
    db = tmp_path / "state.db"
    repository = StateRepository(db)
    repository.initialize()
    original = {"episodes": {"2": {"episode": 2, "hash": "a" * 40}}, "extension": {"keep": True}}
    repository.set_cache("replacement_history", "7", original)
    repository.set_cache("unrelated", "sentinel", {"keep": True})
    script = r"""
import json,sys
from pathlib import Path
from ab_monitor.rules.resources import require_resource_episode
from ab_monitor.repositories.state import StateRepository
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
assert require_resource_episode('2.5')==2.5
assert Path(sys.modules['ab_monitor.rules.resources'].__file__).resolve()==Path(sys.argv[2])/'backend/ab_monitor/rules/resources.py'
repository=StateRepository(Path(sys.argv[1]))
owner=ReplacementHistoryService(CacheReplacementHistoryStore(SqliteCacheAdapter(repository)))
owner.record_replacement_history({'id':7},{'id':3},[json.loads(sys.argv[3])])
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
repository.engine.dispose()
"""
    env = {**os.environ, "PYTHONPATH": str(root / "backend")}
    children = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(db), str(root), json.dumps(row)],
            cwd=tmp_path,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for row in [{"episode": 2.5, "hash": "b" * 40}, {"episode": 2, "episode_kind": "sp", "hash": "c" * 40}]
    ]
    try:
        for child in children:
            output, error = child.communicate(timeout=30)
            assert child.returncode == 0, output + error
        stored = repository.get_cache_entry("replacement_history", "7")["value"]
        assert set(stored["episodes"]) == {"2", "2.5", "sp:2"}
        assert stored["episodes"]["2"] == original["episodes"]["2"]
        assert stored["episodes"]["2.5"]["hash"] == "b" * 40
        assert stored["episodes"]["sp:2"]["hash"] == "c" * 40
        assert stored["extension"] == {"keep": True}
        assert repository.get_cache_entry("unrelated", "sentinel")["value"] == {"keep": True}
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate()
        repository.engine.dispose()


def test_pre_fix_capture_is_genuine_and_remote_archive_contains_current_source(tmp_path):
    import hashlib
    import json
    import runpy
    import tarfile

    root = Path(__file__).resolve().parents[1]
    baseline_path = root / "tests/fixtures/resource_identity_original.json"
    assert (
        hashlib.sha256(baseline_path.read_bytes()).hexdigest()
        == "68ad8d8a3fad38b6f668a92b9ae2ea2eb14fa8eddc4572ef0ee5e5d0076ff597"
    )
    baseline = json.loads(baseline_path.read_text())
    assert len(baseline["selection"]) == 73 and len(baseline["history"]) == 40
    for group, fixture in [
        ("selection", "subscription_selection_parity_transcript.json"),
        ("history", "replacement_history_parity_transcript.json"),
    ]:
        assert baseline[group] == json.loads((root / "tests/fixtures" / fixture).read_text())
    runner = runpy.run_path(str(root / "tools/run_remote_backend_tests.py"))
    archive_path = tmp_path / "source.tar.gz"
    runner["build_archive"](archive_path)
    try:
        with tarfile.open(archive_path) as archive:
            for relative in [
                "backend/ab_monitor/rules/resources.py",
                "tests/test_resource_identity_domain.py",
                "tests/fixtures/resource_identity_original.json",
            ]:
                member = archive.extractfile(relative)
                assert member is not None and member.read() == (root / relative).read_bytes()
    finally:
        archive_path.unlink()
