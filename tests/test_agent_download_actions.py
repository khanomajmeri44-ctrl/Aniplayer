"""Download sources, candidate binding, task controls and deletion approvals."""

from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from ab_monitor.agents.builtin_tools import QuarkFetchDownloadTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
    _year_in_bounds,
)
from agent_test_support import (
    FakeCache,
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    UnavailableAI,
    _clean_text_for_tools,
    runtime_with_jobs,
)
from job_domain_test_support import build_job_service, read_job_rows

import ab_bangumi_monitor as legacy_core


def test_agent_mikan_confirmation_is_owner_scoped_and_idempotent(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "测试追番")
    run, _created = repository.create_agent_run(thread["id"], "owner", "测试追番", "proposal-run")
    repository.update_agent_run(run["id"], status="completed", completed_at=time.time())
    result = {
        "items": [
            {
                "key": "mikan:3905",
                "title": "测试追番",
                "mikan_id": 3905,
                "locally_available": False,
                "sources": ["mikan"],
            }
        ]
    }
    service._prepare_proposals(result, run_id=run["id"], owner_id="owner")
    proposal_id = result["items"][0]["action"]["id"]

    queued = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], proposal_id)
    repeated = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], proposal_id)

    assert queued["job"]["type"] == "subscribe"
    assert repeated["existing"] is True
    # 幂等由任务服务的原子去重保证: 两次确认只落一张订阅任务卡。
    subscribe_jobs = [job for job in read_job_rows(monitor.background_jobs).values() if job.get("type") == "subscribe"]
    assert len(subscribe_jobs) == 1
    assert subscribe_jobs[0]["payload"]["auto_select"] is True
    assert monitor.follow_calls  # 首次确认即记录追番关注
    try:
        service.confirm_action({"id": "other", "username": "other"}, run["id"], proposal_id)
    except ValueError as exc:
        assert "失效" in str(exc) or "不匹配" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("another user confirmed an owner-scoped proposal")


def test_agent_non_mikan_candidate_defers_source_lookup_until_confirmation(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "测试追番")
    run, _created = repository.create_agent_run(thread["id"], "owner", "测试追番", "source-run")
    repository.update_agent_run(run["id"], status="completed", completed_at=time.time())
    result = {
        "items": [
            {
                "key": "bangumi:123",
                "title": "测试动画",
                "original_title": "Test Anime",
                "bangumi_subject_id": 123,
                "mikan_id": None,
                "locally_available": False,
                "sources": ["bangumi"],
            }
        ]
    }

    service._prepare_proposals(result, run_id=run["id"], owner_id="owner")
    action = result["items"][0]["action"]

    assert action["type"] == "agent_source_discovery"
    assert action["label"] == "下载"
    assert not any(job.get("type") == "agent_download" for job in monitor.jobs.values())


def test_confirmed_external_download_submits_once_and_follow_checking_stays_disabled(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "测试追番")
    run, _created = repository.create_agent_run(thread["id"], "owner", "测试追番", "external-follow")
    repository.update_agent_run(run["id"], status="completed", completed_at=time.time())
    result = {
        "items": [
            {
                "key": "bangumi:123",
                "title": "测试动画",
                "original_title": "Test Anime",
                "bangumi_subject_id": 123,
                "mikan_id": None,
                "locally_available": False,
                "sources": ["bangumi"],
            }
        ]
    }
    service._prepare_proposals(result, run_id=run["id"], owner_id="owner")
    proposal_id = result["items"][0]["action"]["id"]
    magnets = [
        "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
        "magnet:?xt=urn:btih:89abcdef0123456789abcdef0123456789abcdef",
    ]
    monkeypatch.setattr(
        service,
        "_discover_sources",
        lambda _proposal, _job_id, **_kwargs: {
            "sources": [
                {"kind": "magnet", "url": magnets[0], "label": "测试动画 01 1080p CHS"},
                {"kind": "magnet", "url": magnets[1], "label": "测试动画 02 1080p CHS"},
            ],
            "_audit": [{"source": "test", "status": "selected", "candidates": 2}],
        },
    )

    queued = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], proposal_id)
    service.run_action_job(queued["job"]["id"])

    proposal = monitor.cache.get("agent_proposal", proposal_id)
    follow = repository.get_agent_external_follow(proposal["follow_id"])
    assert follow is not None
    assert follow["status"] == "active"
    assert len(follow["submitted_sources"]) == 2
    assert [row[0] for row in monitor.qb.added] == magnets

    # 跟进检查已全面停用: 即便 follow 到期, 调度器也不再入队任何后台检查。
    repository.update_agent_external_follow(follow["id"], next_check_at=0)
    assert service.enqueue_due_follows() == 0
    assert not [
        job for job in monitor.jobs.values()
        if job.get("type") == "agent_download" and job.get("status") == "queued"
    ]


def test_download_best_release_description_keeps_voice_and_privacy() -> None:
    """download_best_release 描述与人设口播/脱敏边界一致: 自然报信, 不引导复述服务器路径。"""
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool

    text = DownloadBestReleaseTool.spec.description
    assert "自然地告诉用户" in text
    assert "不要在回答里复述服务器路径" in text
    assert "明确要求下载" in text and "search_resources" in text


