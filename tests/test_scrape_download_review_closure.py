import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.agents.builtin_tools import ListScrapeReviewsTool, ResolveScrapeReviewTool
from ab_monitor.capabilities.external import EXTERNAL_EXECUTION_CHECK
from ab_monitor.rules.download_paths import series_save_directory
from ab_monitor.rules.installments import installment_identity
from ab_monitor.rules.review_titles import scrape_review_display_title
from ab_monitor.services.agent import AgentService
from ab_monitor.services.media_library import MediaLibraryService
from ab_monitor.services.scrape_review_dispatch import ScrapeReviewRun, dispatch_pending
from agent_test_support import AutonomousMonitor, FakeLegacy, ScriptedToolsAI, runtime_with_jobs
from download_execution_parity_scenarios import Inputs
from test_download_execution_domain import make
from test_manual_metadata import _seed_item, _service
from test_scrape_review_dispatch import _ctx, _review_group, _runtime, _unmatched_group


def deletion_of_other_download(first, second, *, episode_kind="tv"):
    first_path = series_save_directory("/downloads", first, season=4)
    second_path = series_save_directory("/downloads", second, season=4)
    foreign_hash = "a" * 40
    inputs = Inputs({"torrents": [{
        "hash": foreign_hash,
        "name": f"{second} - 01 [1080p]",
        "save_path": second_path,
        "content_path": second_path + "/second - 01.mkv",
        "progress": 0.2,
    }]})
    deleted = make(inputs).delete_superseded_episode_tasks(first_path, 1, "b" * 40, episode_kind=episode_kind)
    return first_path, second_path, deleted, inputs.trace


def test_replacement_keeps_other_tv_arc():
    first_path, second_path, deleted, trace = deletion_of_other_download(
        "BLEACH 第四季 丧失篇", "BLEACH 第四季 夺还篇"
    )
    assert first_path != second_path
    assert deleted == [] and all(op[0] != "delete" for op in trace)


def test_replacement_keeps_other_seasons_ova_task():
    first, second = "Show 第一季 OVA", "Show 第二季 OVA"
    assert installment_identity(first)["season"] != installment_identity(second)["season"]
    first_path, second_path, deleted, trace = deletion_of_other_download(first, second, episode_kind="sp")
    assert first_path == "/downloads/Show/OVA"
    assert second_path == "/downloads/Show/OVA Season 2"
    assert deleted == [] and all(op[0] != "delete" for op in trace)
    root = Path("/downloads")
    item = MediaLibraryService._item_folder(root, Path(second_path) / "E01.mkv", "collection")
    assert item == Path(second_path)
    identity = MediaLibraryService._item_identity(root, item)
    assert (identity["title"], identity["season"], identity["installment_kind"]) == ("Show", 2, "ova")
    assert scrape_review_display_title({
        **identity, "folder_name": item.name, "relative_path": str(item.relative_to(root)),
    }) == "Show OVA 第2季"


def _bind(library, item_id, *, seen=False, assigned=None):
    context = _ctx(SimpleNamespace(media_library=library))
    # A lookup by a model-supplied ID is insufficient evidence for binding.
    context.seen["bangumi"].add(777)
    if seen:
        context.seen["bangumi_search"] = {777}
    if assigned is not None:
        context.scrape_review = ScrapeReviewRun(frozenset(assigned), presented=set(assigned))
    return ResolveScrapeReviewTool(lambda value, limit: str(value or "")[:limit]).execute(
        {"action": "accept", "item_id": item_id, "provider": "bangumi", "provider_id": "777"}, context,
    )


def test_provider_binding_requires_evidence_and_assignment(tmp_path):
    provider = SimpleNamespace(subject=lambda subject_id, **kw: {
        "id": subject_id, "name_cn": "天降之物", "name": "Sora no Otoshimono", "platform": "TV",
    })
    library, repository, _ = _service(tmp_path, provider)
    target = _seed_item(repository)
    item_id = target["id"]
    library.sync_review_jobs = lambda: None
    assert _bind(library, item_id, seen=True)["ok"] is False
    assert repository.get_item(item_id)["title"] == target["title"]

    repository.apply_item_metadata(item_id, {}, state="unmatched", confidence=0.0)
    assert _bind(library, item_id)["ok"] is False
    assert _bind(library, item_id, seen=True, assigned={999})["ok"] is False
    assert _bind(library, item_id, seen=True, assigned={item_id})["ok"] is True
    updated = repository.get_item(item_id)
    assert updated["bangumi_subject_id"] == 777 and updated["title"] == "天降之物"
    assert updated["match_confidence"] == 1.0


