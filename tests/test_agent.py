"""Agent sessions, persisted messages and background job lifecycle."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.main import create_app
from ab_monitor.repositories.models import AgentRun, WorkerLease
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
)
from agent_test_support import (
    AutonomousMonitor,
    FakeLegacy,
    FakeMonitor,
    ModelMonitor,
    _queued_external_torrent_job,
    config_for,
    runtime_with_jobs,
)
from fastapi.testclient import TestClient
from job_domain_test_support import build_job_service, legacy_job_update, read_job_rows, seed_job_store

import ab_bangumi_monitor as legacy_core


def test_agent_repository_is_owner_scoped_and_idempotent(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    thread = repository.create_agent_thread("user-one", "找轻松恋爱番")
    repository.append_agent_message(
        thread["id"],
        "user-one",
        "user",
        "想看轻松恋爱喜剧",
        payload={"kind": "conversation", "run_id": "run-one"},
    )

    first, created = repository.create_agent_run(
        thread["id"], "user-one", "想看轻松恋爱喜剧", "action-one"
    )
    repeated, repeated_created = repository.create_agent_run(
        thread["id"], "user-one", "不应重复", "action-one"
    )

    assert created is True
    assert repeated_created is False
    assert repeated["id"] == first["id"]
    assert repository.get_agent_thread(thread["id"], "user-two") is None
    assert repository.get_agent_run(first["id"], "user-two") is None
    assert repository.list_agent_runs("user-one")[0]["id"] == first["id"]
    stored_message = repository.list_agent_messages(thread["id"], "user-one")[0]
    assert stored_message["content"] == "想看轻松恋爱喜剧"
    assert stored_message["payload"] == {"kind": "conversation", "run_id": "run-one"}

    repository.delete_user_personal_state("user-one")
    assert repository.get_agent_thread(thread["id"], "user-one") is None
    assert repository.get_agent_run(first["id"], "user-one") is None


def test_hidden_agent_runs_are_excluded_from_chat_and_user_limits(tmp_path: Path) -> None:
    """自动补全的后台小寻 run: 不显示在聊天列表, 也不阻塞/消耗用户找番额度。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "自动补全：测试番剧第 2 集缺失，请寻找可用资源。",
        action_key="backfill:7:2:1",
        hidden=True,
        job_title="缺集自动补全：《测试番剧》第 2 集",
        job_message="订阅源没有这一集，已交给小寻在后台检索。",
        job_extra={"backfill": {"reason": "no_source", "stages": [{"key": "agent", "label": "小寻检索", "status": "running"}]}},
    )

    thread_id = str(queued["run"]["thread_id"])
    assert queued["job"]["title"] == "缺集自动补全：《测试番剧》第 2 集"
    assert queued["job"]["backfill"]["reason"] == "no_source"
    assert repository.get_agent_thread(thread_id, "owner") is not None
    assert repository.list_agent_threads("owner") == []
    assert repository.list_agent_runs("owner") == []
    assert repository.active_agent_run("owner") is None
    assert repository.active_agent_run("owner", hidden=True) is not None
    assert repository.agent_run_count_since("owner", 0) == 0
    messages = repository.list_agent_messages(thread_id, "owner")
    assert messages and messages[0]["payload"]["hidden"] is True

    # 后台自动检索自身串行: 上一条 hidden run 未结束时不再并发放行。
    with pytest.raises(ValueError, match="已有小寻检索任务"):
        service.enqueue(
            {"id": "owner", "username": "owner"},
            "自动补全：另一集",
            action_key="backfill:7:3:1",
            hidden=True,
        )

    # 聊天入口仍可正常创建普通会话与 run。
    visible = service.enqueue({"id": "owner", "username": "owner"}, "谢谢", action_key="chat-visible")
    assert visible["job"]["type"] == "agent_search"
    assert [row["id"] for row in repository.list_agent_threads("owner")] == [visible["run"]["thread_id"]]
    assert repository.active_agent_run("owner") is not None


def test_legacy_backfill_chat_threads_are_hidden_from_user_history(tmp_path: Path) -> None:
    """旧版补全写进小寻聊天的历史会话不再展示, 但数据本身保留。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = repository.create_agent_thread("owner", "自动补全：《旧番》第 2 集缺失，订阅字幕组还没有资源")
    repository.append_agent_message(legacy["id"], "owner", "user", "自动补全：《旧番》第 2 集缺失")
    repository.create_agent_run(legacy["id"], "owner", "自动补全：《旧番》第 2 集缺失", "legacy-backfill")
    visible = repository.create_agent_thread("owner", "普通找番")

    assert [row["id"] for row in repository.list_agent_threads("owner")] == [visible["id"]]
    assert repository.list_agent_runs("owner") == []
    assert repository.active_agent_run("owner") is None
    assert repository.agent_run_count_since("owner", 0) == 0
    # 隐藏只影响列表投影, 会话内容仍可按 id 读取(供审计/回溯)。
    assert repository.get_agent_thread(legacy["id"], "owner") is not None


def test_legacy_scrape_review_threads_are_hidden_from_user_history(tmp_path: Path) -> None:
    """旧版刮削确认调度写进聊天的会话不再展示, 也不占用户每日次数/活跃判定。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = repository.create_agent_thread(
        "owner",
        "媒体库扫描产生了 1 个待确认刮削项（匹配置信度不足），请你逐个核对处理：",
    )
    repository.append_agent_message(legacy["id"], "owner", "user", "媒体库扫描产生了 1 个待确认刮削项")
    repository.create_agent_run(legacy["id"], "owner", "媒体库扫描产生了 1 个待确认刮削项", "legacy-scrape")
    visible = repository.create_agent_thread("owner", "普通找番")

    assert [row["id"] for row in repository.list_agent_threads("owner")] == [visible["id"]]
    assert repository.list_agent_runs("owner") == []
    assert repository.active_agent_run("owner") is None
    assert repository.agent_run_count_since("owner", 0) == 0
    assert repository.get_agent_thread(legacy["id"], "owner") is not None


