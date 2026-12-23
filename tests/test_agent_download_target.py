"""Run the actual recommendation / tool loop against isolated model, site and qB ports."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.agents import builtin_tools
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.download_target import DownloadTarget, merge_sites
from ab_monitor.agents.release_selection import classify_release
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import ModelMonitor, runtime_with_jobs

import ab_bangumi_monitor as legacy_core

OWNER = {"id": "u", "username": "test"}


def release(title, digit):
    return {"label": title + " [1080p][简体中文][CHS]", "kind": "magnet", "url": "magnet:?xt=urn:btih:" + digit * 40}


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch):
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = ModelMonitor()
    rows, calls, sources = [], [], []
    dead = set()

    def add(url, path, *, tag):
        key = url.split("btih:")[1]
        calls.append((key[0], path))
        rows.append(
            {
                "name": "trial",
                "hash": key,
                "tags": tag,
                "save_path": path,
                "state": "stalledDL" if key[0] in dead else "downloading",
                "dlspeed": 0 if key[0] in dead else 1000,
                "downloaded": 0,
                "progress": 0,
                "added_on": 1,
                "content_path": "",
                "num_complete": 0,
            }
        )

    def delete(key, files):
        assert not files and key[0] in dead
        rows[:] = [row for row in rows if row.get("hash") != key]

    monitor.qb = SimpleNamespace(torrents=lambda: rows, add_url=add, delete=delete)
    monitor.bgm.search_subject = lambda q: {"data": [{"id": 123, "name_cn": "星河旅行 第二季"}]}
    monitor.bgm.subject = lambda *a, **kw: {"id": 123, "name_cn": "星河旅行 第二季", "eps": 12}
    monitor.model.parse_json_content = json.loads
    monitor.model.chat_json = lambda *a, **kw: {
        "claims_action": False,
        "promises_future_action": False,
        "verdict": "allow",
    }
    service = AgentService(runtime_with_jobs(repository=repo, monitor=monitor, legacy=legacy_core))
    monkeypatch.setattr(builtin_tools, "_DL_TEST_WINDOW_SECONDS", 0)
    monkeypatch.setattr(service, "_resource_sites", lambda: ["https://example.invalid"])
    monkeypatch.setattr(service, "_search_resource_site", lambda *a, **kw: sources)
    monkeypatch.setattr(service, "_generic_source_search", lambda *a, **kw: [])

    def run(query, steps, items=()):
        def respond(messages, tools, *args, **kw):
            if tools and steps:
                name, arguments = steps.pop(0)
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "type": "function",
                            "id": str(len(steps)),
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                }
            return {"role": "assistant", "content": json.dumps({"answer": "请查看结果。", "items": items})}

        monitor.model.chat_tools = respond
        queued = service.enqueue(OWNER, query)
        service.run_job(queued["job"]["id"])
        result = service.get_run(queued["run"]["id"], OWNER["id"])
        assert result["status"] == "completed" and not steps
        return result

    def download(request, **args):
        ctx = AgentToolContext(runtime=service.runtime, service=service, seen={"bangumi": {123}}, query=request)
        return service.tool_registry.execute("download_best_release", args, ctx)

    return SimpleNamespace(**locals())


def test_card_inherits_verified_season_and_submits_only_one_winner(rig):
    rig.sources.extend(
        [
            release("星河旅行 第一季 - 12", "a"),
            release("星河旅行 第二季 [01-12 合集]", "b"),
            release("星河旅行 第二季 [01-12 全集]", "c"),
        ]
    )
    rig.rows.append({"name": "星河旅行 第一季 全集", "state": "uploading", "progress": 1})
    run = rig.run("找星河旅行第二季", [("search_bangumi", {"query": "星河旅行"})], [{"bangumi_subject_id": 123}])
    proposal = run["result"]["items"][0]["action"]["id"]
    queued = rig.service.confirm_action(OWNER, run["id"], proposal)
    job_id = queued["job"]["id"]
    rig.service.run_action_job(job_id)
    assert rig.monitor.jobs[job_id]["status"] == "succeeded"
    assert len(rig.calls) == 1 and rig.calls[0][0] in {"b", "c"} and rig.calls[0][1].endswith("/Season 2")
    assert rig.rows[0]["state"] == "uploading"


def test_exhausted_distinct_trials_are_progress(rig):
    rig.dead.update("abc")
    rig.sources.extend(release(f"[{d}] 星河旅行 [01-12 合集]", d) for d in "abcd")
    steps = [("load_skill", {"name": "anime_download_and_trial"}), ("search_resources", {"query": "星河旅行"})]
    steps.extend(("download_best_release", {"query": "星河旅行", "candidate_url": row["url"]}) for row in rig.sources)
    rig.run("下载星河旅行整季", steps)
    assert [c[0] for c in rig.calls] == list("abcd")
    assert [r["hash"] for r in rig.rows] == ["d" * 40]


@pytest.mark.parametrize(
    "wrong", ["星河旅行 - 12", "星河旅行 [07-09 合集]", "星河旅行 第二季 [01-12 合集]", "风中漫步 [01-12 合集]"]
)
def test_bad_scope_never_reaches_qb_or_offline_fallback(rig, wrong):
    source = release(wrong, "a")
    rig.sources.append(source)
    for kwargs in ({}, {"candidate_url": source["url"]}):
        result = rig.download("下载星河旅行整季", query="星河旅行", release_hint="简体中文", **kwargs)
        assert not result["ok"] and not result.get("fallback_magnets")
    assert not rig.calls


def test_fractional_episode_and_short_title(rig):
    rig.sources.extend([release("远行 [11]", "a"), release("远行 [11.5]", "b"), release("远行 [01-12 合集]", "c")])
    assert rig.download("只下载远行第11.5集", query="远行")["ok"]
    assert [c[0] for c in rig.calls] == ["b"]


def test_verified_count_and_season_from_title(rig):
    rig.sources.extend(
        [
            release("星河旅行 第一季 [01-12 合集]", "a"),
            release("星河旅行 第二季 [01-06 合集]", "b"),
            release("星河旅行 第二季 [01-12]", "c"),
        ]
    )
    result = rig.download("下载第二季", query="星河旅行 第二季", subject_id=123)
    assert result["ok"] and result["is_full_season"] and rig.calls[0][0] == "c"


def test_metadata_and_site_boundaries():
    assert not classify_release("作品 BDRip")["is_full_season"]
    assert classify_release("作品 S01E01-E12", total=12)["is_full_season"]
    assert classify_release("作品 - 03 完整版")["episode"] == 3
    assert not DownloadTarget("远行", 1, None, True).accepts("远行者 [01-12 合集]")
    slow = release("远行 [01-12 合集]", "c")
    assert slow in merge_sites([[{"url": str(i)} for i in range(35)], [slow]])[:12]


@pytest.mark.parametrize("state", ["downloading", "forcedDL"])
def test_static_progress_and_seed_count_are_not_transfer(state):
    from ab_monitor.agents.download_trial import _alive

    row = {"state": state, "progress": 0.4, "num_complete": 4, "downloaded": 20, "dlspeed": 0}
    assert not _alive(row, 20)
    assert _alive(row, 19)


def test_raw_not_automatically_submitted(rig):
    source = release("远行 [01-12 合集]", "a")
    source["label"] = "远行 [01-12 合集] [1080p] [RAW]"
    rig.sources.append(source)
    assert not rig.download("下载远行整季", query="远行")["ok"]
    assert not rig.calls


def test_file_evidence_and_compact_season():
    from ab_monitor.agents.download_target import files_conflict

    target = DownloadTarget.resolve("星河旅行", {}, "下载星河旅行S02整季", "", 3)
    assert target.season == 2
    label = "星河旅行S02 [01-03 合集]"
    assert target.accepts(label)
    files = [{"name": "02.mkv"}, {"path": "dir/01.mp4"}, {"name": "03.ass"}]
    assert files_conflict(target, label, files)
    assert not files_conflict(target, label, [*files, {"name": "S02E03.mkv"}])
    assert files_conflict(target, label, [{"name": "S01E03.mkv"}])
    assert not files_conflict(target, label, [{"name": "unclear.mkv"}])


def test_same_episode_alternatives_stop_after_first_live_source(rig):
    rig.dead.add("a")
    rig.sources.extend(release(f"[{d}] 星河旅行 03", d) for d in "abc")
    result = rig.download("下载星河旅行第三集", query="星河旅行")
    assert result["ok"]
    assert [key for key, _ in rig.calls] == ["a", "b"]
    assert not classify_release("星河旅行 全6集", total=12)["is_full_season"]


def test_conflicting_qb_files_block_later_model_trials(rig):
    rig.monitor.qb.torrent_files = lambda key: [{"name": "01.mkv"}, {"name": "02.mkv"}]
    rig.sources.extend(release(f"[{d}] 星河旅行 [01-12 合集]", d) for d in "ab")
    steps = [("search_resources", {"query": "星河旅行"})]
    steps.extend(("download_best_release", {"query": "星河旅行", "candidate_url": row["url"]}) for row in rig.sources)
    rig.run("下载星河旅行整季", steps)
    assert [key for key, _ in rig.calls] == ["a"]
    assert [row["hash"] for row in rig.rows] == ["a" * 40]
