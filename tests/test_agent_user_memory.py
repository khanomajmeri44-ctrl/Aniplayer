from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.memory import MAX_USER_MEMORIES, UserMemoryStore
from ab_monitor.agents.memory_tools import ManageUserMemoryTool, SearchUserSessionsTool
from ab_monitor.api.agent_memory import build_agent_memory_router
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService, _redact_sensitive_text
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _make_store(tmp_path: Path) -> tuple[StateRepository, UserMemoryStore]:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    store = UserMemoryStore(lambda: repo, redact=_redact_sensitive_text)
    return repo, store


def _make_runtime_and_service(tmp_path: Path, monitor: Any = None) -> tuple[Any, AgentService]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    return runtime, service


def test_user_memory_store_strict_isolation_dedup_redaction_and_capacity(tmp_path: Path) -> None:
    repo, store = _make_store(tmp_path)

    # User A saves memories, including sensitive info that must be redacted.
    saved_a1 = store.save_memory("user-a", "偏好简体中文字幕，1080p 以上优先", category="preference")
    assert saved_a1 is not None
    saved_a2 = store.save_memory(
        "user-a",
        "内网地址 10.220.1.9 和路径 /opt/secret/state.db 不该出现，喜欢治愈日常番",
        category="taste",
    )
    assert saved_a2 is not None
    assert "10.220.1.9" not in saved_a2["content"]
    assert "/opt/secret/state.db" not in saved_a2["content"]
    assert "治愈日常番" in saved_a2["content"]

    # Near-duplicate updates in-place instead of duplicating.
    before_count = len(store.list_memories("user-a"))
    updated = store.save_memory("user-a", "偏好简体中文字幕，1080p 以上优先", category="preference", pinned=True)
    assert updated is not None
    assert updated["id"] == saved_a1["id"]
    assert updated["pinned"] is True
    assert len(store.list_memories("user-a")) == before_count

    # User B has completely isolated storage and cannot see or delete User A's entries.
    assert store.list_memories("user-b") == []
    assert store.delete_memory("user-b", memory_id=saved_a1["id"]) == 0
    assert len(store.list_memories("user-a")) == before_count

    store.save_memory("user-b", "偏爱硬核机战与剧场版", category="taste")
    block_a = store.build_prompt_block("user-a", query="推荐治愈番")
    block_b = store.build_prompt_block("user-b", query="推荐治愈番")
    assert "治愈日常番" in block_a
    assert "硬核机战" not in block_a
    assert "硬核机战" in block_b
    assert "治愈日常番" not in block_b

    # Keyword deletion removes only matching entry for the owner.
    removed = store.delete_memory("user-a", query="治愈日常")
    assert removed == 1
    remaining_a = store.list_memories("user-a")
    assert len(remaining_a) == 1
    assert remaining_a[0]["id"] == saved_a1["id"]

    # Capacity cap keeps newest/pinned items bounded to MAX_USER_MEMORIES.
    for idx in range(MAX_USER_MEMORIES + 10):
        store.save_memory("user-cap", f"anime{idx}watch token{idx * 7}x series{idx * 13}z", category="goal")
    assert len(store.list_memories("user-cap")) == MAX_USER_MEMORIES

    # Clear removes only target owner's memories.
    store.clear_memories("user-cap")
    assert store.list_memories("user-cap") == []
    assert len(store.list_memories("user-b")) == 1
    repo.engine.dispose()