def test_prepare_fix_proposals_validates_against_snapshot(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = SimpleNamespace(
        cache=FakeCache(),
        status_snapshot=lambda *_args: {"items": [{
            "id": 7,
            "title": "日常",
            "episode_statuses": [
                {"episode": 3, "status": "missing", "can_retry_download": True,
                 "retry_torrent_id": 88, "retry_source_url": "https://example.test/ep3.torrent", "retry_source_hash": "c" * 40},
                {"episode": 4, "status": "missing", "can_retry_download": False},
            ],
        }]},
    )
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = {"fixes": [
        {"bangumi_id": 7, "episode": 3, "title": "日常", "reason": "死种，有补源"},
        {"bangumi_id": 7, "episode": 4, "title": "日常", "reason": "无补源，不该成为提案"},
        {"bangumi_id": 999, "episode": 1, "title": "编造的作品", "reason": "幻觉条目"},
    ]}
    prepared = service._prepare_fix_proposals(result, run_id="run-1", owner_id="owner")

    assert prepared == 1
    fixes = result["fixes"]
    assert len(fixes) == 1 and fixes[0]["episode"] == 3
    action = fixes[0]["action"]
    assert action["type"] == "agent_retry_download" and action["state"] == "ready"
    stored = monitor.cache.get("agent_proposal", action["id"], 60)
    assert stored["bangumi_id"] == 7 and stored["episode"] == 3
    assert stored["retry_source_hash"] == "c" * 40
    assert stored["retry_source_url"] == "https://example.test/ep3.torrent"


def test_retry_download_action_confirms_via_server_validated_source() -> None:
    from ab_monitor.agents.actions import AgentActionContext, RetryDownloadAction

    calls: dict[str, Any] = {}

    def retry_download_from_source(bangumi_id, episode, source_url=None, source_hash=None, dry_run=False):
        calls.update(bangumi_id=bangumi_id, episode=episode, source_url=source_url, source_hash=source_hash, dry_run=dry_run)
        return {"ok": True, "message": "已重新提交下载任务", "hash": "d" * 40, "source_type": "rss"}

    monitor = SimpleNamespace(retry_download_from_source=retry_download_from_source)
    runtime = runtime_with_jobs(monitor=monitor, legacy=FakeLegacy())
    context = AgentActionContext(
        runtime=runtime,
        repository=SimpleNamespace(),
        proposal={
            "id": "p1", "type": "agent_retry_download",
            "bangumi_id": 7, "episode": 3,
            "retry_source_url": "https://example.test/ep3.torrent", "retry_source_hash": "c" * 40,
        },
        user={"id": "owner", "username": "owner"},
        queue_external_download=lambda *_args: {},
    )
    result = RetryDownloadAction(_clean_text_for_tools).confirm(context)

    assert calls == {
        "bangumi_id": 7, "episode": 3,
        "source_url": "https://example.test/ep3.torrent", "source_hash": "c" * 40,
        "dry_run": False,
    }
    assert result["ok"] is True
    assert "已重新提交" in result["message"]

    broken = AgentActionContext(
        runtime=runtime, repository=SimpleNamespace(),
        proposal={"id": "p2", "type": "agent_retry_download", "bangumi_id": 0, "episode": 0},
        user={"id": "owner"}, queue_external_download=lambda *_args: {},
    )
    try:
        RetryDownloadAction(_clean_text_for_tools).confirm(broken)
        raise AssertionError("should reject proposal without bangumi/episode")
    except ValueError as exc:
        assert "缺少" in str(exc)


def test_agent_run_surfaces_download_fixes_end_to_end(tmp_path: Path) -> None:
    class FixAwareAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)
            self.rounds = 0

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": [], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": f"call-{self.rounds}", "type": "function",
                    "function": {"name": "list_download_issues", "arguments": json.dumps({})},
                }]}
            return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    class FixLibraryMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = FixAwareAI(final_payload)
            self.retry_calls: list[dict[str, Any]] = []

        def ai_client(self) -> FixAwareAI:
            return self.model

        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {"items": [{
                "id": 7, "title": "日常",
                "episode_statuses": [
                    {"episode": 3, "status": "missing", "can_retry_download": True,
                     "retry_torrent_id": 88, "retry_source_url": "https://example.test/ep3.torrent", "retry_source_hash": "c" * 40},
                    {"episode": 1, "status": "ok", "can_retry_download": False, "qb_tasks": []},
                ],
            }]}

        def retry_download_from_source(self, bangumi_id, episode, source_url=None, source_hash=None, dry_run=False):
            self.retry_calls.append({"bangumi_id": bangumi_id, "episode": episode, "source_url": source_url, "source_hash": source_hash})
            return {"ok": True, "message": "已重新提交下载任务", "bangumi_id": bangumi_id, "episode": episode}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "检查发现第 3 集是死种，已有核验补源，可以直接修复。",
        "items": [],
        "fixes": [
            {"bangumi_id": 7, "episode": 3, "title": "日常", "reason": "缺集，存在补源来源"},
            {"bangumi_id": 7, "episode": 1, "title": "日常", "reason": "健康集，不该成为提案"},
        ],
    }
    monitor = FixLibraryMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "帮我检查下载，把死种换成可用的。", action_key="fix-e2e-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    fixes = run["result"]["fixes"]
    assert len(fixes) == 1 and fixes[0]["episode"] == 3
    assert fixes[0]["action"]["type"] == "agent_retry_download"
    # 确认执行走服务端校验过的来源
    confirmed = service.confirm_action({"id": "owner", "username": "owner"}, queued["run"]["id"], fixes[0]["action"]["id"])
    assert confirmed["ok"] is True
    assert monitor.retry_calls == [{
        "bangumi_id": 7, "episode": 3,
        "source_url": "https://example.test/ep3.torrent", "source_hash": "c" * 40,
    }]


def test_evidence_degrades_unlinked_secondary_id_instead_of_dropping_work() -> None:
    """Mikan 条目常缺 bangumi 关联(生产实例: mikan 4015「再见,拉拉」↔ bangumi
    495291「再见菈菈」)。模型合并两个来源时, 关联无法共现证明——必须降级为
    保留已核验主身份, 而不是把正确作品整条丢弃变成"没有结果"。"""
    from ab_monitor.agents.recommendations import RecommendationEvidence

    evidence = RecommendationEvidence()
    evidence.record("search_bangumi", {"ok": True, "results": [
        {"bangumi_subject_id": 495291, "name_cn": "再见菈菈", "name": "さよならララ",
         "rating": 7.5, "date": "2026-07-05", "summary": "人鱼公主的故事。", "images": {}},
    ]})
    evidence.record("get_bangumi_subject", {"ok": True, "subject": {
        "bangumi_subject_id": 495291, "name_cn": "再见菈菈", "name": "さよならララ",
        "rating": 7.5, "year": "2026", "eps": 12, "summary": "人鱼公主的故事。",
    }})
    evidence.record("search_mikan", {"ok": True, "results": [
        {"mikan_id": 4015, "bangumi_subject_id": None, "title": "再见，拉拉"},
    ]})

    resolved = evidence.resolve({
        "bangumi_subject_id": 495291, "mikan_id": 4015,
        "title": "再见菈菈", "reason": "用户想看的正是这一部",
    })

    assert resolved is not None, "unlinked mikan id must not erase the verified bangumi work"
    assert resolved["bangumi_subject_id"] == 495291
    assert resolved["title"] == "再见菈菈"
    assert resolved["mikan_id"] is None, "unproven source id must not be attached"
    assert resolved["locally_available"] is False
    assert resolved["citations"] == [{"label": "Bangumi", "url": "https://bangumi.tv/subject/495291"}]

    # 主 id 本身不在证据里(编造)仍然拒绝——反幻觉语义不变。
    assert evidence.resolve({"bangumi_subject_id": 999999, "mikan_id": 0}) is None


def test_get_download_status_reports_per_episode_tasks() -> None:
    from ab_monitor.agents.builtin_tools import GetDownloadStatusTool

    monitor = SimpleNamespace(status_snapshot=lambda: {"items": [{
        "id": 50, "title": "伪恋", "status": "downloading",
        "episode_statuses": [
            {"episode": 1, "status": "complete", "local_files": ["a.mkv"], "playable": True,
             "qb_tasks": [{"hash": "h1", "name": "Nisekoi - 01", "state": "pausedUP", "progress": 1, "dlspeed": 0}]},
            {"episode": 2, "status": "downloading", "playable": False,
             "qb_tasks": [{"hash": "h2", "name": "Nisekoi - 02", "state": "downloading", "progress": 0.4, "dlspeed": 524288, "num_seeds": 3, "num_leechs": 9}]},
        ],
    }]})
    tool = GetDownloadStatusTool(lambda value, limit=500: str(value or "")[:limit])
    result = tool.execute({"bangumi_id": 50}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={}))
    assert result["ok"] is True
    assert result["title"] == "伪恋"
    assert result["episodes"][1]["tasks"][0]["dlspeed_kb"] == 512.0
    assert result["episodes"][1]["tasks"][0]["hash"] == "h2"
    assert result["episodes"][0]["playable"] is True
    missing = tool.execute({"bangumi_id": 999}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={}))
    assert missing["ok"] is False


