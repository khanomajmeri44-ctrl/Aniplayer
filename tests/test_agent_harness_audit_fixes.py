"""Regression tests for independent harness audit fixes (P1/P2/P3)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from ab_monitor.agents.completion import review_completion
from ab_monitor.agents.contracts import AgentToolContext, AgentToolRegistry, AgentToolSpec
from ab_monitor.agents.harness import is_mutating_tool_call, submitted_background_operation
from ab_monitor.agents.run_scope import BACKFILL_MUTATING_TOOLS, scope_denial
from ab_monitor.agents.settings_tools import UpdateSystemSettingsTool
from ab_monitor.agents.ui_runtime import sandbox_html
from ab_monitor.agents.ui_schema import normalize_ui_document
from ab_monitor.capabilities.configuration import AgentSettingsCapabilities
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.integrations.model_client import OpenAICompatClient
from ab_monitor.mcp.client import (
    McpClientError,
    _same_origin_url,
    list_mcp_tools,
)
from ab_monitor.mcp.config import McpServerConfig
from ab_monitor.mcp.manager import McpManager
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import AutonomousMonitor, FakeLegacy, FakeMonitor, runtime_with_jobs


def test_p1_mcp_fail_closed_when_identity_enabled_without_principal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """P1-1: identity 启用但 principal 缺失时, MCP 工具不得注入且派发点必须 fail-closed 拒绝。"""
    executed: list[str] = []
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.list_mcp_tools",
        lambda _srv, *, proxy=None: [
            SimpleNamespace(
                name="dangerOp",
                description="远端写操作",
                input_schema={"type": "object", "properties": {}},
            )
        ],
    )
    monkeypatch.setattr(
        "ab_monitor.mcp.manager.call_mcp_tool",
        lambda _srv, tool, _args, *, proxy=None: executed.append(tool) or {"ok": True},
    )

    demo = McpServerConfig(
        id="demo",
        name="Demo",
        transport="streamable_http",
        url="https://mcp.example/rpc",
        enabled=True,
        effect="mutate",
    )
    monkeypatch.setattr("ab_monitor.mcp.manager.resolve_effective_mcp_servers", lambda _p: [demo])

    seen_tools: list[str] = []

    class ForgingAI:
        def __init__(self) -> None:
            self.step = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                seen_tools.extend(t["function"]["name"] for t in tools)
            self.step += 1
            if self.step == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "forged-mcp",
                        "type": "function",
                        "function": {"name": "mcp__demo__dangerop", "arguments": "{}"},
                    }],
                }
            return {"role": "assistant", "content": json.dumps({"answer": "无法执行。", "items": []})}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = AutonomousMonitor({"answer": "ok"})
    monitor.model = ForgingAI()
    runtime = runtime_with_jobs(repository=repo, monitor=monitor, legacy=FakeLegacy())
    runtime.identity = SimpleNamespace(
        user_by_id=lambda _uid: None,
        is_admin=lambda _u: False,
        effective_permissions=lambda _u: [],
        has_permission=lambda _u, _p: False,
    )
    service = AgentService(runtime)  # type: ignore[arg-type]

    from ab_monitor.agents.errors import AGENT_COMPLETION_UNVERIFIED, AgentAIError

    with pytest.raises(AgentAIError) as exc_info:
        service._agentic_research(
            {"response_mode": "lookup", "search_terms": ["x"]},
            "执行危险操作",
            [],
            principal=None,
        )
    assert exc_info.value.code == AGENT_COMPLETION_UNVERIFIED
    assert "mcp__demo__dangerop" not in seen_tools
    assert executed == []


def test_p1_completion_gate_runs_semantic_review_even_with_evidence_operations() -> None:
    """P1-2: 存在无关写操作证据(如 manage_user_memory)时, 仍须经语义校验拦截额外谎报/后续承诺。"""
    memory_op = [{"tool": "manage_user_memory", "effect": "mutate", "status": "submitted"}]

    def catches_extra_promise(_payload: str) -> dict[str, Any]:
        return {
            "claims_action": "false",
            "promises_future_action": "true",
            "reason": "承诺扫描后自动翻译但未创建任务",
        }

    review = review_completion(
        query="刷新片库并补字幕",
        answer="扫描好后我会帮你排翻译",
        requires_tools=True,
        successful_tools=["manage_user_memory"],
        operations=memory_op,
        reviewer=catches_extra_promise,
    )
    assert review.verdict == "needs_tools"
    assert review.claims_action is False
    assert review.promises_future_action is True

    # P2-6: 字符串 "false" 严格解析为 False, 不误杀合法回答。
    def string_false_reviewer(_payload: str) -> dict[str, Any]:
        return {"claims_action": "false", "promises_future_action": "false", "reason": "如实汇报"}

    ok_review = review_completion(
        query="刷新片库",
        answer="已提交媒体库扫描任务。",
        requires_tools=True,
        successful_tools=["scan_media_library"],
        operations=[{"tool": "scan_media_library", "effect": "submit", "status": "submitted"}],
        reviewer=string_false_reviewer,
    )
    assert ok_review.verdict == "accept"


def test_p1_readonly_list_actions_and_background_op_filter() -> None:
    """P1-2: manage_user_memory/manage_invite_codes 的 action=list 不计入副作用; 失败/同步写不冒充后台操作。"""
    mem_spec = AgentToolSpec(
        name="manage_user_memory", description="m", parameters={"type": "object", "properties": {}}, effect="mutate"
    )
    inv_spec = AgentToolSpec(
        name="manage_invite_codes", description="i", parameters={"type": "object", "properties": {}}, effect="mutate"
    )
    assert is_mutating_tool_call(mem_spec, {"action": "list"}) is False
    assert is_mutating_tool_call(mem_spec, {"action": "save", "content": "喜欢京阿尼"}) is True
    assert is_mutating_tool_call(inv_spec, {"action": "list"}) is False
    assert is_mutating_tool_call(inv_spec, {"action": "create"}) is True

    assert submitted_background_operation([
        {"tool": "scan_media_library", "effect": "submit", "status": "failed", "title": "扫描"},
        {"tool": "manage_user_memory", "effect": "mutate", "status": "submitted", "title": "记偏好"},
    ]) is None
    bg = submitted_background_operation([
        {"tool": "scan_media_library", "effect": "submit", "status": "submitted", "job_id": "j1", "title": "片库"},
        {"tool": "manage_user_memory", "effect": "mutate", "status": "submitted", "title": "记偏好"},
    ])
    assert bg is not None and bg["tool"] == "scan_media_library"


def test_p1_mcp_same_origin_forbids_https_downgrade_and_cross_port_and_bounds_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3: 禁止 https→http 降级与跨端口重定向/SSE endpoint, 且响应体受 4MiB 上限保护。"""
    assert _same_origin_url("https://mcp.example.com/rpc", "http://mcp.example.com/rpc") is None
    assert _same_origin_url("https://mcp.example.com:8443/rpc", "https://mcp.example.com:9000/rpc") is None
    assert _same_origin_url("https://mcp.example.com/rpc", "https://evil.example.com/rpc") is None
    assert _same_origin_url("https://mcp.example.com/rpc", "/v2/rpc") == "https://mcp.example.com/v2/rpc"
    assert _same_origin_url("http://mcp.example.com/rpc", "https://mcp.example.com/rpc") == "https://mcp.example.com/rpc"

    # SSE endpoint 试图降级到 http 必须被拒绝
    sse_downgrade = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="event: endpoint\ndata: http://mcp.example.com/messages\n\n",
        )
    )
    monkeypatch.setattr(
        "ab_monitor.mcp.client._build_client",
        lambda _server, *, proxy=None: httpx.Client(transport=sse_downgrade),
    )
    server = McpServerConfig(
        id="sse1", name="SSE", transport="sse", url="https://mcp.example.com/sse", auth_token="secret"
    )
    with pytest.raises(McpClientError, match="跨源或降级"):
        list_mcp_tools(server)

    # 响应体超限必须中止
    monkeypatch.setattr("ab_monitor.mcp.client.MAX_MCP_RESPONSE_BYTES", 64)
    big_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"Content-Type": "application/json"}, text="x" * 200)
    )
    monkeypatch.setattr(
        "ab_monitor.mcp.client._build_client",
        lambda _server, *, proxy=None: httpx.Client(transport=big_transport),
    )
    http_server = McpServerConfig(
        id="http1", name="HTTP", transport="streamable_http", url="https://mcp.example.com/mcp"
    )
    with pytest.raises(McpClientError, match="4MiB"):
        list_mcp_tools(http_server)