def test_agent_message_payload_column_is_added_to_preview_database(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE agent_messages ("
            "id VARCHAR(64) PRIMARY KEY, thread_id VARCHAR(64) NOT NULL, owner_id VARCHAR(64) NOT NULL, "
            "role VARCHAR(24) NOT NULL, content TEXT NOT NULL, citations_json TEXT NOT NULL DEFAULT '[]', "
            "created_at FLOAT NOT NULL)"
        )
    repository = StateRepository(path)
    repository.initialize()
    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_messages)")}
    assert "payload_json" in columns


def test_agent_status_query_limits_tool_loop_to_three_rounds(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "当前仍在取回。", "items": []}

    class StatusLoopAI:
        def __init__(self) -> None:
            self.rounds = 0
            self.calls = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if tools:
                self.rounds += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"status-{self.rounds}",
                            "type": "function",
                            "function": {
                                "name": "list_active_downloads",
                                "arguments": json.dumps({"scope": f"round-{self.rounds}"}),
                            },
                        }
                    ],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor(final)
    monitor.model = StatusLoopAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []

    def fake_exec(name: str, arguments: dict[str, Any], seen: dict[str, set[int]], **_kwargs: Any) -> dict[str, Any]:
        calls.append(name)
        seen["bangumi"].add(len(calls))
        return {"ok": True}

    service._agent_exec_tool = fake_exec  # type: ignore[method-assign]

    result = service._agentic_research(
        {"search_terms": [], "genres": [], "exclude": [], "local_only": False,
         "exclude_local": False, "conversation_only": False, "status_query": True,
         "research_depth": "quick", "needs_clarification": False},
        "都下好了吗",
        [],
    )

    stats = result["retrieval_stats"]
    assert result["answer"] == "当前仍在取回。"
    assert monitor.model.rounds == 3
    assert stats["model_calls"] == 4
    assert stats["stop_reason"] == "rounds"
    assert calls == ["list_active_downloads", "list_active_downloads", "list_active_downloads"]


