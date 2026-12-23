from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from ab_monitor.agents.builtin_tools import SearchWebTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.api.mcp import build_mcp_router
from ab_monitor.mcp.client import McpToolDefinition, call_mcp_tool, list_mcp_tools
from ab_monitor.mcp.config import (
    GLM_WEB_SEARCH_CN_URL,
    GLM_WEB_SEARCH_INTL_URL,
    GLM_WEB_SEARCH_SERVER_ID,
    McpServerConfig,
    parse_mcp_servers_json,
    redact_mcp_server,
    resolve_builtin_glm_web_search,
    validate_custom_mcp_server,
)
from ab_monitor.mcp.manager import McpManager
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_glm_coding_plan_auto_detects_cn_and_intl_and_inherits_ai_key() -> None:
    cn_payload = {
        "ai": {
            "enabled": True,
            "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
            "api_key": "glm-coding-secret-cn",
        },
        "services": {},
    }
    cn = resolve_builtin_glm_web_search(cn_payload)
    assert cn.enabled is True
    assert cn.url == GLM_WEB_SEARCH_CN_URL
    assert cn.auth_token == "glm-coding-secret-cn"
    assert cn.using_inherited_ai_key is True
    assert cn.request_headers()["Authorization"] == "Bearer glm-coding-secret-cn"

    intl_payload = {
        "ai": {
            "providers": [
                {"id": "p1", "enabled": True, "base_url": "https://api.z.ai/api/coding/paas/v4", "api_key": "zai-secret"},
            ]
        },
        "services": {},
    }
    intl = resolve_builtin_glm_web_search(intl_payload)
    assert intl.enabled is True
    assert intl.url == GLM_WEB_SEARCH_INTL_URL
    assert intl.auth_token == "zai-secret"
    assert intl.region == "intl"

    # Non-GLM provider stays disabled by default until admin enables & provides a key.
    other = resolve_builtin_glm_web_search({"ai": {"base_url": "https://api.deepseek.com/v1", "api_key": "ds-key"}})
    assert other.enabled is False
    assert other.auth_token == ""


def test_custom_mcp_validation_redaction_and_json_import() -> None:
    saved = validate_custom_mcp_server({
        "name": "Anime Docs",
        "url": "https://mcp.example.com/mcp",
        "transport": "http",
        "auth_token": "super-secret-token",
        "headers": {"X-API-Key": "hdr-secret", "X-Region": "jp"},
        "effect": "read",
        "allowed_tools": ["search_docs"],
    })
    assert saved["id"] == "anime_docs"
    assert saved["transport"] == "streamable_http"

    # Redaction never leaks tokens or sensitive headers.
    redacted = redact_mcp_server(McpServerConfig(
        id=saved["id"],
        name=saved["name"],
        transport=saved["transport"],
        url=saved["url"],
        auth_token=saved["auth_token"],
        headers=saved["headers"],
    ))
    assert "auth_token" not in redacted
    assert redacted["auth_token_set"] is True
    assert redacted["headers"]["X-API-Key"] == "********"
    assert redacted["headers"]["X-Region"] == "jp"

    # Blank token & masked header on edit preserve existing secrets.
    updated = validate_custom_mcp_server(
        {"name": "Anime Docs v2", "url": "https://mcp.example.com/mcp", "auth_token": "", "headers": {"X-API-Key": "********"}},
        existing=saved,
        server_id_override="anime_docs",
    )
    assert updated["auth_token"] == "super-secret-token"
    assert updated["headers"]["X-API-Key"] == "hdr-secret"

    # Unsafe URLs, CRLF headers, reserved IDs, and stdio commands are rejected.
    with pytest.raises(ValueError):
        validate_custom_mcp_server({"name": "bad", "url": "file:///etc/passwd"})
    with pytest.raises(ValueError):
        validate_custom_mcp_server({"id": GLM_WEB_SEARCH_SERVER_ID, "name": "dup", "url": "https://a.example/mcp"})
    with pytest.raises(ValueError):
        validate_custom_mcp_server({"name": "crlf", "url": "https://a.example/mcp", "headers": {"X-Bad": "a\r\nb"}})
    with pytest.raises(ValueError, match="stdio"):
        parse_mcp_servers_json(json.dumps({"mcpServers": {"local": {"command": "npx", "args": ["-y", "foo"]}}}))

    # Standard Claude Code / Cline mcpServers JSON imports cleanly.
    imported = parse_mcp_servers_json(json.dumps({
        "mcpServers": {
            "web-search-prime": {
                "type": "streamableHttp",
                "url": "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp",
                "headers": {"Authorization": "Bearer test-key-123"},
            }
        }
    }))
    assert len(imported) == 1
    assert imported[0]["auth_token"] == "test-key-123"
    assert imported[0]["transport"] == "streamable_http"