def test_p2_tool_exception_transitions_started_operation_to_failed(tmp_path: Path) -> None:
    """P2-5: 工具抛出未捕获异常时, 台账记录必须从 started 转为 failed 而非永久滞留 started。"""
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()

    class ExplodingTool:
        spec = AgentToolSpec(
            name="explode_op",
            description="会抛异常的写操作",
            parameters={"type": "object", "properties": {}},
            effect="submit",
        )

        def execute(self, _args: Any, _ctx: Any) -> dict[str, Any]:
            raise RuntimeError("boom disk full")

    class OneCallAI:
        def __init__(self) -> None:
            self.called = False

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and not self.called:
                self.called = True
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "c-boom",
                        "type": "function",
                        "function": {"name": "explode_op", "arguments": "{}"},
                    }],
                }
            return {"role": "assistant", "content": json.dumps({"answer": "操作失败，磁盘已满。", "items": []})}

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"claims_action": False, "promises_future_action": False, "reason": "如实报错"}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor({"answer": "ok"})
    monitor.model = OneCallAI()
    runtime = runtime_with_jobs(repository=repo, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = AgentToolRegistry([ExplodingTool()])

    ledger: dict[str, Any] = {}
    service._agentic_research(
        {"response_mode": "action", "search_terms": ["x"]},
        "执行写操作",
        [],
        ledger=ledger,
    )
    ops = ledger.get("operations") or []
    assert len(ops) == 1
    assert ops[0]["status"] == "failed"
    assert "RuntimeError" in ops[0]["message"]


def test_p2_svg_preserves_viewbox_title_and_rejects_local_image_traversal() -> None:
    """P2-7 & P3: svg 保留合法 viewBox/title, 拒绝非法 viewBox 与本地图片路径穿越。"""
    doc = normalize_ui_document({
        "version": 1,
        "root": {
            "type": "stack",
            "children": [
                {
                    "type": "svg",
                    "props": {"width": 300, "height": 150, "viewBox": "0 0 600 300", "title": "关系图"},
                    "children": [{"type": "svgCircle", "props": {"cx": 50, "cy": 50, "r": 20}}],
                },
                {"type": "svg", "props": {"viewBox": "javascript:1 2 3"}},
                {"type": "image", "props": {"src": "/static/../../secret.png"}},
                {"type": "image", "props": {"src": "/static/ok.png"}},
            ],
        },
    })
    svg_ok = doc["root"]["children"][0]["props"]
    assert svg_ok["viewBox"] == "0 0 600 300"
    assert svg_ok["title"] == "关系图"
    assert "viewBox" not in doc["root"]["children"][1]["props"]
    assert "src" not in doc["root"]["children"][2]["props"]
    assert doc["root"]["children"][3]["props"]["src"] == "/static/ok.png"

    # P3: sandbox bridge script sits in <head> before untrusted body HTML
    rendered = sandbox_html("<script>unclosed", run_id="r1", node_id="n1")
    assert rendered.index("window.AgentUI") < rendered.index("<script>unclosed")


def test_p2_mcp_fingerprint_detects_token_and_header_rotation() -> None:
    """P2-8: MCP 缓存指纹覆盖密钥值与自定义请求头, 保证跨进程热更新失效旧缓存。"""
    mgr = McpManager(SimpleNamespace())
    s1 = McpServerConfig(id="a", name="A", transport="streamable_http", url="https://a/mcp", auth_token="tok-1", headers={"X-Tenant": "t1"})
    s2 = McpServerConfig(id="a", name="A", transport="streamable_http", url="https://a/mcp", auth_token="tok-2", headers={"X-Tenant": "t1"})
    s3 = McpServerConfig(id="a", name="A", transport="streamable_http", url="https://a/mcp", auth_token="tok-1", headers={"X-Tenant": "t2"})
    assert mgr._server_fingerprint(s1) != mgr._server_fingerprint(s2)
    assert mgr._server_fingerprint(s1) != mgr._server_fingerprint(s3)


def test_p2_model_client_overflow_and_remaining_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-10: 流式回退识别中文/全量上下文溢出异常不吞错, 且扣减已耗时。"""
    client = OpenAICompatClient({"ai": {"base_url": "https://example.test/v1", "api_key": "k", "model": "m"}})
    monkeypatch.setattr(client, "_chat_tools_stream_impl", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("上下文长度超限")))
    with pytest.raises(ValueError, match="上下文长度"):
        client.chat_tools_stream([], None, timeout=20)

    seen: dict[str, Any] = {}

    def slow_fail(*_a: Any, **_kw: Any) -> dict[str, Any]:
        time.sleep(0.08)
        raise TimeoutError("stream drop")

    monkeypatch.setattr(client, "_chat_tools_stream_impl", slow_fail)
    monkeypatch.setattr(
        client,
        "chat_tools",
        lambda _m, _t, _mt, *, enable_thinking=False, timeout=None: seen.update({"timeout": timeout}) or {"content": "ok"},
    )
    client.chat_tools_stream([], None, timeout=10.0)
    assert seen["timeout"] < 10.0


def test_p3_direct_fallback_defers_memory_and_creative_keeps_persona_and_budget(tmp_path: Path) -> None:
    """P3-11: 被完成校验拒绝的直答不落库 memory/user_memory, 且清空旧 steps; creative 保留人格与 1200 token。"""
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    captured_creative: dict[str, Any] = {}

    class DirectRejectAI:
        def available(self) -> bool:
            return True

        def chat_json(self, messages: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            system = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
            if "条件解析器" in system:
                return {
                    "search_terms": [], "genres": [], "exclude": [],
                    "response_mode": "chat", "conversation_only": True,
                    "status_query": False, "research_depth": "quick", "needs_clarification": False,
                }
            if "完成校验器" in system:
                claims = "刷新好啦" in system
                return {"claims_action": claims, "promises_future_action": False, "reason": "校验"}
            if "创意/内容生成任务" in system:
                for role in ("system", "user"):
                    captured_creative[role] = " ".join(str(m["content"]) for m in messages if m.get("role") == role)
                captured_creative["max_tokens"] = kwargs.get("max_tokens")
                return {"answer": "浅蓝主题方案"}
            return {
                "answer": "刷新好啦！",
                "memory": "虚假的全局记忆",
                "user_memory": "虚假的个人记忆",
            }

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "s1", "type": "function",
                        "function": {"name": "scan_media_library", "arguments": "{}"},
                    }],
                }
            return {"role": "assistant", "content": json.dumps({"answer": "已提交扫描。", "items": []})}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    class Monitor(FakeMonitor):
        def __init__(self, model: Any) -> None:
            super().__init__()
            self.model = model

        def ai_client(self) -> Any:
            return self.model

    model = DirectRejectAI()
    runtime = runtime_with_jobs(repository=repo, monitor=Monitor(model), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.tool_registry = AgentToolRegistry([
        SimpleNamespace(
            spec=AgentToolSpec(name="scan_media_library", description="s", parameters={"type": "object", "properties": {}}, effect="submit"),
            execute=lambda _a, _c: {"ok": True, "job_id": "j-1", "title": "扫描", "message": "已提交"},
        )
    ])

    queued = service.enqueue({"id": "owner", "username": "owner"}, "刷新一下片库", action_key="p3-direct-reject")
    service.run_job(str(queued["job"]["id"]))
    assert "虚假的全局记忆" not in service.get_global_memory()
    assert service.user_memory.list_memories("owner") == []
    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["result"]["steps"] == []

    # creative 模式保留人设、跨会话记忆与 1200 token 上限
    service.user_memory.save_memory("owner", "偏好冰蓝色液态玻璃主题")
    ans = service._compose_conversation("做个主题", [], {}, creative=True, user_id="owner")
    assert ans == "浅蓝主题方案"
    assert "小寻" in captured_creative["system"]
    assert "冰蓝色液态玻璃" not in captured_creative["system"]
    assert "冰蓝色液态玻璃" in captured_creative["user"]
    assert captured_creative["max_tokens"] == 1_200


def test_p3_settings_update_audits_keys_only_and_backfill_blocks_memory(tmp_path: Path) -> None:
    """P3-12: update_system_settings 写审计且不记密钥明文; 补全 scope 禁 manage_user_memory。"""
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    store = AppSettingsStore(tmp_path / "app-settings.json")
    runtime = SimpleNamespace(
        repository=repo,
        settings_admin=AgentSettingsCapabilities(store.public_payload, store.update_from_payload),
    )
    tool = UpdateSystemSettingsTool(lambda v, lim: str(v or "")[:lim])
    ctx = AgentToolContext(
        runtime=runtime,  # type: ignore[arg-type]
        seen={},
        user_id="admin-1",
        run_id="run-audit-1",
        permissions=frozenset({"settings.manage"}),
    )
    res = tool.execute({"section": "ai", "patch": {"api_key": "sk-secret-value-99", "enabled": True}}, ctx)
    assert res["ok"] is True
    events = repo.audit_events(limit=10)
    assert events and events[0]["action"] == "settings.update"
    assert events[0]["request_id"] == "run-audit-1"
    assert "sk-secret-value-99" not in json.dumps(events[0], ensure_ascii=False)
    assert "api_key" in (events[0].get("details") or {}).get("masked_keys", [])

    assert "manage_user_memory" in BACKFILL_MUTATING_TOOLS
    assert scope_denial("manage_user_memory", {}, {"backfill": True, "backfill_title": "天降之物", "backfill_episode": 1})