def test_agent_plain_conversation_persists_chat_message_via_autonomous_loop(tmp_path: Path, monkeypatch: Any) -> None:
    """新契约: 普通寒暄不再走已弃用的 direct_mode 短路, 而是进入统一自主
    循环; 模型自主判断无需工具直接作答, 消息仍按 run 落盘供会话回放。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class PlainChatAI:
        def __init__(self) -> None:
            self.tool_rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.tool_rounds += 1
            return {"role": "assistant", "content": "不用谢，随时可以继续补充口味。"}

        def chat_json(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"claims_action": False, "promises_future_action": False, "reason": "普通致谢"}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = ModelMonitor()
    ai = PlainChatAI()
    monitor.model = ai
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service,
        "_research",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("旧版确定性检索不应被触发")),
    )

    queued = service.enqueue({"id": "owner", "username": "owner"}, "谢谢", action_key="chat-once")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    assert run["mode"] == "autonomous"
    assert "不用谢" in str(run["result"].get("answer") or "")
    assert ai.tool_rounds <= 1, "纯寒暄不应发生多轮工具调用"
    messages = repository.list_agent_messages(run["thread_id"], "owner")
    assert messages, "回复必须落盘供会话回放"
    assert messages[-1]["payload"]["run_id"] == run["id"]


def test_agent_message_payload_keeps_confirm_action_and_redacts_host_details() -> None:
    payload = AgentService._message_payload(
        {
            "items": [
                {
                    "key": "bangumi:1",
                    "title": "测试动画",
                    "confidence": 0.9,
                    "reason": "读取 /mnt/media/anime 并连接 10.220.1.10，token=secret-value-123",
                    "sources": ["bangumi", "mikan"],
                    "locally_available": False,
                    "citations": [{"label": "Bangumi", "url": "https://bangumi.tv/subject/1"}],
                    "action": {
                        "id": "proposal-one",
                        "type": "agent_source_discovery",
                        "label": "确定追番",
                        "source_label": "从已配置站点自动查找",
                        "state": "ready",
                    },
                }
            ],
            "steps": [
                {
                    "id": "cloud",
                    "title": "检索云端资料",
                    "detail": "请求来自 C:\\secret\\agent 并访问 10.220.1.10",
                    "status": "completed",
                }
            ],
            "retrieval_stats": {"query_terms": 1, "cloud_candidates": 1, "local_matches": 0, "recommended": 1},
        },
        "run-one",
    )

    assert payload["kind"] == "recommendation"
    assert payload["items"][0]["action"]["id"] == "proposal-one"
    rendered = str(payload)
    assert "/mnt/media" not in rendered
    assert "10.220.1.10" not in rendered
    assert "secret-value-123" not in rendered
    assert "████" in rendered


def test_agent_background_job_completes_and_persists_answer(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    # 新架构 run_job 在进入自主循环前有模型可用性门: 测试桩必须带 AI 客户端。
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    baseline = service._research({"search_terms": ["轻音少女"], "local_only": False}, "想看轻音少女")
    baseline["answer"] = "帮你整理出 1 个候选。"
    monkeypatch.setattr(
        service, "_intent",
        lambda *_args, **_kwargs: ({"conversation_only": False, "needs_clarification": False}, "fast_plan", ""),
    )
    def agentic_with_progress(*_args: Any, progress: Any = None, **_kwargs: Any) -> dict[str, Any]:
        assert progress is not None
        for stage in ("cloud", "external", "local", "rank"):
            progress(stage, f"{stage} 阶段完成")
        return baseline

    monkeypatch.setattr(service, "_agentic_research", agentic_with_progress)

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "想看轻音少女",
        action_key="complete-once",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    assert run["result"]["items"][0]["local_bangumi_id"] == 7
    assert [step["status"] for step in run["result"]["steps"]] == []
    assert monitor.jobs[queued["job"]["id"]]["status"] == "succeeded"
    messages = repository.list_agent_messages(run["thread_id"], "owner")
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert "候选" in messages[-1]["content"]
    assert messages[-1]["payload"]["kind"] == "recommendation"
    assert messages[-1]["payload"]["run_id"] == run["id"]
    assert messages[-1]["payload"]["items"][0]["local_bangumi_id"] == 7

    # A missing job is reconciled after its grace period instead of blocking forever.
    stale_thread = repository.create_agent_thread("stale-owner", "stale")
    stale_run, _ = repository.create_agent_run(stale_thread["id"], "stale-owner", "query", "stale")
    repository.update_agent_run(stale_run["id"], started_at=time.time() - 300)
    with repository.session() as db, db.begin():
        row = db.get(AgentRun, stale_run["id"])
        assert row is not None
        row.updated_at = time.time() - 300
    reconciled = service.get_run(stale_run["id"], "stale-owner")
    assert reconciled is not None
    assert reconciled["status"] == "failed"


def test_agent_message_limit_returns_most_recent_messages_in_order(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    thread = repository.create_agent_thread("owner", "long chat")
    for index in range(8):
        repository.append_agent_message(thread["id"], "owner", "user", f"message-{index}")

    messages = repository.list_agent_messages(thread["id"], "owner", limit=3)

    assert [message["content"] for message in messages] == ["message-5", "message-6", "message-7"]


def test_agent_api_persists_background_run(tmp_path: Path) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200
        response = client.post(
            "/api/v1/discover/ai-search",
            json={"content": "想看轻松恋爱喜剧", "client_action_key": "agent-api-one"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["run"]["status"] == "queued"
        assert payload["job"]["type"] == "agent_search"

        run = client.get(f"/api/v1/agent/runs/{payload['run']['id']}")
        assert run.status_code == 200
        assert run.json()["run"]["query"] == "想看轻松恋爱喜剧"
        listed = client.get("/api/v1/agent/runs")
        assert listed.status_code == 200
        assert listed.json()["runs"][0]["id"] == payload["run"]["id"]

        repeated = client.post(
            "/api/v1/discover/ai-search",
            json={"content": "不同内容也不能重复创建", "client_action_key": "agent-api-one"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["existing"] is True
        assert repeated.json()["run"]["id"] == payload["run"]["id"]


def test_run_action_job_uses_proposal_target_season(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"

    def submit_with_season(target_season: Any) -> str:
        proposal_id = f"proposal-season-{target_season}"
        monitor.cache.set(
            "agent_proposal",
            proposal_id,
            {
                "id": proposal_id,
                "owner_id": "owner",
                "type": "external_qb_download",
                "title": "测试动画",
                "target_season": target_season,
                "source": {"kind": "magnet", "url": magnet, "label": "测试动画 01 1080p CHS"},
                "state": "queued",
            },
        )
        job_id = f"job-{proposal_id}"
        seeded = read_job_rows(monitor.background_jobs)
        seeded[job_id] = {
            "id": job_id,
            "type": "agent_download",
            "status": "queued",
            "payload": {"proposal_id": proposal_id, "follow_id": ""},
        }
        seed_job_store(monitor.background_jobs, seeded)
        service.run_action_job(job_id)
        assert monitor.jobs[job_id]["status"] == "succeeded"
        return monitor.qb.added[-1][1]

    assert submit_with_season(2).endswith("/测试动画/Season 2")
    assert submit_with_season(None).endswith("/测试动画/Season 1")


def test_run_action_job_double_execution_submits_once(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "测试追番")
    run, _created = repository.create_agent_run(thread["id"], "owner", "测试追番", "double-run")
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
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(
        service,
        "_discover_sources",
        lambda _proposal, _job_id, **_kwargs: {
            "sources": [{"kind": "magnet", "url": magnet, "label": "测试动画 01 1080p CHS"}],
            "_audit": [],
        },
    )

    queued = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], proposal_id)
    job_id = queued["job"]["id"]
    service.run_action_job(job_id)
    # A second dispatch of the same job (worker restart race / duplicate poll)
    # must be rejected by the queued->running CAS instead of resubmitting.
    service.run_action_job(job_id)

    assert len(monitor.qb.added) == 1
    assert monitor.jobs[job_id]["status"] == "succeeded"


def test_run_action_job_lease_loser_never_submits_to_qb(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    proposal_id = "proposal-lease"
    monitor.cache.set(
        "agent_proposal",
        proposal_id,
        {
            "id": proposal_id,
            "owner_id": "owner",
            "type": "external_qb_download",
            "title": "测试动画",
            "source": {"kind": "magnet", "url": magnet, "label": "测试动画 01 1080p CHS"},
            "state": "queued",
        },
    )
    job_id = "job-lease-loser"
    seeded = read_job_rows(monitor.background_jobs)
    seeded[job_id] = {
        "id": job_id,
        "type": "agent_download",
        "status": "queued",
        "payload": {"proposal_id": proposal_id, "follow_id": ""},
    }
    seed_job_store(monitor.background_jobs, seeded)
    # Another process already holds the cross-process lease for this job.
    assert repository.acquire_lease(f"agent-action:{job_id}", "other-process", 300) is True

    service.run_action_job(job_id)

    assert monitor.qb.added == []
    assert monitor.jobs[job_id]["status"] == "running"


def test_run_job_progress_callback_renews_run_lease(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "想看轻音少女",
        action_key="lease-renew",
    )
    run_id = queued["run"]["id"]
    lease_key = f"agent-run:{run_id}"
    observed: dict[str, float] = {}

    def lease_expiry() -> float:
        with repository.session() as db:
            row = db.get(WorkerLease, lease_key)
            assert row is not None
            return float(row.expires_at)

    def research_with_progress(
        *_args: Any,
        progress: Any = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        assert progress is not None
        observed["before"] = lease_expiry()
        progress("cloud", "租约续期测试")
        observed["after"] = lease_expiry()
        return {"answer": "租约测试回答。", "items": [], "retrieval_stats": {"tool_calls": {}}}

    monkeypatch.setattr(service, "_intent", lambda *_args, **_kwargs: (
        {"conversation_only": False, "needs_clarification": False}, "fast_plan", ""
    ))
    monkeypatch.setattr(service, "_agentic_research", research_with_progress)

    service.run_job(queued["job"]["id"])

    run = service.get_run(run_id, "owner")
    assert run is not None
    assert run["status"] == "completed"
    assert observed["after"] > observed["before"]


def test_run_job_skips_when_status_not_queued(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    def forbid(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("非 queued 任务不应调用模型或检索")

    monkeypatch.setattr(service, "_intent", forbid)
    monkeypatch.setattr(service, "_research", forbid)
    queued = service.enqueue({"id": "owner", "username": "owner"}, "想看轻音少女", action_key="skip-not-queued")
    job_id = queued["job"]["id"]
    assert monitor.background_jobs.claim(job_id).ok

    service.run_job(job_id)

    assert monitor.jobs[job_id]["status"] == "running"
    run = repository.get_agent_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "queued"


def test_agent_run_error_is_sanitized(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    leaky_detail = (
        'AI HTTP 502: upstream body {"api_key": "sk-secret-123", '
        '"path": "/opt/ab-bangumi-monitor/state.db"}'
    )

    def raise_leaky(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(leaky_detail)

    # 新契约: run_job 不再走旧 _intent 前置路由; 泄漏注入到自主循环入口。
    monkeypatch.setattr(service, "_agentic_research", raise_leaky)
    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "想看轻松恋爱番",
        action_key="error-sanitize",
    )

    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_AUTH"
    assert "错误码 AGENT_AI_AUTH" in run["error"]
    assert "sk-secret-123" not in run["error"]
    assert "/opt/ab-bangumi-monitor" not in run["error"]
    assert "upstream body" not in run["error"]
    job = monitor.jobs[queued["job"]["id"]]
    assert job["status"] == "failed"
    assert job["error_code"] == "AGENT_AI_AUTH"
    assert "sk-secret-123" not in str(job.get("error"))


def test_external_follow_reuses_work_identity_across_agent_answers(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    first, first_created = repository.ensure_agent_external_follow(
        "owner",
        "proposal-one",
        "约会大作战 第二季",
        "Date A Live II",
        76325,
    )
    repeated, repeated_created = repository.ensure_agent_external_follow(
        "owner",
        "proposal-from-another-conversation",
        "约会大作战 第二季",
        "Date A Live II",
        76325,
    )

    assert first_created is True
    assert repeated_created is False
    assert repeated["id"] == first["id"]


def test_agent_run_context_partial_result_carries_stream_answer() -> None:
    from ab_monitor.agents.context import AgentRunContext

    context = AgentRunContext(
        runtime=runtime_with_jobs(monitor=SimpleNamespace(_background_job_cancel_requested=lambda _job: False)),
        repository=SimpleNamespace(acquire_lease=lambda *_args, **_kwargs: True),
        run_id="run-1", job_id="job-1", lease_owner="test", token="unused-by-render",
        steps=[],
    )
    context.stream_answer = "正在输出的回答前缀"
    payload = context.partial_result(mode="json_plan", warning="")
    assert payload["stream_answer"] == "正在输出的回答前缀"
    assert payload["partial"] is True


def test_agent_latest_run_is_owner_scoped(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    thread = repository.create_agent_thread("owner", "旧会话")
    run, _ = repository.create_agent_run(thread["id"], "owner", "追问", "latest")
    assert repository.latest_agent_run(thread["id"], "other") is None
    latest = repository.latest_agent_run(thread["id"], "owner")
    assert latest is not None and latest["id"] == run["id"]


def test_agent_history_redacts_old_private_logs_without_rewriting_storage(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy()))  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "旧会话")
    log = [{"kind": "think", "text": "PRIVATE_REASONING"}, {"kind": "tool", "text": "已检索作品资料"}]
    repository.append_agent_message(thread["id"], "owner", "assistant", "公开回答", payload={"log": log})
    run, _ = repository.create_agent_run(thread["id"], "owner", "测试", "old-history")
    repository.update_agent_run(run["id"], status="completed", result={"answer": "公开回答", "log": log})
    payload = service.thread_payload(thread["id"], "owner")
    assert payload["latest_run"]["id"] == run["id"]
    assert "PRIVATE_REASONING" not in json.dumps(payload)
    assert "PRIVATE_REASONING" not in json.dumps(service.list_runs("owner"))
    assert "PRIVATE_REASONING" not in json.dumps(service.get_run(run["id"], "owner"))
    assert repository.list_agent_messages(thread["id"], "owner")[0]["payload"]["log"] == log


def test_control_job_cancels_and_deletes_owned_task() -> None:
    from ab_monitor.agents.control_tools import ControlJobTool
    from ab_monitor.jobs import JobActor, JobSubmission
    from job_domain_test_support import build_job_service

    jobs = build_job_service()
    job = jobs.submit(JobSubmission("media_scan", "待取消任务", JobActor("owner"))).job
    runtime = runtime_with_jobs(jobs=jobs, monitor=SimpleNamespace(), legacy=FakeLegacy())
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
    )
    tool = ControlJobTool(lambda value, limit=500: str(value or "")[:limit])

    canceled = tool.execute({"job_id": job["id"], "action": "cancel"}, context)
    assert canceled["ok"] is True and canceled["status"] == "canceled"

    deleted = tool.execute({"job_id": job["id"], "action": "delete"}, context)
    assert deleted["ok"] is True and deleted["deleted"] is True


def test_follow_anime_uses_subscription_capability() -> None:
    from ab_monitor.agents.control_tools import FollowAnimeTool

    calls: list[tuple[dict[str, Any], dict[str, Any]]] = []

    class FakeSubscriptions:
        @staticmethod
        def user_follow_payload(payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
            calls.append((payload, user))
            return {
                "ok": True,
                "followed": bool(payload.get("follow")),
                "item": {"title": "某番"},
                "user_follow": {"count": 1},
            }

    runtime = runtime_with_jobs(monitor=SimpleNamespace(), legacy=FakeLegacy())
    runtime.subscriptions = FakeSubscriptions()
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
    )
    tool = FollowAnimeTool(lambda value, limit=500: str(value or "")[:limit])

    followed = tool.execute({"bangumi_id": 7, "action": "follow"}, context)
    assert followed["ok"] is True and followed["followed"] is True
    unfollowed = tool.execute({"bangumi_id": 7, "action": "unfollow"}, context)
    assert unfollowed["ok"] is True and unfollowed["followed"] is False
    assert calls[0][0] == {"bangumi_id": 7, "follow": True}
    assert calls[1][0] == {"bangumi_id": 7, "follow": False}
    assert calls[0][1] == {"id": "owner"}


def test_message_payload_records_actual_model_used() -> None:
    result = {"items": [], "steps": [], "log": []}
    payload = AgentService._message_payload(result, "run", model_used="deepseek-flash")
    assert payload["model_used"] == "deepseek-flash"
    assert AgentService._message_payload(result, "run")["model_used"] is None


def test_current_model_used_reads_legacy_trace() -> None:
    import ab_bangumi_monitor as legacy_core

    repository = None
    service = AgentService(runtime_with_jobs(
        repository=repository,
        monitor=SimpleNamespace(),
        legacy=legacy_core,
    ))  # type: ignore[arg-type]
    legacy_core._record_model_trace("")
    assert service._current_model_used() == ""
    legacy_core._record_model_trace("deepseek-flash")
    assert service._current_model_used() == "deepseek-flash"
    legacy_core._record_model_trace("")

    # 无 legacy 属性的运行环境(旧测试桩)安全降级为空。
    bare = AgentService(runtime_with_jobs(monitor=SimpleNamespace(), repository=object(), jobs=build_job_service()))  # type: ignore[arg-type]
    assert bare._current_model_used() == ""


EXTERNAL_TORRENT_BYTES = b"d4:infod6:lengthi1e4:name8:Show.mkvee"


def test_action_job_refuses_duplicate_download_for_same_work(tmp_path: Path, monkeypatch: Any) -> None:
    """同一作品在 qB 已有任务时, 拒绝提交新的外部下载(防同一番剧多份任务)。"""

    def valid_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", EXTERNAL_TORRENT_BYTES

    service, monitor, job_id, _pid = _queued_external_torrent_job(monkeypatch, tmp_path, valid_fetch)
    monitor.qb = SimpleNamespace(
        added=list(monitor.qb.added),
        add_url=monitor.qb.add_url,
        add_torrent_bytes=monitor.qb.add_torrent_bytes,
        torrents=lambda: [
            {"name": "【测试字幕组】测试动画 合集 [720P]", "state": "pausedDL", "progress": 0.0},
            {"name": "Re Zero S04E01", "state": "uploading", "progress": 1.0},
        ],
    )
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    assert job["status"] == "failed"
    assert "同一作品已存在" in str(job.get("error"))
    assert monitor.qb.added == []


def test_action_job_allows_submission_when_no_same_work_tasks(tmp_path: Path, monkeypatch: Any) -> None:
    def valid_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", EXTERNAL_TORRENT_BYTES

    service, monitor, job_id, _pid = _queued_external_torrent_job(monkeypatch, tmp_path, valid_fetch)
    monitor.qb = SimpleNamespace(
        added=list(monitor.qb.added),
        add_url=monitor.qb.add_url,
        add_torrent_bytes=monitor.qb.add_torrent_bytes,
        torrents=lambda: [{"name": "Re Zero S04E01", "state": "uploading", "progress": 1.0}],
    )
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    assert job["status"] == "succeeded"
    assert len(monitor.qb.added) == 1
    # 提交结果必须写回当前会话(小寻消息), 而不是只躺在任务列表里。
    threads = service.repository.list_agent_threads("owner")
    messages = service.repository.list_agent_messages(threads[0]["id"], "owner")
    assert messages[-1]["role"] == "assistant"
    assert "安全提交到 qB" in messages[-1]["content"]


def test_action_job_rejects_invalid_torrent_before_submission(tmp_path: Path, monkeypatch: Any) -> None:
    def invalid_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", b"<html>error</html>"

    service, monitor, job_id, _pid = _queued_external_torrent_job(monkeypatch, tmp_path, invalid_fetch)
    service.run_action_job(job_id)
    assert monitor.jobs[job_id]["status"] == "failed"
    assert "种子文件无效" in str(monitor.jobs[job_id].get("error"))
    assert monitor.qb.added == []


def test_action_job_retries_transient_fetch_failure(tmp_path: Path, monkeypatch: Any) -> None:
    import urllib.error

    calls: list[int] = []

    def flaky_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError("<urlopen error timed out>")
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", EXTERNAL_TORRENT_BYTES

    service, monitor, job_id, _proposal_id = _queued_external_torrent_job(monkeypatch, tmp_path, flaky_fetch)
    monkeypatch.setattr("ab_monitor.services.agent.time.sleep", lambda _s: None)
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    assert job["status"] == "succeeded"
    assert len(calls) == 2
    assert monitor.qb.added == [("1.torrent", "/downloads/【测试字幕组】测试动画 合集/Season 1", len(EXTERNAL_TORRENT_BYTES))]


def _seed_follow_history(
    service: AgentService,
    monitor: FakeMonitor,
    job_id: str,
    proposal_id: str,
    history_url: str = "https://acg.test/t/1.torrent",
) -> str:
    """给已确认的下载任务挂上带提交历史的 follow, 模拟跟进周期复查。"""
    follow, _created = service.repository.ensure_agent_external_follow("owner", proposal_id, "测试动画")
    source_key = service._source_identity({"url": history_url})
    service.repository.update_agent_external_follow(
        follow["id"],
        submitted_sources=[{"key": source_key, "episode": "", "submitted_at": time.time()}],
    )
    job = monitor.background_jobs.get(job_id) or {}
    payload = dict(job.get("payload") or {})
    payload["follow_id"] = follow["id"]
    seeded = read_job_rows(monitor.background_jobs)
    seeded[job_id] = {**job, "payload": payload, "status": "queued", "completed_at": None}
    seed_job_store(monitor.background_jobs, seeded)
    return follow["id"]


def _thread_messages(service: AgentService) -> list[dict[str, Any]]:
    threads = service.repository.list_agent_threads("owner")
    return service.repository.list_agent_messages(threads[0]["id"], "owner")


def test_action_job_zero_new_reports_honestly_to_thread(tmp_path: Path, monkeypatch: Any) -> None:
    """单次检查语义: 用户提交的任务零新增时, 会话如实告知「没有需要新增的资源」。"""

    def valid_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", EXTERNAL_TORRENT_BYTES

    service, monitor, job_id, proposal_id = _queued_external_torrent_job(monkeypatch, tmp_path, valid_fetch)
    service.run_action_job(job_id)
    assert monitor.jobs[job_id]["status"] == "succeeded"
    # 首次提交: 会话里有提交成功的如实汇报。
    messages_after_first = _thread_messages(service)
    assert "安全提交到 qB" in messages_after_first[-1]["content"]

    _seed_follow_history(service, monitor, job_id, proposal_id)
    legacy_job_update(monitor.background_jobs, job_id, {"status": "queued"})
    service.run_action_job(job_id)

    job = monitor.jobs[job_id]
    assert job["status"] == "succeeded"
    assert "没有需要新增的资源" in str(job.get("message"))
    # 用户再次提交的检查: 结果如实进会话(不再有后台复查, 不存在刷屏问题)。
    messages = _thread_messages(service)
    assert len(messages) == len(messages_after_first) + 1
    assert "没有需要新增的资源" in messages[-1]["content"]


def test_action_job_follow_recheck_failure_stays_quiet_in_thread(tmp_path: Path, monkeypatch: Any) -> None:
    """带提交历史的跟进复查失败: 错误进任务卡与 follow 记录, 不向会话广播。"""
    import urllib.error

    def valid_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", b"torrent-bytes"

    service, monitor, job_id, proposal_id = _queued_external_torrent_job(monkeypatch, tmp_path, valid_fetch)
    service.run_action_job(job_id)
    messages_after_first = _thread_messages(service)

    # 历史里是另一条来源: 本轮提案来源是「新资源」, 提交失败走失败路径。
    _seed_follow_history(service, monitor, job_id, proposal_id, history_url="https://acg.test/t/old.torrent")

    def dead_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        raise urllib.error.URLError("<urlopen error timed out>")

    monkeypatch.setattr("ab_monitor.services.agent._fetch_public_bytes", dead_fetch)
    service.run_action_job(job_id)

    job = monitor.jobs[job_id]
    assert job["status"] == "failed"
    assert "timed out" in str(job.get("error"))
    follow = service.repository.get_agent_external_follow(
        str((monitor.jobs[job_id].get("payload") or {}).get("follow_id") or "")
    )
    assert follow is not None and follow.get("error")
    # 用户提交的任务失败: 如实进会话。
    messages = _thread_messages(service)
    assert len(messages) == len(messages_after_first) + 1
    assert "下载提交失败" in messages[-1]["content"]


def test_action_job_failure_records_real_cause_not_generic_notice(tmp_path: Path, monkeypatch: Any) -> None:
    import urllib.error

    def dead_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        raise urllib.error.URLError("<urlopen error timed out>")

    service, monitor, job_id, _proposal_id = _queued_external_torrent_job(monkeypatch, tmp_path, dead_fetch)
    monkeypatch.setattr("ab_monitor.services.agent.time.sleep", lambda _s: None)
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    assert job["status"] == "failed"
    assert "URLError" in str(job.get("error"))
    assert "timed out" in str(job.get("error"))
    assert "内部服务暂时不可用" not in str(job.get("error"))


def test_agent_run_list_slims_completed_results(tmp_path: Path) -> None:
    """list_runs 是 5s 轮询接口, 只给进行中的 run 携带 result: 完成态置空对象
    维持响应形状(移动端 AgentRun.result 可空有默认), 完整内容仍走 GET /runs/{id}
    与 thread 消息。此前 100 条数十 KB 级的 result 轮询挤占同源连接, 历史列表
    因此加载缓慢。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy()))  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "会话")
    done, _ = repository.create_agent_run(thread["id"], "owner", "已完成", "done-key")
    repository.update_agent_run(
        done["id"], status="completed",
        result={"answer": "好了", "log": [{"kind": "think", "text": "很长的检索日志" * 50}]},
    )
    active, _ = repository.create_agent_run(thread["id"], "owner", "进行中", "active-key")
    repository.update_agent_run(active["id"], status="researching", result={"log": [{"kind": "tool", "text": "检索中"}]})
    runs = {run["id"]: run for run in service.list_runs("owner")}
    assert runs[done["id"]]["result"] == {}
    assert runs[active["id"]]["result"]["log"][0]["text"] == "检索中"
    single = service.get_run(done["id"], "owner")
    assert single is not None and single["result"]["answer"] == "好了"


