"""任务列表「查看 AI 过程」追踪视图的回归测试。

覆盖: agent_download 任务携带 run_id、trace 组装(思维链保留/脱敏/属主门禁/
提案 source_audit)、HTTP 端点、自主循环的 think 事件留痕。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ab_monitor.main import create_app
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService, _redact_trace_text
from ab_monitor.services.agent_trace import build_agent_job_trace
from agent_test_support import (  # 复用 agent 测试基建
    FakeCache,
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    config_for,
    runtime_with_jobs,
)
from fastapi.testclient import TestClient
from job_domain_test_support import read_job_rows


def _make_run(repository: Any, *, owner: str = "owner") -> dict[str, Any]:
    thread = repository.create_agent_thread(owner, "找番会话")
    run, _created = repository.create_agent_run(thread["id"], owner, "想看某番", "trace-key")
    repository.update_agent_run(
        run["id"],
        status="completed",
        completed_at=1.0,
        result={
            "answer": "已为你提交下载。",
            "log": [
                {"kind": "think", "text": "先搜索 /opt/secret 路径下的资料"},
                {"kind": "tool", "text": "第 1 轮 · 检索作品资料：某番"},
                {"kind": "info", "text": "已为 1 个候选准备需你确认的操作。"},
            ],
            "steps": [{"id": "understand", "title": "理解你的需求", "detail": "已合并条件。", "status": "completed"}],
            "retrieval_stats": {"query_terms": 1, "cloud_candidates": 3, "local_matches": 0, "recommended": 1,
                               "tool_calls": {"search_bangumi": 2, "search_mikan": 1}},
            "intent": {"search_terms": ["某番"]},
        },
    )
    return repository.get_agent_run(run["id"])


def test_agent_download_job_carries_run_id_and_trace_resolves_run(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    run = _make_run(repository)
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    proposal = {
        "id": "proposal-trace-1",
        "owner_id": "owner",
        "run_id": run["id"],
        "type": "external_qb_download",
        "title": "某番",
        "source": {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40},
        "state": "ready",
        "source_audit": [
            {"source": "bangumi.moe", "status": "selected", "candidates": 3, "detail": "已按标题、清晰度筛选。"},
        ],
    }
    cache = FakeCache()
    cache.set("agent_proposal", proposal["id"], proposal)
    queued = service._enqueue_external_download(proposal, {"id": "owner", "username": "owner"})
    assert queued["ok"] is True

    jobs = read_job_rows(runtime.monitor.background_jobs)
    job_row = next(row for row in jobs.values() if row.get("type") == "agent_download")
    payload = job_row.get("payload") if isinstance(job_row.get("payload"), dict) else {}
    assert payload.get("run_id") == run["id"]
    assert payload.get("proposal_id") == proposal["id"]

    trace = build_agent_job_trace(
        job_row,
        repository=repository,
        cache=cache,
        viewer_id="owner",
        viewer_is_admin=False,
        redact=_redact_trace_text,
    )
    assert trace["job"]["type"] == "agent_download"
    assert trace["run"] is not None
    # 思维链保留(kind=think), 且文本按追踪口径脱敏(服务器路径遮蔽)。
    kinds = [entry["kind"] for entry in trace["run"]["log"]]
    assert "think" in kinds
    think_entry = next(entry for entry in trace["run"]["log"] if entry["kind"] == "think")
    assert "/opt/secret" not in think_entry["text"] and "████" in think_entry["text"]
    assert trace["run"]["retrieval_stats"]["tool_calls"] == {"search_bangumi": 2, "search_mikan": 1}
    assert trace["run"]["steps"][0]["id"] == "understand"
    assert trace["proposal"] is not None
    assert trace["proposal"]["source_audit"][0]["source"] == "bangumi.moe"


def test_agent_trace_rejects_foreign_viewer_but_allows_admin(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    run = _make_run(repository)
    jobs = {"ag-1": {
        "id": "ag-1", "type": "agent_download", "status": "running", "percent": 40,
        "title": "Agent 下载：某番", "message": "", "owner_id": "owner",
        "created_at": "2026-10-11T00:00:00", "updated_at": "2026-10-11T00:00:00",
        "payload": {"proposal_id": "p-1", "run_id": run["id"]},
    }}
    cache = FakeCache()

    kwargs = {"repository": repository, "cache": cache, "redact": _redact_trace_text}
    with_trace = build_agent_job_trace(jobs["ag-1"], viewer_id="owner", viewer_is_admin=False, **kwargs)
    assert with_trace["run"]["run_id"] == run["id"]

    try:
        build_agent_job_trace(jobs["ag-1"], viewer_id="someone-else", viewer_is_admin=False, **kwargs)
        raise AssertionError("foreign viewer must be rejected")
    except ValueError:
        pass

    admin_trace = build_agent_job_trace(jobs["ag-1"], viewer_id="someone-else", viewer_is_admin=True, **kwargs)
    assert admin_trace["run"]["run_id"] == run["id"]

    # run 不存在(过期清理)时如实返回 run=None, 任务自身信息仍可见。
    jobs["ag-2"] = {**jobs["ag-1"], "id": "ag-2", "payload": {"proposal_id": "", "run_id": "missing"}}
    orphan = build_agent_job_trace(jobs["ag-2"], viewer_id="owner", viewer_is_admin=False, **kwargs)
    assert orphan["run"] is None and orphan["job"]["id"] == "ag-2"


def test_agent_trace_endpoint_end_to_end(tmp_path: Path) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        setup = client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"})
        assert setup.status_code == 200
        search = client.post(
            "/api/v1/discover/ai-search",
            json={"content": "想看轻松恋爱喜剧", "client_action_key": "trace-e2e"},
        )
        assert search.status_code == 200
        job_id = search.json()["job"]["id"]

        response = client.get(f"/api/v1/jobs/{job_id}/agent-trace")
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["job"]["type"] == "agent_search"
        assert payload["run"] is not None
        assert payload["run"]["query"] == "想看轻松恋爱喜剧"
        # run 尚未执行: 无日志但有 intent/steps 空结构, 前端可安全渲染。
        assert payload["run"]["log"] == []

        missing = client.get("/api/v1/jobs/does-not-exist/agent-trace")
        assert missing.status_code == 404


def test_agentic_loop_records_think_events(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    full_json = json.dumps({"answer": "推荐完成。", "items": []}, ensure_ascii=False)

    class ThinkingToolsAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({"answer": "推荐完成。", "items": []})

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                return {
                    "role": "assistant",
                    "content": "我先搜一下这部作品。",
                    "reasoning_content": "用户点名一部作品，先检索 Bangumi 再核对字幕组资源。",
                    "tool_calls": [
                        {"id": "call-1", "type": "function",
                         "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱喜剧"})}},
                    ],
                }
            return {"role": "assistant", "content": full_json}

    class ThinkingMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = ThinkingToolsAI()

        def ai_client(self) -> ThinkingToolsAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=ThinkingMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    queued = service.enqueue({"id": "owner", "username": "owner"}, "推荐搞笑的恋爱喜剧", action_key="think-trace")
    service.run_job(queued["job"]["id"])

    raw_run = repository.get_agent_run(queued["run"]["id"])
    log = (raw_run.get("result") or {}).get("log") or []
    think_entries = [entry for entry in log if entry.get("kind") == "think"]
    assert think_entries, "autonomous loop must record think events"
    assert any("第 1 轮" in entry["text"] for entry in think_entries)
    # 原始 run 保留 think; 公开聊天视图(get_run)仍过滤它。
    public_run = service.get_run(queued["run"]["id"], "owner")
    public_kinds = {entry["kind"] for entry in (public_run or {}).get("result", {}).get("log") or []}
    assert "think" not in public_kinds