def test_task_magnet_strips_trackers_and_builds_from_hash() -> None:
    from ab_monitor.agents.builtin_tools import _task_magnet

    # 带 tracker(含 passkey)的 qB magnet_uri: 只保留 xt/dn。
    dirty = "magnet:?xt=urn:btih:abc123&dn=Frieren+12&tr=http%3A%2F%2Fpriv.example%2Fabc%2FpasskeySECRET&ws=http://x"
    assert _task_magnet({"hash": "ABC123", "name": "Frieren 12", "magnet_uri": dirty}) == (
        "magnet:?xt=urn:btih:abc123&dn=Frieren%2012"
    )
    # 无 magnet_uri: 用 hash+名称自造。
    assert _task_magnet({"hash": "def456", "name": "野崎君 01"}) == (
        "magnet:?xt=urn:btih:def456&dn=" + urllib.parse.quote("野崎君 01")
    )
    # 无 hash 无 uri: 空串。
    assert _task_magnet({"name": "ghost"}) == ""


def test_get_download_status_includes_task_magnet() -> None:
    from ab_monitor.agents.builtin_tools import GetDownloadStatusTool

    monitor = SimpleNamespace(status_snapshot=lambda: {"items": [{
        "id": 51, "title": "葬送的芙莉莲", "status": "stalled",
        "episode_statuses": [
            {"episode": 12, "status": "stalled", "playable": False,
             "qb_tasks": [{"hash": "ff12", "name": "Frieren - 12", "state": "stalledDL", "progress": 0.3, "dlspeed": 0,
                           "magnet_uri": "magnet:?xt=urn:btih:ff12&dn=Frieren+-+12&tr=http://t/secret"}]},
        ],
    }]})
    tool = GetDownloadStatusTool(lambda value, limit=500: str(value or "")[:limit])
    result = tool.execute({"bangumi_id": 51}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={}))
    task = result["episodes"][0]["tasks"][0]
    assert task["magnet"] == "magnet:?xt=urn:btih:ff12&dn=Frieren%20-%2012"
    assert "tr=" not in task["magnet"]


def test_set_download_priority_resumes_and_tops() -> None:
    from ab_monitor.agents.builtin_tools import SetDownloadPriorityTool

    class FakeQb:
        def __init__(self) -> None:
            self.resumed: list[str] = []
            self.topped: list[str] = []

        def resume(self, torrent_hash: str) -> None:
            self.resumed.append(torrent_hash)

        def top_priority(self, hashes: str) -> None:
            self.topped.append(hashes)

    monitor = SimpleNamespace(status_snapshot=lambda: {"items": [{
        "id": 52, "summary": "伪恋 第二季",
        "episode_statuses": [
            {"episode": 1, "qb_tasks": [{"hash": "AA", "state": "pausedDL", "progress": 0.2}]},
            {"episode": 2, "qb_tasks": [{"hash": "BB", "state": "queuedDL", "progress": 0.0}, {"hash": "CC", "state": "pausedUP", "progress": 1}]},
        ],
    }]})
    qb = FakeQb()
    monitor.qb = qb
    tool = SetDownloadPriorityTool(lambda value, limit=500: str(value or "")[:limit])
    result = tool.execute({"bangumi_id": 52}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={}))
    assert result["ok"] is True
    assert result["tasks_prioritized"] == 2
    assert result["resumed_from_paused"] == 1
    assert qb.resumed == ["aa"]
    assert len(qb.topped) == 1
    assert set(qb.topped[0].split("|")) == {"aa", "bb"}
    none_pending = tool.execute({"bangumi_id": 52, "episode": 99}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor, qb=qb), seen={}))
    assert none_pending["ok"] is False


def test_list_active_downloads_merges_qb_and_background_jobs() -> None:
    from ab_monitor.agents.builtin_tools import ListActiveDownloadsTool

    now = "2026-10-01T12:00:00+09:00"
    jobs_service = build_job_service(seed={
        "ag-1": {"id": "ag-1", "type": "agent_download", "status": "running", "percent": 40,
                 "title": "Agent 下载：伪恋 第二季", "message": "正在提交", "owner_id": "owner",
                 "created_at": now, "updated_at": now},
        "scan-1": {"id": "scan-1", "type": "media_scan", "status": "running", "percent": 10,
                   "title": "媒体扫描", "message": "", "owner_id": "owner",
                   "created_at": now, "updated_at": now},
        "sub-1": {"id": "sub-1", "type": "subscribe", "status": "queued", "percent": 4,
                  "title": "追番：轻音少女", "message": "", "owner_id": "owner",
                  "created_at": now, "updated_at": now},
    })
    monitor = SimpleNamespace(
        qb=SimpleNamespace(torrents=lambda: [
            {"name": "[SubGroup] 伪恋 第二季 - 01 [1080p]", "state": "downloading", "progress": 0.45, "dlspeed": 2_400_000,
             "hash": "aabb00112233445566778899aabbccddeeff0011",
             "magnet_uri": "magnet:?xt=urn:btih:aabb00112233445566778899aabbccddeeff0011&tr=http://tracker/announce"},
            {"name": "finished.seed.only", "state": "pausedUP", "progress": 1, "dlspeed": 0, "hash": "FF00112233445566778899AABBCCDDEEFF001122"},
        ]),
    )
    service = AgentService(runtime_with_jobs(monitor=monitor, repository=object(), jobs=jobs_service))  # type: ignore[arg-type]
    rows = service.active_download_rows(owner_id="owner")
    titles = [row["title"] for row in rows]
    assert any("伪恋 第二季 - 01" in title for title in titles)
    # 已下载完成的做种任务保留: 「我想看X」命中它时应回答「已下载完成」。
    assert "finished.seed.only" in titles
    assert "Agent 下载：伪恋 第二季" in titles
    assert "追番：轻音少女" in titles
    assert not any("媒体扫描" in title for title in titles)
    # 下载中的任务排在最前。
    assert titles.index("[SubGroup] 伪恋 第二季 - 01 [1080p]") < titles.index("finished.seed.only")
    # 当前任务的磁力链接直接可用: 有 magnet_uri 用原值, 没有则用 infohash+名称构造。
    # 非管理员视图剥离 tracker(可能含 passkey), 管理员保留原值 (VULN-026)。
    downloading_row = next(row for row in rows if "伪恋 第二季 - 01" in row["title"])
    assert downloading_row["magnet"] == "magnet:?xt=urn:btih:aabb00112233445566778899aabbccddeeff0011"
    seed_row = next(row for row in rows if row["title"] == "finished.seed.only")
    assert seed_row["magnet"] == "magnet:?xt=urn:btih:ff00112233445566778899aabbccddeeff001122&dn=finished.seed.only"
    admin_rows = service.active_download_rows(owner_id="owner", is_admin=True)
    admin_row = next(row for row in admin_rows if "伪恋 第二季 - 01" in row["title"])
    assert admin_row["magnet"] == "magnet:?xt=urn:btih:aabb00112233445566778899aabbccddeeff0011&tr=http://tracker/announce"

    tool = ListActiveDownloadsTool(lambda value, limit=500: str(value or "")[:limit])
    result = tool.execute(
        {}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor, jobs=jobs_service), seen={}, service=service, user_id="owner")
    )
    assert result["ok"] is True
    assert result["total"] == len(rows)
    assert result["_result_budget"] == 8_000
    filtered = tool.execute({"query": "伪恋"}, AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={}, service=service))
    assert filtered["total"] >= 1
    assert all("伪恋" in row["title"] for row in filtered["results"])
    assert any(row.get("magnet", "").startswith("magnet:?xt=urn:btih:") for row in filtered["results"])