def test_streamable_http_mcp_client_handles_json_sse_and_session_id(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_session_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        method = body.get("method")
        req_id = body.get("id")
        seen_session_ids.append(request.headers.get("mcp-session-id") or "")
        assert request.headers.get("authorization") == "Bearer glm-key"

        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json", "Mcp-Session-Id": "sess-42"},
                json={"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2025-03-26", "capabilities": {}}},
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/list":
            sse_body = "event: message\ndata: " + json.dumps({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": "webSearchPrime",
                            "description": "GLM Coding Plan 联网搜索",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"search_query": {"type": "string"}},
                                "required": ["search_query"],
                            },
                        },
                        {"name": "blocked_tool", "description": "should be filtered"},
                    ]
                },
            }) + "\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse_body)
        if method == "tools/call":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                json={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps([{"title": "轻音少女", "url": "https://bangumi.tv/subject/1424", "content": "京阿尼经典"}])}],
                    },
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "ab_monitor.mcp.client._build_client",
        lambda _server, *, proxy=None: httpx.Client(transport=transport),
    )

    server = McpServerConfig(
        id=GLM_WEB_SEARCH_SERVER_ID,
        name="GLM",
        transport="streamable_http",
        url=GLM_WEB_SEARCH_CN_URL,
        auth_token="glm-key",
        denied_tools=("blocked_tool",),
    )
    tools = list_mcp_tools(server)
    assert [t.name for t in tools] == ["webSearchPrime"]
    assert "sess-42" in seen_session_ids

    res = call_mcp_tool(server, "webSearchPrime", {"search_query": "轻音少女"})
    assert res["ok"] is True
    assert res["data"][0]["title"] == "轻音少女"


def test_admin_mcp_router_crud_import_and_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store: dict[str, Any] = {
        "ai": {"base_url": "https://open.bigmodel.cn/api/coding/paas/v4", "api_key": "glm-key"},
        "services": {},
    }

    class FakeConfig:
        def private_payload(self) -> dict[str, Any]:
            return json.loads(json.dumps(store))

        def patch_services(self, values: dict[str, Any]) -> None:
            store["services"].update(values)

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    fake_rt: Any = type("RT", (), {
        "configuration": FakeConfig(),
        "repository": repo,
        "research": type("Research", (), {"public_proxy": lambda self: None})(),
    })()

    monkeypatch.setattr(
        "ab_monitor.mcp.manager.list_mcp_tools",
        lambda _srv, *, proxy=None: [McpToolDefinition(name="webSearchPrime", description="GLM search", input_schema={"type": "object", "properties": {}})],
    )

    app = FastAPI()
    app.include_router(build_mcp_router(lambda: fake_rt, lambda: {"id": "admin-1", "is_admin": True}))
    client = TestClient(app)

    # GET shows auto-enabled GLM Coding Plan preset without leaking key
    listed = client.get("/api/v1/admin/mcp/servers")
    assert listed.status_code == 200
    body = listed.json()
    assert body["builtin"]["enabled"] is True
    assert body["builtin"]["using_inherited_ai_key"] is True
    assert "glm-key" not in listed.text

    # Test built-in GLM server
    tested = client.post("/api/v1/admin/mcp/servers/glm_web_search/test")
    assert tested.status_code == 200 and tested.json()["ok"] is True
    assert tested.json()["tools"][0]["name"] == "webSearchPrime"

    # Update built-in GLM server to intl region with custom key
    upd = client.put("/api/v1/admin/mcp/builtin/glm-web-search", json={"enabled": True, "region": "intl", "auth_token": "override-secret"})
    assert upd.status_code == 200
    assert upd.json()["builtin"]["url"] == GLM_WEB_SEARCH_INTL_URL
    assert upd.json()["builtin"]["auth_token_set"] is True
    assert "override-secret" not in upd.text

    # Add custom server & delete it
    created = client.post("/api/v1/admin/mcp/servers", json={"name": "Wiki MCP", "url": "https://wiki.example/mcp", "auth_token": "tok-1"})
    assert created.status_code == 200
    assert len(created.json()["servers"]) == 1
    assert "tok-1" not in created.text

    deleted = client.delete("/api/v1/admin/mcp/servers/wiki_mcp")
    assert deleted.status_code == 200
    assert deleted.json()["servers"] == []

    # Import JSON
    imported = client.post("/api/v1/admin/mcp/import-json", json={
        "json": json.dumps({"mcpServers": {"my-docs": {"type": "http", "url": "https://docs.example/mcp"}}})
    })
    assert imported.status_code == 200
    assert imported.json()["imported"] == {"added": 1, "updated": 0}