def test_user_memory_tools_manage_and_search_sessions(tmp_path: Path) -> None:
    runtime, service = _make_runtime_and_service(tmp_path)

    # Seed two threads for user-1 and one thread for user-2.
    t1 = runtime.repository.create_agent_thread("user-1", "芙莉莲字幕组对比")
    runtime.repository.append_agent_message(t1["id"], "user-1", "user", "帮我比较葬送的芙莉莲的简体字幕组")
    runtime.repository.append_agent_message(
        t1["id"], "user-1", "assistant", "已对比 LoliHouse 与 桜都字幕组，推荐简中 1080p"
    )

    t2 = runtime.repository.create_agent_thread("user-1", "当前新对话")
    runtime.repository.append_agent_message(t2["id"], "user-1", "user", "我之前对比过什么番？")

    t_other = runtime.repository.create_agent_thread("user-2", "用户二的秘密会话")
    runtime.repository.append_agent_message(t_other["id"], "user-2", "user", "芙莉莲和用户二私有讨论")
    runtime.repository.append_agent_message(t_other["id"], "user-2", "assistant", "用户二专属结论")

    ctx_u1 = AgentToolContext(
        runtime=runtime,
        seen={},
        service=service,
        user_id="user-1",
        thread_id=t2["id"],
        permissions=frozenset({"agent.use"}),
    )
    ctx_anon = AgentToolContext(
        runtime=runtime,
        seen={},
        service=service,
        user_id="",
        thread_id=t2["id"],
        permissions=frozenset({"agent.use"}),
    )

    clean = lambda v, lim: " ".join(str(v or "").split()).strip()[:lim]  # noqa: E731
    mem_tool = ManageUserMemoryTool(clean)
    # Anonymous user rejected.
    assert mem_tool.execute({"action": "save", "content": "匿名偏好"}, ctx_anon)["ok"] is False

    # Save -> list -> delete via tool.
    res_save = mem_tool.execute({"action": "save", "category": "preference", "content": "周末偏爱轻松搞笑番"}, ctx_u1)
    assert res_save["ok"] is True
    mem_id = res_save["entry"]["id"]

    res_list = mem_tool.execute({"action": "list"}, ctx_u1)
    assert res_list["ok"] is True
    assert any(item["id"] == mem_id for item in res_list["entries"])

    res_del = mem_tool.execute({"action": "delete", "memory_id": mem_id}, ctx_u1)
    assert res_del["ok"] is True
    assert res_del["removed"] == 1

    # Search user sessions: finds t1 for user-1, excludes current thread t2 and NEVER returns user-2's thread.
    search_tool = SearchUserSessionsTool(clean)
    found = search_tool.execute({"query": "芙莉莲", "limit": 5}, ctx_u1)
    assert found["ok"] is True
    thread_ids = [item["thread_id"] for item in found["sessions"]]
    assert t1["id"] in thread_ids
    assert t2["id"] not in thread_ids
    assert t_other["id"] not in thread_ids


def test_agent_memory_api_router_isolation_and_crud(tmp_path: Path) -> None:
    _runtime, service = _make_runtime_and_service(tmp_path)
    active_user: dict[str, Any] = {"id": "u-alice", "username": "alice", "is_admin": False}

    app = FastAPI()
    app.include_router(build_agent_memory_router(lambda: service, lambda: active_user))
    client = TestClient(app)

    # Empty initially.
    resp = client.get("/api/v1/agent/user-memory")
    assert resp.status_code == 200
    assert resp.json()["entries"] == []

    # Create memory for alice.
    created = client.post(
        "/api/v1/agent/user-memory",
        json={"category": "taste", "content": "最喜欢推理悬疑与时间循环题材"},
    )
    assert created.status_code == 200
    entry = created.json()["entry"]
    assert entry["category"] == "taste"
    assert len(created.json()["entries"]) == 1

    # Reject empty content.
    bad = client.post("/api/v1/agent/user-memory", json={"content": "   "})
    assert bad.status_code == 400

    # Switch to bob -> cannot see or delete alice's memory.
    active_user["id"] = "u-bob"
    bob_list = client.get("/api/v1/agent/user-memory")
    assert bob_list.status_code == 200
    assert bob_list.json()["entries"] == []

    bob_del = client.delete(f"/api/v1/agent/user-memory/{entry['id']}")
    assert bob_del.status_code == 404

    # Switch back to alice -> can delete & clear.
    active_user["id"] = "u-alice"
    client.post("/api/v1/agent/user-memory", json={"category": "goal", "content": "本季补完命运石之门"})
    assert len(client.get("/api/v1/agent/user-memory").json()["entries"]) == 2

    del_one = client.delete(f"/api/v1/agent/user-memory/{entry['id']}")
    assert del_one.status_code == 200
    assert len(del_one.json()["entries"]) == 1

    cleared = client.delete("/api/v1/agent/user-memory")
    assert cleared.status_code == 200
    assert cleared.json()["entries"] == []