def test_downloading_candidates_annotated_and_not_proposed_again() -> None:
    monitor = SimpleNamespace(
        qb=SimpleNamespace(torrents=lambda: [
            {"name": "[LoliHouse] 伪恋 第二季 [01-12][1080p]", "state": "downloading", "progress": 0.3, "dlspeed": 1_000_000},
        ]),
        jobs_payload=lambda user: {"jobs": []},
        status_snapshot=lambda *_args: {"items": []},
        cache=FakeCache(),
        ai_client=lambda: UnavailableAI(),
        _public_job=lambda job: dict(job),
    )
    service = AgentService(runtime_with_jobs(monitor=monitor, repository=object(), jobs=build_job_service()))  # type: ignore[arg-type]
    items = [{"key": "web:abc", "title": "伪恋 第二季", "original_title": "ニセコイ", "locally_available": False, "mikan_id": None, "sources": ["web"], "citations": []}]
    service._annotate_active_downloads(items)
    assert items[0]["downloading"] is True
    assert "30.0%" in items[0]["download_note"]

    result = {"items": items, "fixes": [], "resources": []}
    prepared = service._prepare_proposals(result, run_id="run", owner_id="owner")
    assert prepared is None
    assert all(item.get("action") is None for item in result["items"])

    # 答案兜底: 模型没有提到下载状态时, 服务端必须补上事实, 不让用户重复添加。
    note_result = {"items": items, "answer": "已为你找到《伪恋 第二季》。该资源暂未加入片库。"}
    service._ensure_download_notes(note_result)
    assert "已在下载队列" in note_result["answer"]
    assert "无需重复添加" in note_result["answer"]
    # 模型已经自行说明时不再重复追加。
    model_answer = {"items": items, "answer": "《伪恋 第二季》已在下载队列中，30.0%，无需重复添加。"}
    service._ensure_download_notes(model_answer)
    assert model_answer["answer"].count("已在下载队列") == 1


def test_qb_skip_missing_files_sets_priority_and_resumes() -> None:
    """只做种已下载部分: 未完成文件优先级 0, 已完成文件保留, 任务恢复做种。"""
    from ab_monitor.agents.builtin_tools import QbSeedDownloadedOnlyTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    calls: list[tuple[str, int]] = []
    resumed: list[str] = []

    class FakeQb:
        @staticmethod
        def torrents():
            return [
                {"hash": "aa" * 20, "name": "[VCB-Studio] Nisekoi II [Ma10p_1080p]"},
                {"hash": "bb" * 20, "name": "别的任务"},
            ]

        @staticmethod
        def torrent_files(h: str):
            assert h == "aa" * 20
            return [
                {"index": 0, "name": "[VCB] Nisekoi II [01].mkv", "progress": 1.0},
                {"index": 1, "name": "[VCB] Nisekoi II [02].mkv", "progress": 1.0},
                {"index": 2, "name": "CDs/track.flac", "progress": 0.0},
                {"index": 3, "name": "Scans/IMG_001.jpg", "progress": 0.5},
            ]

        @staticmethod
        def set_file_priority(h: str, index: int, priority: int) -> None:
            calls.append((h[:2], index, priority))

        @staticmethod
        def resume(h: str) -> None:
            resumed.append(h)

    qb = FakeQb()
    runtime = runtime_with_jobs(monitor=SimpleNamespace(qb=qb))
    tool = QbSeedDownloadedOnlyTool(clean)
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()})

    result = tool.execute({"name": "Nisekoi II"}, ctx)
    assert result["ok"] is True
    assert result["skipped_files"] == 2
    assert sorted(calls) == [("aa", 2, 0), ("aa", 3, 0)]
    assert resumed == ["aa" * 20]

    none_found = tool.execute({"name": "不存在的任务"}, ctx)
    assert none_found["ok"] is False


def test_year_bounds_keep_unknown_year_candidates() -> None:
    """年份区间只淘汰年份已知且越界的候选; 年份未知的已核验作品保留
    (「帮我下载」类追问的意图可能从上下文带出年份条件)。"""

    assert _year_in_bounds(None, 2025, lower=True) is True
    assert _year_in_bounds("2025", 2025, lower=True) is True
    assert _year_in_bounds("2022", 2025, lower=True) is False
    assert _year_in_bounds("2026", 2025, lower=False) is False
    assert _year_in_bounds("abc", 2025, lower=True) is True