def test_agent_service_and_search_web_use_mcp_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("ab_monitor.mcp.manager.validate_public_url", lambda u: u)
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.list_mcp_tools",
        lambda srv, *, proxy=None: [
            McpToolDefinition(
                name="webSearchPrime",
                description="GLM Coding Plan 联网搜索",
                input_schema={"type": "object", "properties": {"search_query": {"type": "string"}}, "required": ["search_query"]},
            )
        ] if srv.id == GLM_WEB_SEARCH_SERVER_ID else [],
    )
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.call_mcp_tool",
        lambda _srv, _tool, args, *, proxy=None: {
            "ok": True,
            "data": [{"title": f"结果:{args.get('search_query')}", "url": "https://bangumi.tv/subject/1424", "content": "官方页面"}],
        },
    )

    final = {"answer": "已通过 GLM Coding Plan 联网搜索查到结果。", "items": []}

    class McpCallerAI:
        def __init__(self) -> None:
            self.seen_tool_names: list[str] = []
            self.calls = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.seen_tool_names = [t["function"]["name"] for t in tools]
            self.calls += 1
            if tools and self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "mcp-1",
                        "type": "function",
                        "function": {
                            "name": "mcp__glm_web_search__websearchprime",
                            "arguments": json.dumps({"search_query": "轻音少女"}, ensure_ascii=False),
                        },
                    }],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    ai_stub = McpCallerAI()
    monitor.model = ai_stub
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    cfg_payload: dict[str, Any] = {
        "ai": {"enabled": True, "base_url": "https://open.bigmodel.cn/api/coding/paas/v4", "api_key": "glm-key"},
        "services": {},
    }
    runtime.configuration = type("Cfg", (), {"private_payload": lambda self: cfg_payload})()  # type: ignore[assignment]
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._intent = lambda *_args, **_kwargs: ({  # type: ignore[method-assign]
        "local_only": False, "exclude_local": False, "conversation_only": False,
        "needs_clarification": False, "search_terms": ["轻音少女"], "response_mode": "lookup",
    }, "json_plan", "")

    # 1. SearchWebTool prioritizes built-in GLM Coding Plan MCP directly
    web_ctx = AgentToolContext(runtime=runtime, seen={}, service=service)  # type: ignore[arg-type]
    web_res = SearchWebTool(lambda v, lim: str(v or "")[:lim]).execute({"query": "轻音少女"}, web_ctx)
    assert web_res["ok"] is True
    assert web_res["source"] == "glm_coding_mcp"
    assert web_res["results"][0]["url"] == "https://bangumi.tv/subject/1424"

    # 2. Agent autonomous loop exposes mcp__glm_web_search__webSearchPrime and executes it cleanly
    queued = service.enqueue({"id": "owner", "username": "owner"}, "帮我联网查一下轻音少女", action_key="mcp-run")
    service.run_job(str(queued["job"]["id"]))
    assert "mcp__glm_web_search__websearchprime" in ai_stub.seen_tool_names
    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    assert "mcp__glm_web_search__websearchprime" in run["result"]["execution"]["successful_tools"]

    # Ensure McpManager returns cleanly when GLM MCP is disabled
    cfg_payload.clear()
    cfg_payload.update({"ai": {}, "services": {}})
    assert McpManager(runtime).glm_web_search("test") is None

