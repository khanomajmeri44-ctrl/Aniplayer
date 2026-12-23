from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.subscriptions import selection
from ab_monitor.subscriptions.selection import FileRssFilterReader, SubscriptionSelectionService
from runtime_test_support import graph_for
from subscription_selection_parity_scenarios import Inputs, observations


def make(inputs):
    def read_settings():
        config = json.loads(inputs.path.read_text(encoding="utf-8"))
        return {"services": {"rss_filter": (config.get("rss_parser") or {}).get("filter") or []}}
    return SubscriptionSelectionService(
        requirements=lambda: inputs.private().get("follow", {}),
        prompt=lambda: (inputs.private().get("ai") or {}).get("follow_group_prompt"),
        filters=FileRssFilterReader(read_settings).read,
        rss_rows=inputs.rss,
        bangumi_rows=inputs.bangumi,
        feed=inputs.feed,
        model=lambda: inputs,
        clock=inputs.epoch,
    ), selection


def test_selection_matches_real_original_observations():
    fixture = json.loads((Path(__file__).parent / "fixtures/subscription_selection_parity_transcript.json").read_text())
    # Keep the captured old baseline intact and declare only the intended fixes.
    expected = copy.deepcopy(fixture)
    debug = expected[28]["outcome"]["value"][1]
    assert expected[28]["name"] == "initial-28"
    debug.update(available_episodes=[1.5], start_episode=1.5, selected_episodes=[1.5])
    assert expected[44]["name"] == "score-44"
    expected[44]["outcome"] = {
        "value": {
            "group_id": 1,
            "group_name": "ANI",
            "score": 67,
            "reasons": [
                "1080p+ sample",
                "Simplified Chinese marker",
                "has acceptable latest resource",
                "no acceptable from-head single-episode source",
                "recent RSS update",
            ],
            "sample_titles": ["[Test][Show][bad][1080p][CHS]"],
            "latest_episode": None,
            "special_episode_count": 0,
            "first_episode": None,
            "target_episode": None,
            "initial_start_episode": None,
            "initial_episode_count": 0,
            "initial_episodes": [],
            "initial_missing_after_start": None,
            "acceptable": False,
            "acceptable_count": 0,
            "acceptable_titles": [],
            "acceptable_items": [],
            "rejected_examples": [],
            "ignored_examples": [
                {
                    "name": "[Test][Show][bad][1080p][CHS]",
                    "episode": "bad",
                    "episode_label": None,
                    "reason": "no single episode number",
                }
            ],
            "error": None,
        }
    }
    assert json.loads(json.dumps(observations(make), ensure_ascii=False)) == expected


@pytest.mark.parametrize(
    "port", ["filters", "requirements", "rss_rows", "bangumi_rows", "feed", "model", "available", "chat"]
)
@pytest.mark.parametrize("fails", [False, True])
def test_external_result_and_failure_recheck_authority(tmp_path, port, fails):
    inputs = Inputs({}, tmp_path)
    owner, _ = make(inputs)
    active = [True]

    def callback(*args, **kwargs):
        active[0] = False
        if fails:
            raise OSError("late failure")
        return {"best_group_id": 1} if port == "chat" else []

    def check():
        if not active[0]:
            raise InterruptedError("revoked selection")

    calls = {
        "filters": owner.default_rss_filters,
        "requirements": owner.follow_requirements_default,
        "rss_rows": owner.existing_rss_by_url,
        "bangumi_rows": lambda: owner.existing_mikan_subscriptions(1),
        "feed": lambda: owner.group_quality_candidates({}, [{"id": 1, "rss_url": "url"}], "", []),
        "model": lambda: owner.ai_choose_follow_group({}, [{"group_id": 1}], ""),
        "available": lambda: owner.ai_choose_follow_group({}, [{"group_id": 1}], ""),
        "chat": lambda: owner.ai_choose_follow_group({}, [{"group_id": 1}], ""),
    }
    if port in {"available", "chat"}:
        setattr(inputs, "available" if port == "available" else "chat_json", callback)
    else:
        setattr(owner, port, callback)
    with pytest.raises(InterruptedError, match="revoked selection"), external_execution(check):  # noqa: SIM117 - check both callback and scope exit
        with pytest.raises(InterruptedError, match="revoked selection"):
            calls[port]()


def test_rss_interrupt_is_not_degraded_into_candidate_error(tmp_path):
    owner, _ = make(Inputs({}, tmp_path))

    def stop(*a, **k):
        raise InterruptedError("cancelled feed")

    owner.feed = stop
    with pytest.raises(InterruptedError, match="cancelled feed"):
        owner.group_quality_candidates({}, [{"id": 1, "rss_url": "url"}], "", [])
    owner.filters = stop
    with pytest.raises(InterruptedError, match="cancelled feed"):
        owner.default_rss_filters()