def test_agent_service_cross_session_memory_e2e_and_compose_conversation(tmp_path: Path) -> None:
    captured_systems: list[str] = []
    captured_users: list[str] = []

    def by_role(messages: Any, role: str) -> str:
        return " ".join(str(m.get("content") or "") for m in messages if m.get("role") == role)

    responses = [
        {
            "answer": "记住了，以后优先给你找简中 1080p 的治愈系动画。",
            "items": [],
            "user_memory": {
                "category": "preference",
                "content": "优先简中 1080p 字幕，偏好治愈日常题材",
            },
        },
        {"answer": "好的，按你上次的偏好来推荐。", "items": []},
        {"answer": "你好，请问想看什么题材？", "items": []},
    ]

    class ScriptedAI:
        def __init__(self) -> None:
            self.idx = 0
            self.compose_systems: list[str] = []
            self.compose_users: list[str] = []

        def available(self) -> bool:
            return True

        def chat_tools(self, messages: Any, _tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            captured_systems.append(by_role(messages, "system"))
            captured_users.append(by_role(messages, "user"))
            payload = responses[min(self.idx, len(responses) - 1)]
            self.idx += 1
            return {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}

        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            self.compose_systems.append(by_role(messages, "system"))
            self.compose_users.append(by_role(messages, "user"))
            return {
                "answer": "记下你的新约定啦！",
                "user_memory": {"category": "fact", "content": "平时晚上十点后才看新番"},
            }

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor(responses[0])
    ai_stub = ScriptedAI()
    monitor.model = ai_stub
    runtime, service = _make_runtime_and_service(tmp_path, monitor=monitor)
    service._intent = lambda *_args, **_kwargs: (  # type: ignore[method-assign]
        {
            "local_only": False,
            "exclude_local": False,
            "conversation_only": False,
            "needs_clarification": False,
            "search_terms": ["治愈动画"],
            "response_mode": "recommend",
        },
        "json_plan",
        "",
    )

    # Session 1 for user-a: model emits `user_memory`, which persists automatically.
    q1 = service.enqueue(
        {"id": "user-a", "username": "alice", "is_admin": False, "permissions": ["agent.use"]},
        "记住我喜欢治愈日常题材，优先简中 1080p",
        action_key="mem-s1",
    )
    service.run_job(str(q1["job"]["id"]))
    assert len(service.user_memory.list_memories("user-a")) == 1

    # Brief timestamp step so Session 2 is clearly a distinct newer thread.
    time.sleep(0.01)

    # Brand new Session 2 for the SAME user-a: user context must carry BOTH saved memory and Session 1 digest.
    q2 = service.enqueue(
        {"id": "user-a", "username": "alice", "is_admin": False, "permissions": ["agent.use"]},
        "今晚想看点轻松的动画",
        action_key="mem-s2",
    )
    assert q2["thread_id"] != q1["thread_id"]
    service.run_job(str(q2["job"]["id"]))
    assert len(captured_systems) >= 2
    refs_u1_t2 = captured_users[1]
    assert "优先简中 1080p 字幕" in refs_u1_t2
    assert "当前用户近期其他会话概览" in refs_u1_t2
    assert "记住我喜欢治愈日常题材" in refs_u1_t2

    # Session for a DIFFERENT user-b: must NEVER receive user-a's memory or Session 1 digest.
    q3 = service.enqueue(
        {"id": "user-b", "username": "bob", "is_admin": False, "permissions": ["agent.use"]},
        "今晚想看点动画",
        action_key="mem-s3",
    )
    service.run_job(str(q3["job"]["id"]))
    assert all("优先简中 1080p 字幕" not in sys and "记住我喜欢治愈日常题材" not in sys for sys in captured_systems)
    refs_u2 = captured_users[2]
    assert "优先简中 1080p 字幕" not in refs_u2
    assert "治愈日常题材" not in refs_u2

    # Direct conversation path also injects user memory and saves new user_memory notes.
    answer = service._compose_conversation(
        "以后记住我晚上十点后看新番",
        [],
        {},
        user_id="user-a",
        thread_id=str(q2["thread_id"]),
    )
    assert "记下" in answer
    assert ai_stub.compose_systems
    assert "优先简中 1080p 字幕" not in ai_stub.compose_systems[-1]
    assert "优先简中 1080p 字幕" in ai_stub.compose_users[-1]
    assert any("晚上十点后" in item["content"] for item in service.user_memory.list_memories("user-a"))
    assert runtime.repository is not None