def test_download_best_release_tests_candidates_and_picks_alive(monkeypatch: Any) -> None:
    """真机试种: 死种(无速度无做种)当场删除换下一个, 赢家(有速度)保留。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)

    added: dict[str, dict[str, Any]] = {}
    deleted: list[str] = []

    class FakeQb:
        @staticmethod
        def torrents():
            return list(added.values())

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            # 用 URL 中的 btih 部分做 hash 以便区分不同候选
            import re as _re
            m = _re.search(r"btih:([a-f0-9]+)", url)
            h = m.group(1) if m else url[:40]
            state = "metaDL" if "dead" in url.lower() else ("downloading" if "Alive" in url else "unknown")
            progress = 0.4 if "Alive" in url else 0.0
            added[h] = {"hash": h, "name": url[:40], "state": state,
                        "progress": progress, "dlspeed": 1024 if progress else 0, "num_complete": 0, "save_path": save_path,
                        "tags": tag, "content_path": "", "downloaded": 0, "added_on": 1}

        @staticmethod
        def add_torrent_bytes(content: bytes, filename: str, save_path: str, *, tag: str | None = None) -> str:
            pass

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            added.pop(h, None)
            deleted.append(h)

    class FakeSvc:
        @staticmethod
        def web_resource_search(_query: str):
            return [
                {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "d" * 40 + "&dn=Dead", "label": "某番 Dead Release", "site": "s1"},
                {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Alive", "label": "某番 Alive Release", "site": "s2"},
            ]

        @staticmethod
        def _select_sources(candidates, _terms, target_season=None):
            return list(candidates)

    service = SimpleNamespace(web_resource_search=FakeSvc.web_resource_search, _select_sources=FakeSvc._select_sources)
    qb = FakeQb()
    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=qb, default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=service)
    tool = DownloadBestReleaseTool(clean)
    result = tool.execute({"query": "某番"}, ctx)
    assert result["ok"] is True
    # 两个候选都应被测试: dead 被删, alive 保留为赢家
    assert ("d" * 40) in deleted
    assert ("a" * 40) not in deleted
    assert result["qb_status"].startswith("downloading")
    assert len(deleted) >= 1  # dead 候选已被删除


def test_download_best_release_accepts_llm_selected_candidate(monkeypatch: Any) -> None:
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)
    added: dict[str, dict[str, Any]] = {}

    class FakeQb:
        @staticmethod
        def torrents():
            return list(added.values())

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            import re as _re
            match = _re.search(r"btih:([a-f0-9]+)", url)
            value = match.group(1) if match else url[:40]
            added[value] = {"hash": value, "name": "picked", "state": "downloading",
                            "progress": 0.2, "dlspeed": 1024, "num_complete": 2,
                            "save_path": save_path, "tags": tag}
            return "Ok."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            added.pop(h, None)

    class FakeSvc:
        @staticmethod
        def web_resource_search(_query: str):
            return [
                {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "d" * 40 + "&dn=Dead", "label": "某番 Dead Release", "site": "s1"},
                {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Alive", "label": "某番 Alive Release", "site": "s2"},
            ]

        @staticmethod
        def _select_sources(*_args: Any, **_kwargs: Any):
            raise AssertionError("LLM-selected candidate must bypass automatic source selection")

    service = SimpleNamespace(web_resource_search=FakeSvc.web_resource_search, _select_sources=FakeSvc._select_sources)
    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value),
    )
    context = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=service)
    tool = DownloadBestReleaseTool(clean)

    result = tool.execute(
        {
            "query": "某番",
            "candidate_url": "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Alive",
        },
        context,
    )

    assert result["ok"] is True
    assert result["release"] == "某番 Alive Release"


def test_download_best_release_accepts_seen_web_url_but_not_invented(monkeypatch: Any) -> None:
    """search_web/read_web_page 实际返回的磁力可直提; 编造 URL 仍被拒绝。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)
    added: dict[str, dict[str, Any]] = {}

    class FakeQb:
        @staticmethod
        def torrents():
            return list(added.values())

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            import re as _re
            match = _re.search(r"btih:([a-f0-9]+)", url)
            value = match.group(1) if match else url[:40]
            added[value] = {"hash": value, "name": "web-picked", "state": "downloading",
                            "progress": 0.2, "dlspeed": 1024, "num_complete": 2,
                            "save_path": save_path, "tags": tag}
            return "Ok."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            added.pop(h, None)

    service = SimpleNamespace(
        web_resource_search=lambda _query: [],
        _select_sources=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("seen-URL candidate must bypass automatic source selection")
        ),
    )
    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda value: value),
    )
    seen_url = "magnet:?xt=urn:btih:" + "b" * 40 + "&dn=FromWeb"
    context = AgentToolContext(
        runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service, seen_urls={seen_url},
    )
    tool = DownloadBestReleaseTool(clean)
    result = tool.execute({"query": "FromWeb", "candidate_url": seen_url}, context)
    assert result["ok"] is True and result["release"] == "本轮工具返回的来源"
    assert "b" * 40 in added

    mismatch = tool.execute({"query": "DifferentShow", "candidate_url": seen_url}, context)
    assert mismatch["ok"] is False and "不匹配" in mismatch["error"]

    invented = "magnet:?xt=urn:btih:" + "c" * 40 + "&dn=Invented"
    rejected = tool.execute({"query": "另一番", "candidate_url": invented}, context)
    assert rejected["ok"] is False and "不是本轮" in rejected["error"]
    assert "c" * 40 not in added

    outage_magnet = "magnet:?xt=urn:btih:" + "e" * 40 + "&dn=Outage"
    outage_service = SimpleNamespace(
        web_resource_search=lambda _query: (_ for _ in ()).throw(RuntimeError("site down")),
        _select_sources=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not select")),
    )
    outage_context = AgentToolContext(
        runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=outage_service, seen_urls={outage_magnet},
    )
    survived = tool.execute({"query": "Outage", "candidate_url": outage_magnet}, outage_context)
    assert survived["ok"] is True and "e" * 40 in added


def test_retry_download_tool_preserves_fractional_episode() -> None:
    from ab_monitor.agents.builtin_tools import RetryDownloadTool

    captured: dict[str, Any] = {}

    def retry(bangumi_id: int, episode: Any, *, dry_run: bool = False) -> dict[str, Any]:
        captured.update(bangumi_id=bangumi_id, episode=episode, dry_run=dry_run)
        return {"ok": True, "message": "已提交", "bangumi_id": bangumi_id, "episode": episode}

    context = AgentToolContext(
        runtime=SimpleNamespace(downloads=SimpleNamespace(retry=retry)),
        seen={"bangumi": set(), "mikan": set(), "local": set()},
    )
    result = RetryDownloadTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"bangumi_id": 7, "episode": 2.5}, context
    )
    assert result["ok"] is True
    assert captured == {"bangumi_id": 7, "episode": 2.5, "dry_run": False}


def test_candidate_identity_requires_work_and_season() -> None:
    from ab_monitor.agents.builtin_tools import _candidate_matches_work

    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show%20S02", "Show 第二季", 2) is True
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show", "Show 第二季", 2) is False
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Other", "Show", 1) is False
    # 第一季也必须拒绝明确标记 S02/第二季的来源。
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show%20S02", "Show", 1) is False
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show%20S01", "Show", 1) is True
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show%20第二季", "Show", 1) is False
    assert _candidate_matches_work("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Show%20第二季", "Show 第二季", 2) is True


def test_get_download_files_reports_counts_and_progress() -> None:
    from ab_monitor.agents.download_tools import GetDownloadFilesTool

    class FakeQb:
        @staticmethod
        def torrent_files(torrent_hash: str):
            assert torrent_hash == "aa" * 20
            return [
                {"index": 0, "name": "Show - 01.mkv", "size": 1000, "progress": 1.0, "priority": 1},
                {"index": 1, "name": "Show - 02.mkv", "size": 2000, "progress": 0.5, "priority": 1},
                {"index": 2, "name": "NCOP.mkv", "size": 500, "progress": 0.0, "priority": 0},
            ]

    runtime = runtime_with_jobs(monitor=SimpleNamespace(qb=FakeQb()), legacy=FakeLegacy())
    context = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()})
    tool = GetDownloadFilesTool(lambda value, limit=500: str(value or "")[:limit])

    result = tool.execute({"hash": "AA" * 20, "limit": 2}, context)
    assert result["ok"] is True
    assert result["total_files"] == 3 and result["returned_files"] == 2
    assert result["completed_files"] == 1 and result["incomplete_files"] == 2
    assert result["total_size"] == 3500 and result["completed_size"] == 2000
    assert result["truncated"] is True
    assert "已完成 1 个" in result["message"]
    assert tool.execute({}, context)["ok"] is False


def test_control_download_pause_and_resume_by_llm_choice() -> None:
    from ab_monitor.agents.control_tools import ControlDownloadTool

    calls: list[tuple[str, str]] = []

    class FakeQb:
        @staticmethod
        def torrents():
            return [
                {"hash": "a" * 40, "name": "Show A - 01", "state": "downloading"},
                {"hash": "b" * 40, "name": "Show B - 02", "state": "pausedDL"},
            ]

        @staticmethod
        def pause(torrent_hash: str) -> None:
            calls.append(("pause", torrent_hash))

        @staticmethod
        def resume(torrent_hash: str) -> None:
            calls.append(("resume", torrent_hash))

    runtime = runtime_with_jobs(monitor=SimpleNamespace(qb=FakeQb()))
    context = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()})
    tool = ControlDownloadTool(lambda value, limit=500: str(value or "")[:limit])

    paused = tool.execute({"action": "pause", "hashes": ["a" * 40]}, context)
    assert paused["ok"] is True and paused["changed"] == 1
    resumed = tool.execute({"action": "resume", "name": "show b"}, context)
    assert resumed["ok"] is True and resumed["changed"] == 1
    assert calls == [("pause", "a" * 40), ("resume", "b" * 40)]

    no_target = tool.execute({"action": "pause"}, context)
    assert no_target["ok"] is False and "hashes 或 name" in no_target["error"]

    ambiguous = tool.execute({"action": "pause", "name": "show"}, context)
    assert ambiguous["ok"] is False and "多个" in ambiguous["error"]
    assert len(ambiguous["candidates"]) == 2
    assert calls == [("pause", "a" * 40), ("resume", "b" * 40)]