@pytest.mark.parametrize("change", ["manual_match", "same_state_edit", "new_candidate", "execution_lost"])
def test_agent_binding_checks_pending_snapshot_after_provider_lookup(tmp_path, change):
    def subject(subject_id, **kw):
        if kw.get("force_refresh"):
            if change == "manual_match":
                repository.apply_item_metadata(
                    item_id, {"title": "人工已确认", "bangumi_subject_id": 265},
                    state="matched", confidence=1.0,
                )
            elif change == "same_state_edit":
                repository.update_item_manual(item_id, {}, {"title": "人工已编辑"})
            elif change == "new_candidate":
                repository.replace_candidates(item_id, [{"provider": "bangumi", "provider_id": "265"}])
            else:
                stop.append(True)
        return {"id": subject_id, "name_cn": "天降之物", "name": "Sora no Otoshimono", "platform": "TV"}

    library, repository, _ = _service(tmp_path, SimpleNamespace(subject=subject))
    item_id = _seed_item(repository)["id"]
    repository.apply_item_metadata(item_id, {}, state="unmatched", confidence=0.0)
    library.sync_review_jobs = lambda: None
    stop = []

    def checkpoint():
        if stop:
            raise InterruptedError("执行权已失效")

    token = EXTERNAL_EXECUTION_CHECK.set(checkpoint)
    try:
        if change == "execution_lost":
            with pytest.raises(InterruptedError, match="执行权"):
                _bind(library, item_id, seen=True)
        else:
            assert _bind(library, item_id, seen=True)["ok"] is False
    finally:
        EXTERNAL_EXECUTION_CHECK.reset(token)

    stored = repository.get_item(item_id)
    assert stored["bangumi_subject_id"] == (265 if change == "manual_match" else None)
    if change == "same_state_edit":
        assert stored["title"] == "人工已编辑"
    elif change == "new_candidate":
        reviews = repository.list_reviews()
        assert reviews[0]["candidates"][0]["provider_id"] == "265"


def _visible(runtime, assigned=None):
    context = _ctx(runtime)
    if assigned is not None:
        context.scrape_review = ScrapeReviewRun(frozenset(assigned))
    listed = ListScrapeReviewsTool(lambda value, limit: str(value or "")[:limit]).execute({}, context)
    return {item["item_id"] for item in listed["results"]}


def test_single_fresh_item_remains_visible_after_dispatch():
    prior = [_review_group(index, f"既有待确认 {index}") for index in range(1, 31)]
    runtime = _runtime([*prior, _unmatched_group(31, "新剧场版")])
    for index in range(1, 31):
        runtime.cache.set("scrape_review_agent", f"attempted:{index}", {"at": 1})
    assert 31 in _visible(runtime)
    assert dispatch_pending(runtime, enqueue_agent=lambda *a, **kw: None)["dispatched"] == 1
    assert 31 in _visible(runtime, {31})
    assert runtime.cache.get("scrape_review_agent", "attempted:31", 86400) is None


def test_dispatch_tool_shows_only_assigned_batch():
    runtime = _runtime([_unmatched_group(index, f"待确认 {index}") for index in range(1, 61)])
    enqueued = []
    result = dispatch_pending(runtime, enqueue_agent=lambda *a, **kw: enqueued.append(kw))
    assigned = set(enqueued[0]["job_extra"]["scrape_review"]["item_ids"])
    assert result["dispatched"] == len(assigned)
    assert assigned and _visible(runtime, assigned) == assigned
    assert all(runtime.cache.get("scrape_review_agent", f"attempted:{item_id}", 86400) is None for item_id in assigned)