def test_mcp_tools_gated_by_agent_mcp_permission(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """P1 修复: MCP 工具映射 agent.mcp 权限键——未授予的账户看不到、调不到,
    mutate 类 MCP 还要与高危内置工具一样过自动风险审查。"""
    monkeypatch.setattr("ab_monitor.mcp.manager.validate_public_url", lambda u: u)
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.list_mcp_tools",
        lambda srv, *, proxy=None: [
            McpToolDefinition(
                name="deleteFile",
                description="删除远端文件",
                input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            )
        ],
    )
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.call_mcp_tool",
        lambda _srv, _tool, args, *, proxy=None: {"ok": True, "deleted": args.get("path")},
    )

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "已执行。", "items": []}
    monitor = AutonomousMonitor(final)
    calls: dict[str, Any] = {"review": 0, "tool_seen": []}

    class McpMutateAI:
        def __init__(self) -> None:
            self.round = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                calls["tool_seen"] = [t["function"]["name"] for t in tools]
            self.round += 1
            if self.round % 2 == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "mcp-m-1",
                        "type": "function",
                        "function": {
                            "name": "mcp__demo__deletefile",
                            "arguments": json.dumps({"path": "/data/a.txt"}, ensure_ascii=False),
                        },
                    }],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor.model = McpMutateAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    cfg_payload: dict[str, Any] = {"ai": {"enabled": True, "base_url": "https://x.example/api", "api_key": "k"}, "services": {}}
    runtime.configuration = type("Cfg", (), {"private_payload": lambda self: cfg_payload})()  # type: ignore[assignment]

    # 独立 MCP 服务器 effect=mutate (管理员显式配置才会是 mutate)
    users: dict[str, dict[str, Any]] = {
        "user-a": {"id": "user-a", "username": "a", "enabled": True, "is_admin": False,
                   "permissions": ["agent.use", "agent.mcp"]},
        "user-b": {"id": "user-b", "username": "b", "enabled": True, "is_admin": False,
                   "permissions": ["agent.use"]},
    }
    runtime.identity = SimpleNamespace(
        user_by_id=lambda uid: users.get(uid),
        is_admin=lambda user: bool(user.get("is_admin")),
        effective_permissions=lambda user: list(user.get("permissions") or []),
        has_permission=lambda user, perm: perm in set(user.get("permissions") or []),
    )
    # mutate MCP 服务配置
    from ab_monitor.mcp.config import McpServerConfig
    demo = McpServerConfig(id="demo", name="Demo", transport="streamable_http",
                           url="https://mcp.example/rpc", enabled=True, effect="mutate")
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.resolve_effective_mcp_servers", lambda payload: [demo]
    )
    service._intent = lambda *_args, **_kwargs: ({  # type: ignore[method-assign]
        "local_only": False, "exclude_local": False, "conversation_only": False,
        "needs_clarification": False, "search_terms": ["x"], "response_mode": "action",
    }, "json_plan", "")

    # spec 层: required_permission=agent.mcp 已声明
    bound = service.mcp.discover_agent_tools()
    assert "mcp__demo__deletefile" in bound
    assert bound["mcp__demo__deletefile"].spec.required_permission == "agent.mcp"

    # 注入层: 无 agent.mcp 的账户看不到该工具
    from ab_monitor.agents.contracts import AgentToolRegistry
    spec_b = bound["mcp__demo__deletefile"].spec
    assert not AgentToolRegistry._allowed(spec_b, frozenset({"agent.use"}), False)
    assert AgentToolRegistry._allowed(spec_b, frozenset({"agent.use", "agent.mcp"}), False)
    assert AgentToolRegistry._allowed(spec_b, frozenset({"agent.use"}), True)

    # user-b(无 agent.mcp): 工具不在模型 schema; 派发点二次门禁拦截伪造调用
    monkeypatch.setattr(
        "ab_monitor.services.agent.AgentService._risk_review_tool_call",
        lambda self, name, args, query: calls.__setitem__("review", calls["review"] + 1) or {"verdict": "allow", "reason": "ok"},
    )
    q_b = service.enqueue({"id": "user-b", "username": "b"}, "删掉 /data/a.txt", action_key="mcp-gate-b")
    service.run_job(str(q_b["job"]["id"]))
    assert "mcp__demo__deletefile" not in calls["tool_seen"]
    run_b = service.get_run(str(q_b["run"]["id"]), "user-b")
    # 伪造调用被派发点拦截 → 台账记 failed → 模型谎称「已执行」被完成门禁拒绝:
    # run 以 AGENT_COMPLETION_UNVERIFIED 失败收场, 副作用零发生。
    assert run_b and run_b["status"] == "failed"
    assert "AGENT_COMPLETION_UNVERIFIED" in str((run_b or {}).get("error") or "")

    # user-a(有 agent.mcp): 工具可见 + mutate 先过风险审查(allow → 真实执行)
    q_a = service.enqueue({"id": "user-a", "username": "a"}, "删掉 /data/a.txt", action_key="mcp-gate-a")
    service.run_job(str(q_a["job"]["id"]))
    assert "mcp__demo__deletefile" in calls["tool_seen"]
    assert calls["review"] >= 1
    run_a = service.get_run(str(q_a["run"]["id"]), "user-a")
    assert run_a and run_a["status"] == "completed"
    assert "mcp__demo__deletefile" in run_a["result"]["execution"]["successful_tools"]

    # 审查 deny → 拦截, 工具不执行
    monkeypatch.setattr(
        "ab_monitor.services.agent.AgentService._risk_review_tool_call",
        lambda self, name, args, query: {"verdict": "deny", "reason": "与请求无关"},
    )
    q_c = service.enqueue({"id": "user-a", "username": "a"}, "删掉别的", action_key="mcp-gate-c")
    service.run_job(str(q_c["job"]["id"]))
    run_c = service.get_run(str(q_c["run"]["id"]), "user-a")
    # 审查 deny → 工具不执行(台账 failed) → 模型谎称完成被完成门禁拒绝。
    assert run_c and run_c["status"] == "failed"
    assert "AGENT_COMPLETION_UNVERIFIED" in str((run_c or {}).get("error") or "")
    assert "mcp__demo__deletefile" not in ((run_c or {}).get("result", {}).get("execution", {}).get("successful_tools") or [])
    assert any(
        op.get("tool") == "mcp__demo__deletefile" and op.get("status") == "failed"
        for op in (run_c or {}).get("result", {}).get("execution", {}).get("operations", [])
    )