@pytest.mark.parametrize("change", [
    "none", "renamed", "shared", "layout", "layout_order", "missing_layout", "moved_during_layout",
    "foreign_path", "old_proposal",
])
def test_delete_download_creates_confirmation_then_revalidates(tmp_path: Path, change: str) -> None:
    from ab_monitor.agents.download_tools import DeleteDownloadTool

    calls: list[tuple[str, bool]] = []

    rows = [{
        "hash": "c" * 40, "name": "Show C - 01", "state": "downloading",
        "size": 1024, "save_path": "/downloads/Show C", "added_on": 789,
        "content_path": "/downloads/Show C/01.mkv",
    }]

    if change in {"layout", "layout_order", "missing_layout", "moved_during_layout"}:
        rows[0]["content_path"] = "/downloads/Show C/Collection"
        file_rows = [{"name": f"Collection/{number}.mkv", "size": 512} for number in ("01", "02")]
    else:
        file_rows = [{"name": "01.mkv", "size": 1024}]
    move_on_list = False

    class FakeQb:
        @staticmethod
        def torrents():
            return [dict(row) for row in rows]

        @staticmethod
        def torrent_files(_torrent_hash):
            if move_on_list:
                rows[0]["save_path"] = "/downloads/New place"
                rows[0]["content_path"] = "/downloads/New place/Collection"
            return [dict(row) for row in file_rows]

        @staticmethod
        def delete(torrent_hash: str, delete_files: bool) -> None:
            calls.append((torrent_hash, delete_files))

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    cache = FakeCache()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=SimpleNamespace(qb=FakeQb(), cache=cache),
        legacy=FakeLegacy(),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service,
        user_id="owner",
        run_id="run-1",
    )
    tool = DeleteDownloadTool(lambda value, limit=500: str(value or "")[:limit])

    if change == "foreign_path":
        file_rows[0]["name"] = "../Elsewhere/01.mkv"
    prepared = tool.execute({"hash": "c" * 40, "delete_files": True, "reason": "用户要求清掉"}, context)
    assert calls == []
    if change == "foreign_path":
        assert prepared["ok"] is False and "无效路径" in prepared["error"]
        return
    assert prepared["ok"] is True and prepared["pending_approval"] is True
    proposal = cache.get("agent_proposal", prepared["approval_id"], 0)
    assert proposal["delete_files"] is True and proposal["hash"] == "c" * 40
    assert "target_file_manifest" not in prepared["approval"]

    if change == "old_proposal":
        proposal.pop("target_file_manifest")
        with pytest.raises(ValueError, match="旧提案"):
            service._execute_download_delete(proposal)
        assert calls == []
        return

    if change == "renamed":
        rows[0]["content_path"] = "/downloads/Show C/01-replaced.mkv"
        with pytest.raises(ValueError, match="文件路径已变化"):
            service._execute_download_delete(proposal)
        assert calls == []
        return
    if change == "shared":
        rows.append({
            "hash": "d" * 40, "save_path": "/downloads", "content_path": "/downloads/Show C",
        })
        with pytest.raises(ValueError, match="其他任务"):
            service._execute_download_delete(proposal)
        assert calls == []
        return

    if change in {"layout", "missing_layout", "moved_during_layout"}:
        if change == "layout":
            file_rows[0]["name"] = "Collection/01-new.mkv"
        elif change == "missing_layout":
            file_rows.clear()
        else:
            move_on_list = True
        with pytest.raises(ValueError, match="保存位置" if change == "moved_during_layout" else "清单"):
            service._execute_download_delete(proposal)
        assert calls == []
        return
    if change == "layout_order":
        file_rows.reverse()

    executed = service._execute_download_delete(proposal)
    assert executed["immediate"] is True
    assert calls == [("c" * 40, True)]


def test_delete_download_rejects_ambiguous_name_and_missing_permission(tmp_path: Path) -> None:
    from ab_monitor.agents.download_tools import DeleteDownloadTool

    class FakeQb:
        @staticmethod
        def torrents():
            return [
                {"hash": "d" * 40, "name": "Show D - 01", "state": "downloading"},
                {"hash": "e" * 40, "name": "Show D - 02", "state": "downloading"},
            ]

        @staticmethod
        def delete(torrent_hash: str, delete_files: bool) -> None:
            raise AssertionError("must not delete on a rejected proposal")

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=SimpleNamespace(qb=FakeQb(), cache=FakeCache()),
        legacy=FakeLegacy(),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    tool = DeleteDownloadTool(lambda value, limit=500: str(value or "")[:limit])

    ambiguous = tool.execute(
        {"name": "show d"},
        AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
                         service=service, user_id="owner", run_id="run-1"),
    )
    assert ambiguous["ok"] is False and "多个" in ambiguous["error"]
    assert len(ambiguous["candidates"]) == 2

    denied = tool.execute(
        {"hash": "d" * 40},
        AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
                         service=service, user_id="owner", run_id="run-1",
                         permissions=frozenset({"monitor.view"})),
    )
    assert denied["ok"] is False and "download.replace" in denied["error"]


def test_delete_download_rejects_non_bool_and_changed_target_instance() -> None:
    from ab_monitor.agents.download_approvals import DownloadDeleteApprovalFlow

    class Qb:
        rows: ClassVar[list[dict[str, Any]]] = [{
            "hash": "a" * 40, "name": "Show A", "state": "downloading",
            "size": 1000, "progress": 0.5, "save_path": "/downloads/Show A", "added_on": 456,
        }]

        @classmethod
        def torrents(cls):
            return [dict(row) for row in cls.rows]

    cache = FakeCache()
    runtime = SimpleNamespace(
        downloads=SimpleNamespace(qb=Qb()),
        configuration=SimpleNamespace(
            private_payload=lambda: {"ai": {"agent_download_delete_approval_mode": "manual"}}
        ),
        cache=cache,
        research=SimpleNamespace(model=lambda: None),
    )
    service = SimpleNamespace(
        runtime=runtime,
        repository=SimpleNamespace(record_audit=lambda *_args, **_kwargs: None),
    )
    flow = DownloadDeleteApprovalFlow(
        service,
        clean_text=lambda value, limit=500: str(value or "")[:limit],
        commit=lambda callback: callback(),
    )
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        run_id="run-1",
        permissions=frozenset({"download.replace"}),
    )

    bad = flow.request(context, {"hash": "a" * 40, "delete_files": "false"})
    assert bad["ok"] is False and "true 或 false" in bad["error"]

    prepared = flow.request(context, {"hash": "a" * 40, "delete_files": False})
    assert prepared["pending_approval"] is True
    proposal = cache.get("agent_proposal", prepared["approval_id"], 0)
    Qb.rows[0]["save_path"] = "/downloads/Moved Show A"
    with pytest.raises(ValueError, match="保存位置"):
        flow.execute(proposal)