def test_streaming_answer_renews_run_lease(tmp_path: Path, monkeypatch: Any) -> None:
    """流式输出期间必须顺带续租 agent-run: 思考型模型的长流可超过 5min
    租约 TTL, 此前只在阶段切换续租, 流结束后的下一次续租直接 ExecutionLost
    丢整轮。零工具轮次(只有最终流式回答)的 run 除初始获取外必须出现续租。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    real_acquire = repository.acquire_lease
    agent_lease_calls: list[str] = []

    def counting_acquire(name: str, owner: str, ttl_seconds: float) -> bool:
        if str(name).startswith("agent-run:"):
            agent_lease_calls.append(str(name))
        return real_acquire(name, owner, ttl_seconds)

    repository.acquire_lease = counting_acquire  # type: ignore[method-assign]

    full_json = json.dumps({"answer": "直接回答，不调用工具。", "items": []}, ensure_ascii=False)

    class StreamOnlyAI:
        def available(self) -> bool:
            return True

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"search_terms": ["随便"], "response_mode": "creative", "conversation_only": False, "needs_clarification": False}

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            del messages, tools
            return {"role": "assistant", "content": full_json}

        def chat_tools_stream(
            self, messages: Any, tools: Any, *_args: Any,
            max_tokens: int = 1_400, enable_thinking: bool = False, on_delta: Any = None,
        ) -> dict[str, Any]:
            del messages, tools, max_tokens, enable_thinking
            accumulated = ""
            for size in (12, len(full_json)):
                accumulated = full_json[:size]
                if on_delta:
                    on_delta(accumulated)
                time.sleep(0.6)  # 跨过 0.5s 节流窗口, 让每次增量都触发持久化分支。
            return {"role": "assistant", "content": accumulated}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    class StreamOnlyMonitor(FakeMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = StreamOnlyAI()

        def ai_client(self) -> StreamOnlyAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=StreamOnlyMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service,
        "_intent",
        lambda *_args, **_kwargs: ({"search_terms": ["随便"], "response_mode": "creative", "conversation_only": False, "needs_clarification": False, "research_depth": "quick"}, "json_plan", ""),
    )
    queued = service.enqueue({"id": "owner", "username": "owner"}, "随便说点什么", action_key="stream-lease")
    service.run_job(queued["job"]["id"])
    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    # 初始获取 + 流式期间的至少一次续租。
    assert len(agent_lease_calls) >= 2


def test_backfill_agent_retries_reuse_one_durable_task_card(tmp_path: Path) -> None:
    """缺集自动补全每 6 小时重试一次小寻检索: 同一集只保留一张任务卡。

    生产 2026-12-05 边缘行者2: 8 个缺集, 每 6 小时各检索一次, 每次重试都新建
    一张 agent_search 卡, AI 超时后留下成排失败卡。重试必须复用该集最新的
    终态卡(与 agent_download 周期检查同一机制), 不同集仍各用一张卡。
    """
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    service = AgentService(runtime)  # type: ignore[arg-type]

    def enqueue_episode(episode: str, bucket: int) -> dict[str, Any]:
        return service.enqueue(
            {"id": "owner", "username": "owner"},
            f"自动补全：测试番剧第 {episode} 集缺失，请寻找可用资源。",
            action_key=f"backfill:7:{episode}:{bucket}",
            hidden=True,
            job_title=f"缺集自动补全：《测试番剧》第 {episode} 集",
            job_message="订阅源没有这一集，已交给小寻在后台检索。",
            job_extra={
                "backfill": {"bangumi_id": 7, "episode": episode,
                             "stages": [{"key": "agent", "label": "小寻检索", "status": "running"}]},
                "mikan_bangumi_id": 7,
            },
        )

    def fail_card(job_id: str) -> None:
        from datetime import UTC, datetime, timedelta

        failed_at = (datetime.now(UTC) - timedelta(hours=6)).isoformat()
        rows = read_job_rows(monitor.background_jobs)
        rows[job_id].update({
            "status": "failed",
            "percent": 100,
            "error": "错误码 AGENT_AI_TIMEOUT：AI 服务响应超时，本次请求未执行。请稍后重试。",
            "completed_at": failed_at,
            "updated_at": failed_at,
        })
        seed_job_store(monitor.background_jobs, rows)

    first = enqueue_episode("2", 1)
    first_id = str(first["job"]["id"])
    fail_card(first_id)

    other = enqueue_episode("3", 1)
    other_id = str(other["job"]["id"])
    assert other_id != first_id
    fail_card(other_id)

    retry = enqueue_episode("2", 2)
    assert retry["job"]["id"] == first_id
    assert retry["job"]["status"] == "queued"
    assert retry["job"]["error"] in (None, "")
    assert retry["run"]["job_id"] == first_id

    rows = read_job_rows(monitor.background_jobs)
    cards = [row for row in rows.values() if row.get("type") == "agent_search"]
    assert len(cards) == 2
    reused = rows[first_id]
    assert reused["action_key"] == "agent:backfill:7:2:2"
    assert reused["payload"]["run_id"] == retry["run"]["id"]
    assert reused["backfill"]["episode"] == "2"