def test_runtime_uses_direct_selection_owner_across_rebuild(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.subscription_selection
        monitor = graph_for(runtime)
        assert isinstance(service, SubscriptionSelectionService) and service is monitor.subscription_selection
        runtime.refresh_clients()
        assert runtime.subscription_selection is service
        assert not hasattr(runtime, "_monitor")
        assert runtime.subscriptions.requirements.__self__ is service
        assert runtime.subscriptions.filters.__self__ is service
        assert runtime.follow_queue.requirements.__self__ is service
        assert runtime.follow_queue.filters.__self__ is service
        assert runtime.subscriptions.requirements() == service.follow_requirements_default()
        assert runtime.subscriptions.filters() == service.default_rss_filters()
        assert runtime.follow_queue.requirements() == service.follow_requirements_default()
        assert runtime.follow_queue.filters() == service.default_rss_filters()
    finally:
        runtime.close()


def test_selection_import_and_actual_readonly_sqlite_never_load_old_core(tmp_path):
    root = Path(__file__).resolve().parents[1]
    program = """
import sys
from pathlib import Path
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions.selection import SubscriptionSelectionService,FileRssFilterReader
from ab_monitor.subscriptions.store import SqliteSubscriptionStore
root=Path(sys.argv[1]);repo=StateRepository(root/'state.db');repo.initialize();store=SqliteSubscriptionStore(repo)
url='https://mikanani.me/RSS/Bangumi?bangumiId=7&subgroupid=2'
store.upsert_rss({'id':1,'url':url});store.upsert_bangumi({'id':9,'rss_link':url,'deleted':0,'official_title':'Show'})
class NoModel:
 def available(self):return False
 def chat_json(self,*a,**k):raise AssertionError('no model')
service=SubscriptionSelectionService(requirements=lambda:{},prompt=lambda:None,filters=FileRssFilterReader(lambda:{'services':{'rss_filter':['RAW']}}).read,rss_rows=store.rss_items,bangumi_rows=store.bangumi_items,feed=lambda *a,**k:[],model=NoModel)
for _ in range(100):
 assert service.existing_mikan_subscriptions(7)[0]['bangumi_id']==9
 assert len(service.existing_rss_by_url())==1
 assert service.default_rss_filters()==['RAW']
 assert service.ai_choose_follow_group({},[],'') is None
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert 'ab_monitor.integrations.autobangumi' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
        check=True,
    )


def test_archive_contains_actual_capture_tool(tmp_path):
    import runpy
    import tarfile

    root = Path(__file__).resolve().parents[1]
    runner = runpy.run_path(str(root / "tools/run_remote_backend_tests.py"))
    target = tmp_path / "source.tar.gz"
    runner["build_archive"](target)
    with tarfile.open(target) as archive:
        source = archive.extractfile("tools/subscription_selection_parity_capture.py")
        assert source and source.read() == (root / "tools/subscription_selection_parity_capture.py").read_bytes()


def test_shared_selection_service_keeps_two_thread_model_prompt_and_clock_contexts(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import ContextVar

    actor = ContextVar("selection_actor", default="none")
    barrier = threading.Barrier(2)
    seen = []
    inputs = Inputs({}, tmp_path)
    owner, _ = make(inputs)

    class Model:
        def available(self):
            return True

        def chat_json(self, messages, *, max_tokens):
            who = actor.get()
            barrier.wait(timeout=5)
            assert messages[0]["content"] == who
            seen.append(who)
            return {"best_group_id": int(who), "reason": who}

    owner.model = Model
    owner.prompt = actor.get

    def choose(who):
        token = actor.set(who)
        try:

            def check():
                assert actor.get() == who

            with external_execution(check):
                result = owner.ai_choose_follow_group({}, [{"group_id": 1}, {"group_id": 2}], "")
                assert result["group_id"] == int(who)
        finally:
            actor.reset(token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(choose, who) for who in ["1", "2"]]
        for future in futures:
            future.result(timeout=6)
    assert sorted(seen) == ["1", "2"]


def test_runtime_defaults_read_owned_settings_and_store_rows(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        store = runtime.subscription_store
        url = "https://mikanani.me/RSS/Bangumi?bangumiId=7"
        store.upsert_rss({"id": 1, "url": url})
        store.upsert_bangumi({"id": 9, "rss_link": url, "deleted": 0})
        monitor = graph_for(runtime)
        monitor.app_settings.patch_services({"rss_filter": ["owned"]})
        for _ in range(100):
            assert runtime.subscriptions.filters() == ["owned"]
            assert runtime.subscriptions.requirements()
            assert len(runtime.subscription_selection.existing_mikan_subscriptions(7)) == 1
    finally:
        runtime.close()


def test_capture_refuses_current_facade(tmp_path):
    root = Path(__file__).resolve().parents[1]
    child = subprocess.run(
        [
            sys.executable,
            str(root / "tools/subscription_selection_parity_capture.py"),
            "--source-root",
            str(root),
            "--output",
            str(tmp_path / "false.json"),
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode != 0 and "Refuse migrated facade" in child.stderr and not (tmp_path / "false.json").exists()