def test_delete_files_fails_closed_when_target_identity_missing() -> None:
    from ab_monitor.agents.download_approvals import DownloadDeleteApprovalFlow

    class Qb:
        rows: ClassVar[list[dict[str, Any]]] = [{
            "hash": "a" * 40, "name": "Show A", "state": "downloading",
        }]

        @classmethod
        def torrents(cls):
            return [dict(row) for row in cls.rows]

    cache = FakeCache()
    runtime = SimpleNamespace(
        downloads=SimpleNamespace(qb=Qb()),
        configuration=SimpleNamespace(
            private_payload=lambda: {"ai": {"agent_download_delete_approval_mode": "manual"}}
        ),
        cache=cache,
        research=SimpleNamespace(model=lambda: None),
    )
    service = SimpleNamespace(
        runtime=runtime,
        repository=SimpleNamespace(record_audit=lambda *_args, **_kwargs: None),
    )
    flow = DownloadDeleteApprovalFlow(
        service,
        clean_text=lambda value, limit=500: str(value or "")[:limit],
        commit=lambda callback: callback(),
    )
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        run_id="run-1",
        permissions=frozenset({"download.replace"}),
    )
    rejected = flow.request(context, {"hash": "a" * 40, "delete_files": True})
    assert rejected["ok"] is False and "文件清单" in rejected["error"]


def _delete_service(tmp_path: Path, mode: str, *, delete_error: bool = False) -> tuple[AgentService, Any]:
    calls: list[tuple[str, bool]] = []

    class FakeQb:
        @staticmethod
        def torrents():
            return [{
                "hash": "f" * 40, "name": "Show F - 01", "state": "downloading",
                "size": 2048, "progress": 0.4, "save_path": "/downloads/Show F", "added_on": 123,
                "content_path": "/downloads/Show F/01.mkv",
            }]

        @staticmethod
        def torrent_files(_torrent_hash):
            return [{"name": "01.mkv", "size": 2048}]

        @staticmethod
        def delete(torrent_hash: str, delete_files: bool) -> None:
            if delete_error:
                raise RuntimeError("qb down")
            calls.append((torrent_hash, delete_files))

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=SimpleNamespace(qb=FakeQb(), cache=FakeCache()),
                                legacy=FakeLegacy())
    runtime.configuration = SimpleNamespace(
        private_payload=lambda: {"ai": {"agent_download_delete_approval_mode": mode}}
    )
    return AgentService(runtime), calls  # type: ignore[arg-type]


def test_delete_download_ai_allow_executes_and_deny_falls_back(tmp_path: Path) -> None:
    from ab_monitor.agents.download_tools import DeleteDownloadTool

    service, calls = _delete_service(tmp_path, "ai")
    service.download_delete_approvals.review = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "verdict": "allow",
        "reason": "用户明确要求删除该任务",
    }
    context = AgentToolContext(
        runtime=service.runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service, user_id="owner", run_id="run-1", query="删除 Show F 的下载任务",
        approvals=[],
    )
    tool = DeleteDownloadTool(lambda value, limit=500: str(value or "")[:limit])
    allowed = tool.execute({"hash": "f" * 40, "delete_files": True}, context)
    assert allowed["approved"] == "ai" and allowed["ok"] is True
    assert calls == [("f" * 40, True)]
    assert not context.approvals

    service2, calls2 = _delete_service(tmp_path / "deny", "ai")
    service2.download_delete_approvals.review = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "verdict": "deny",
        "reason": "用户没有明确要求删除文件",
    }
    context2 = AgentToolContext(
        runtime=service2.runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service2, user_id="owner", run_id="run-1", query="暂停 Show F 的下载任务",
        approvals=[],
    )
    denied = tool.execute({"hash": "f" * 40, "delete_files": True}, context2)
    assert denied["pending_approval"] is True
    assert calls2 == []
    assert context2.approvals and "审批 AI 未放行" in context2.approvals[0]["approval_reason"]

    service3, calls3 = _delete_service(tmp_path / "error", "ai", delete_error=True)
    service3.download_delete_approvals.review = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "verdict": "allow",
        "reason": "用户明确要求",
    }
    context3 = AgentToolContext(
        runtime=service3.runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service3, user_id="owner", run_id="run-1", query="删除 Show F",
        approvals=[],
    )
    failed = tool.execute({"hash": "f" * 40}, context3)
    assert failed["ok"] is False and "删除执行失败" in failed["error"]
    assert calls3 == []


@pytest.mark.parametrize("delete_files", [False, True])
def test_delete_download_confirm_action_executes_and_reports(tmp_path: Path, delete_files: bool) -> None:
    service, calls = _delete_service(tmp_path, "manual")
    repository = service.repository
    thread = repository.create_agent_thread("owner", "删除下载")
    run, _ = repository.create_agent_run(thread["id"], "owner", "删除下载任务", "delete-run")
    repository.update_agent_run(run["id"], status="completed")
    context = AgentToolContext(
        runtime=service.runtime, seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service, user_id="owner", run_id=run["id"], query="删除 Show F 的下载任务",
        approvals=[],
    )
    prepared = service.request_download_delete(
        context, {"hash": "f" * 40, "reason": "用户要求", "delete_files": delete_files},
    )
    assert prepared["pending_approval"] is True and calls == []
    thread_id = repository.get_agent_run(run["id"])["thread_id"]
    repository.append_agent_message(
        thread_id, "owner", "assistant", "已准备删除，等待确认。", [], {"run_id": run["id"], "approvals": context.approvals}
    )

    confirmed = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], prepared["approval_id"])
    assert confirmed["ok"] is True and confirmed["immediate"] is True
    assert calls == [("f" * 40, delete_files)]
    messages = repository.list_agent_messages(thread_id, "owner", 10)
    label = "及已下载文件" if delete_files else "已移除任务"
    assert any(label in str(message.get("content") or "") for message in messages)