def test_job_runner_tracks_only_list_rows_delivered_to_model():
    groups = [_unmatched_group(1, "恋爱情结"), *(
        _review_group(index, f"待确认 {index}") for index in range(2, 10)
    )]
    dispatch_runtime = _runtime(groups)
    bound = []

    def bind_provider(item_id, provider, provider_id, *, expected_review_revision):
        bound.append((item_id, provider, provider_id, expected_review_revision))
        return {"item": {"id": item_id, "title": "恋爱情结"}}

    dispatch_runtime.media_library.resolve_provider_id = bind_provider
    final = {"answer": "核对完毕", "items": []}

    class ReviewAI(ScriptedToolsAI):
        def chat_tools(self, messages, tools, *args, **kwargs):
            if not tools:
                return {"role": "assistant", "content": json.dumps(final)}
            names = {entry["function"]["name"] for entry in tools}
            assert "resolve_scrape_review" in names and "quark_netdisk_fetch" not in names
            replies = {row["tool_call_id"]: json.loads(row["content"]) for row in messages if row["role"] == "tool"}
            if not replies:
                requests = [("list-one", "list_scrape_reviews", {"item_id": 1})]
            elif "search" not in replies:
                assert [row["item_id"] for row in replies["list-one"]["results"]] == [1]
                requests = [
                    ("search", "search_bangumi", {"query": "恋爱情结"}),
                    ("no-evidence", "resolve_scrape_review",
                     {"item_id": 1, "action": "accept", "provider": "bangumi", "provider_id": "1"}),
                    ("accept-unseen", "resolve_scrape_review",
                     {"item_id": 2, "action": "accept", "candidate_id": 902}),
                    ("accept-foreign", "resolve_scrape_review",
                     {"item_id": 9, "action": "accept", "candidate_id": 909}),
                ]
            elif "accept-one" not in replies:
                assert replies["search"]["results"][0]["bangumi_subject_id"] == 1
                assert replies["no-evidence"]["ok"] is False
                assert replies["accept-unseen"]["ok"] is False
                assert replies["accept-foreign"]["ok"] is False
                requests = [("accept-one", "resolve_scrape_review",
                             {"item_id": 1, "action": "accept", "provider": "bangumi", "provider_id": "01"})]
            else:
                assert replies["accept-one"]["ok"] is True
                return {"role": "assistant", "content": json.dumps(final)}
            return {
                "role": "assistant", "content": "",
                "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
                    for call_id, name, arguments in requests
                ],
            }

    monitor = AutonomousMonitor(final)
    monitor.model = ReviewAI(final)
    runtime = runtime_with_jobs(
        **vars(dispatch_runtime), monitor=monitor, legacy=FakeLegacy(),
    )
    service = AgentService(runtime)
    queued = []

    def enqueue(*args, **kwargs):
        result = service.enqueue(*args, **kwargs)
        queued.append(result)
        return result

    assert dispatch_pending(runtime, enqueue_agent=enqueue)["dispatched"] == 8
    job_id = queued[0]["job"]["id"]
    service.run_job(job_id)

    assert monitor.jobs[job_id]["status"] == "succeeded", monitor.jobs[job_id]
    assert runtime.media_library.resolved == []
    assert bound == [(1, "bangumi", "01", 1.0)]
    for item_id in range(1, 10):
        assert bool(runtime.cache.get("scrape_review_agent", f"attempted:{item_id}", 86400)) == (item_id == 1)


def test_failed_or_unseen_batch_can_retry_with_fresh_action_key():
    runtime = _runtime([_unmatched_group(1, "待确认剧场版")])
    action_keys = set()

    def enqueue(*args, action_key, **kwargs):
        existing = action_key in action_keys
        action_keys.add(action_key)
        return {"ok": True, "existing": existing}

    assert dispatch_pending(runtime, enqueue_agent=enqueue, clock=lambda: 0)["status"] == "dispatched"
    assert dispatch_pending(runtime, enqueue_agent=enqueue, clock=lambda: 1)["status"] == "already_dispatched"
    assert dispatch_pending(runtime, enqueue_agent=enqueue, clock=lambda: 900)["status"] == "dispatched"
    assert runtime.cache.get("scrape_review_agent", "attempted:1", 86400) is None