def test_torrent_download_rows_strip_magnet_trackers_for_non_admins(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    tracker_magnet = (
        "magnet:?xt=urn:btih:1234567890abcdef1234567890abcdef12345678"
        "&dn=%E8%BD%BB%E9%9F%B3%E5%B0%91%E5%A5%B3"
        "&tr=https%3A%2F%2Ftracker.example%2Fannounce%3Fpasskey%3DSECRET"
    )
    monitor.qb = SimpleNamespace(
        torrents=lambda: [
            {
                "name": "轻音少女",
                "state": "downloading",
                "progress": 0.5,
                "dlspeed": 1024 * 1024,
                "hash": "1234567890abcdef1234567890abcdef12345678",
                "magnet_uri": tracker_magnet,
            }
        ]
    )
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    user_rows = service._torrent_download_rows(is_admin=False)
    admin_rows = service._torrent_download_rows(is_admin=True)

    assert len(user_rows) == 1 and len(admin_rows) == 1
    user_magnet = user_rows[0]["magnet"]
    assert "xt=urn:btih:1234567890abcdef1234567890abcdef12345678" in user_magnet
    assert "dn=" in user_magnet
    assert "tr=" not in user_magnet
    assert "passkey" not in user_magnet
    assert admin_rows[0]["magnet"] == tracker_magnet


def test_strip_magnet_trackers_rejects_non_magnet() -> None:
    from ab_monitor.agents.state_snapshots import strip_magnet_trackers as _strip_magnet_trackers

    assert _strip_magnet_trackers("") == ""
    assert _strip_magnet_trackers("https://example.test/torrent") == ""
    assert _strip_magnet_trackers("magnet:?tr=https://a&xt=urn:btih:ab") == "magnet:?xt=urn:btih:ab"


def test_mutation_download_tools_are_high_risk() -> None:
    from ab_monitor.agents.builtin_tools import SetDownloadPriorityTool

    assert QuarkFetchDownloadTool.spec.risk == "high"
    assert SetDownloadPriorityTool.spec.risk == "high"


def test_magnet_and_torrent_info_hash_helpers() -> None:
    """试种归因的 hash 提取: 40 位十六进制与 32 位 base32 磁力、bencode 种子。"""
    import base64 as b64
    import hashlib as _hashlib

    from ab_monitor.agents.builtin_tools import _magnet_info_hash, _torrent_info_hash

    hex_hash = "a" * 40
    assert _magnet_info_hash(f"magnet:?xt=urn:btih:{hex_hash}&tr=http://t/ann") == hex_hash
    raw = bytes(range(20))
    assert _magnet_info_hash(f"magnet:?xt=urn:btih:{b64.b32encode(raw).decode('ascii')}") == raw.hex()
    assert _magnet_info_hash("magnet:?xt=urn:btih:short&dn=x") == ""
    assert _magnet_info_hash("magnet:?dn=only") == ""
    assert _magnet_info_hash("") == ""

    info_bytes = b"d6:lengthi3e4:name4:teste"
    # 顶层键 "name" 的字符串值里刻意含 "4:info" 字样(诱饵), 证明解析按
    # bencode 结构行走而不是子串搜索; 顶层还有后续键, 证明命中 info 即返回。
    payload = b"d4:name8:xx4:info" + b"4:info" + info_bytes + b"4:morei1e" + b"e"
    actual_hash = _hashlib.sha1(info_bytes).hexdigest()
    source_url = f"https://example.test/{actual_hash}.torrent"
    unrelated_url = f"https://example.test/{hex_hash}.torrent"
    assert _torrent_info_hash(payload, source_url) == actual_hash
    assert _torrent_info_hash(payload, unrelated_url) == ""
    assert _torrent_info_hash(payload, source_url, unrelated_url) == ""
    assert _torrent_info_hash(payload + b"trailing") == ""
    assert _torrent_info_hash(b"not a torrent") == ""
    assert _torrent_info_hash(b"") == ""


def test_download_best_release_never_touches_concurrent_or_preexisting_tasks(monkeypatch: Any) -> None:
    """试种归因按 infohash 精确匹配: 并发新增的其他任务与既有任务绝不能被
    误判为本次候选, 死种清理更不能连对方的任务与文件一起删掉。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)

    dead_hash = "d" * 40
    preexisting_hash = "f" * 40
    concurrent = {
        "hash": dead_hash, "name": "别人的新任务", "state": "stalledDL", "save_path": "/downloads/Other",
        "progress": 0.1, "dlspeed": 0, "num_complete": 0,
    }
    preexisting = {
        "hash": preexisting_hash, "name": "既有任务", "state": "pausedDL",
        "progress": 0.0, "dlspeed": 0, "num_complete": 0,
    }
    concurrent_added: list[bool] = []
    deleted: list[str] = []

    class FakeQb:
        @staticmethod
        def torrents():
            rows = [dict(preexisting)]
            if concurrent_added:
                rows.append(concurrent)
            return rows

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            del save_path
            concurrent_added.append(True)
            return "Ok."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            del delete_files
            deleted.append(h)

    service = SimpleNamespace(
        web_resource_search=lambda _q: [
            {"kind": "magnet", "url": f"magnet:?xt=urn:btih:{dead_hash}&dn=dead", "label": "某番 Dead Release"},
            {"kind": "magnet", "url": f"magnet:?xt=urn:btih:{preexisting_hash}&dn=pre", "label": "某番 Preexisting Release"},
        ],
        _select_sources=lambda candidates, _terms, target_season=None: list(candidates),
        fallback_magnet_candidates=lambda _q, _c: [],
    )
    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=service)
    result = DownloadBestReleaseTool(clean).execute({"query": "某番"}, ctx)
    verdicts = {row["release"]: row["verdict"] for row in result["tested"]}
    # 并发任务即使哈希相同也不能当作本次试种任务清理。
    assert deleted == []
    # 期望 hash 已在 qB 的候选判为「相同任务已存在」, 不进入试种轮询。
    assert verdicts["某番 Preexisting Release"] == "相同任务已存在"
    assert result["ok"] is False


def test_job_download_rows_includes_netdisk_and_pikpak_retrievals() -> None:
    """网盘取回(quark_netdisk_fetch/pikpak_retrieve)也是后台下载实况:
    漏掉会让 list_active_downloads 看不到取回中的任务并重复生成下载提案。"""
    now = "2026-10-01T12:00:00+09:00"
    jobs_service = build_job_service(seed={
        "qn-1": {"id": "qn-1", "type": "quark_netdisk_fetch", "status": "running", "percent": 30,
                 "title": "网盘取回：某番", "message": "", "owner_id": "owner",
                 "created_at": now, "updated_at": now},
        "pp-1": {"id": "pp-1", "type": "pikpak_retrieve", "status": "queued", "percent": 4,
                 "title": "PikPak 取回：某番剧场版", "message": "", "owner_id": "owner",
                 "created_at": now, "updated_at": now},
    })
    service = AgentService(runtime_with_jobs(
        monitor=SimpleNamespace(qb=SimpleNamespace(torrents=lambda: [])),
        repository=object(),
        jobs=jobs_service,
    ))  # type: ignore[arg-type]
    titles = [row["title"] for row in service.active_download_rows(owner_id="owner")]
    assert "网盘取回：某番" in titles
    assert "PikPak 取回：某番剧场版" in titles


def test_explicit_download_uses_llm_intent_planner(tmp_path: Path) -> None:
    """Explicit downloads no longer bypass the LLM planner."""

    class CountingToolsAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({"answer": "好，交给我。", "items": []})
            self.intent_calls = 0

        def chat_json(self, messages: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if any("条件解析器" in str(message.get("content") or "") for message in messages):
                self.intent_calls += 1
            return super().chat_json(messages, *args, **kwargs)

    class PlannerMonitor(FakeMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = CountingToolsAI()

        def ai_client(self) -> CountingToolsAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = PlannerMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "帮我下载《伪恋 第二季》",
        action_key="llm-intent-download",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    # 新契约: 旧 LLM 意图前置路由已被零 LLM 自主意图取代, 不再有条件解析器调用。
    assert monitor.model.intent_calls == 0
    assert run["mode"] == "autonomous"


def test_download_snapshot_is_cached_and_invalidatable() -> None:
    qb_calls = 0

    def torrents() -> list[dict[str, Any]]:
        nonlocal qb_calls
        qb_calls += 1
        return [
            {
                "name": "伪恋 第二季 - 01",
                "state": "downloading",
                "progress": 0.4,
                "dlspeed": 1024,
                "hash": "a" * 40,
            }
        ]

    service = AgentService(
        runtime_with_jobs(
            monitor=SimpleNamespace(qb=SimpleNamespace(torrents=torrents)),
            repository=object(),
            jobs=build_job_service(),
        )
    )  # type: ignore[arg-type]

    assert service.active_download_rows(owner_id="owner")[0]["title"] == "伪恋 第二季 - 01"
    assert service.active_download_rows(owner_id="owner")[0]["title"] == "伪恋 第二季 - 01"
    assert qb_calls == 1
    assert service.download_overview(owner_id="owner", limit=3)["qb_ok"] is True
    assert qb_calls == 1
    service.invalidate_download_cache()
    service.active_download_rows(owner_id="owner")
    assert qb_calls == 2
