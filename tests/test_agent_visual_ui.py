from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.agents.context import AgentRunContext
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.ui_runtime import (
    MAX_AGENT_UI_IMAGE_BYTES,
    fetch_agent_ui_image,
    public_ui_stream,
    sandbox_headers,
    sandbox_html,
)
from ab_monitor.agents.ui_schema import (
    MAX_UI_BYTES,
    MAX_UI_DEPTH,
    MAX_UI_HTML_CHARS,
    MAX_UI_NODES,
    MAX_UI_STREAM_CHARS,
    find_html_node,
    normalize_ui_document,
)
from ab_monitor.agents.visual_tools import RenderUITool, SearchImagesTool
from ab_monitor.api.agent_ui import build_agent_ui_router
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs
from fastapi import FastAPI
from fastapi.testclient import TestClient


def document() -> dict[str, Any]:
    return {
        "version": 1,
        "title": "候选对比",
        "state": {"items": [{"title": "轻音少女", "rating": 8.2}], "query": "校园"},
        "root": {
            "type": "stack",
            "props": {"gap": 12},
            "children": [
                {"type": "text", "props": {"text": "{{ state.query }}", "fontSize": 18}},
                {
                    "type": "grid",
                    "props": {"columns": 2},
                    "children": [{
                        "type": "card",
                        "each": {"items": "{{ state.items }}", "as": "item"},
                        "children": [
                            {"type": "text", "props": {"text": "{{ item.title }}"}},
                            {"type": "button", "props": {"label": "查看详情"}, "action": {"type": "navigate", "path": "/library/7"}},
                        ],
                    }],
                },
            ],
        },
    }


def test_ui_schema_normalizes_generic_components_and_expressions() -> None:
    value = normalize_ui_document(document())
    assert value["version"] == 1
    assert value["root"]["children"][0]["props"]["text"] == "{{ state.query }}"
    assert value["root"]["children"][1]["children"][0]["children"][1]["action"]["path"] == "/library/7"


def test_ui_schema_supports_safe_interpolation_and_rejects_embedded_prototype_attacks() -> None:
    value = document()
    value["root"]["children"][0]["props"]["text"] = "评分 {{ state.items[0].rating }} / 10"
    assert normalize_ui_document(value)["root"]["children"][0]["props"]["text"] == "评分 {{ state.items[0].rating }} / 10"

    value["root"]["children"][0]["props"]["text"] = "hello {{ constructor.constructor('x')() }} world"
    assert normalize_ui_document(value)["root"]["children"][0]["props"]["text"] == ""

    value["root"]["children"][0]["props"]["text"] = "unbalanced {{ state.query"
    assert normalize_ui_document(value)["root"]["children"][0]["props"]["text"] == ""


def test_ui_schema_rejects_unknown_components_unsafe_actions_and_expressions() -> None:
    value = document()
    value["root"]["children"][0]["type"] = "script"
    assert normalize_ui_document(value)["root"]["children"][0]["type"] == "grid"

    value = document()
    value["root"]["children"][0]["props"]["text"] = "{{ constructor.constructor('x')() }}"
    assert normalize_ui_document(value)["root"]["children"][0]["props"]["text"] == ""

    value = document()
    value["root"]["children"][1]["children"][0]["children"][1]["action"] = {"type": "external", "href": "javascript:alert(1)"}
    assert "action" not in normalize_ui_document(value)["root"]["children"][1]["children"][0]["children"][1]


def test_ui_schema_enforces_size_depth_html_and_node_caps() -> None:
    value = document()
    value["root"] = {"type": "stack", "children": [{"type": "text", "props": {"text": "x"}} for _ in range(MAX_UI_NODES + 1)]}
    with pytest.raises(ValueError, match="数量"):
        normalize_ui_document(value)

    deep: dict[str, Any] = {"type": "text", "props": {"text": "leaf"}}
    for _ in range(MAX_UI_DEPTH + 2):
        deep = {"type": "stack", "children": [deep]}
    with pytest.raises(ValueError, match="深度"):
        normalize_ui_document({"version": 1, "root": deep})

    with pytest.raises(ValueError, match="HTML"):
        normalize_ui_document({
            "version": 1,
            "root": {"type": "html", "props": {"html": "a" * (MAX_UI_HTML_CHARS + 1)}},
        })

    with pytest.raises(ValueError, match="120KB"):
        normalize_ui_document({
            "version": 1,
            "state": {"blob": ["x" * 2000 for _ in range(80)]},
            "root": {"type": "text", "props": {"text": "hi"}},
        })
    assert MAX_UI_BYTES == 120_000

    value = document()
    value["root"]["props"]["html"] = "<script>alert(1)</script>"
    assert "html" not in normalize_ui_document(value)["root"]["props"]


def test_ui_schema_sanitizes_svg_paths_and_attributes() -> None:
    normalized = normalize_ui_document({
        "version": 1,
        "root": {
            "type": "svg",
            "props": {"width": 200, "height": 100, "onclick": "alert(1)"},
            "children": [
                {"type": "svgPath", "props": {"d": "M 0 0 L 10 10", "fill": "#4c9ac9", "href": "javascript:alert(1)"}},
                {"type": "svgPath", "props": {"d": "javascript:alert(1)", "stroke": "#000"}},
            ],
        },
    })
    assert "onclick" not in normalized["root"]["props"]
    first_path = normalized["root"]["children"][0]["props"]
    assert first_path["d"] == "M 0 0 L 10 10"
    assert "href" not in first_path
    second_path = normalized["root"]["children"][1]["props"]
    assert "d" not in second_path


def _public_url(value: str) -> str:
    if not value.startswith("https://"):
        raise ValueError("private")
    return value


def test_ui_images_are_proxied_and_internal_paths_are_constrained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ab_monitor.agents.ui_schema.validate_public_url", _public_url)
    value = document()
    value["root"]["children"].append({"type": "image", "props": {"src": "https://example.com/poster.jpg"}})
    normalized = normalize_ui_document(value)
    image = normalized["root"]["children"][-1]["props"]["src"]
    assert image.startswith("/api/v1/agent/ui/image?url=")

    value["root"]["children"][-1]["props"]["src"] = "{{ item.cover }}"
    assert normalize_ui_document(value)["root"]["children"][-1]["props"]["src"] == "{{ item.cover }}"

    value["root"]["children"][-1]["props"]["src"] = "data:image/svg+xml,<svg/>"
    assert "src" not in normalize_ui_document(value)["root"]["children"][-1]["props"]

    value = document()
    value["root"]["children"][1]["children"][0]["children"][1]["action"]["path"] = "//evil.example"
    assert "action" not in normalize_ui_document(value)["root"]["children"][1]["children"][0]["children"][1]

    value = document()
    value["root"]["children"][1]["children"][0]["children"][1]["action"] = {
        "type": "navigate", "path": "/library/{{ item.id }}",
    }
    assert normalize_ui_document(value)["root"]["children"][1]["children"][0]["children"][1]["action"]["path"] == "/library/{{ item.id }}"

    value = document()
    value["root"]["children"][1]["children"][0]["children"][1]["action"] = {
        "type": "external", "href": "{{ item.url }}",
    }
    assert normalize_ui_document(value)["root"]["children"][1]["children"][0]["children"][1]["action"]["href"] == "{{ item.url }}"


def test_sandbox_is_opaque_networkless_and_bridge_scoped() -> None:
    html = sandbox_html("<button id='go'>运行</button>", run_id="run-1", node_id="app")
    headers = sandbox_headers()
    assert "sandbox allow-scripts" in headers["Content-Security-Policy"]
    assert "allow-same-origin" not in headers["Content-Security-Policy"]
    assert "connect-src 'none'" in headers["Content-Security-Policy"]
    assert "form-action 'none'" in headers["Content-Security-Policy"]
    assert '"runId": "run-1"' in html
    assert "event.source !== parent" in html


def test_render_ui_tool_returns_normalized_document_and_correction_hint_on_invalid() -> None:
    context = AgentToolContext(runtime=Any, seen={})  # type: ignore[arg-type]
    tool = RenderUITool(lambda value, limit: str(value or "")[:limit])
    result = tool.execute({"document": document()}, context)
    assert result["ok"] is True
    assert result["ui"]["title"] == "候选对比"

    bad = tool.execute({"document": {"version": 1, "root": {"type": "script"}}}, context)
    assert bad["ok"] is False
    assert bad["correction_hint"] is True


def test_search_images_uses_actual_results_and_degrades_cleanly_when_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ab_monitor.agents.visual_tools.validate_public_url", _public_url)
    monkeypatch.setattr("ab_monitor.agents.ui_schema.validate_public_url", _public_url)

    class Model:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.payload = payload

        def available(self) -> bool:
            return True

        def chat_json(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return self.payload

    runtime: Any = type("Runtime", (), {"research": type("Research", (), {"model": lambda self: Model({"images": [
        {"title": "角色图", "url": "https://example.com/a.png", "source_page": "https://example.com/page"},
        {"title": "伪造", "url": "http://127.0.0.1/a.png", "source_page": "https://example.com/page"},
    ]})})()})()
    context = AgentToolContext(runtime=runtime, seen={})
    result = SearchImagesTool(lambda value, limit: str(value or "")[:limit]).execute({"query": "轻音少女"}, context)
    assert result["ok"] is True
    assert len(result["images"]) == 1
    assert result["images"][0]["url"].startswith("/api/v1/agent/ui/image?url=")

    empty_runtime: Any = type("Runtime", (), {"research": type("Research", (), {"model": lambda self: Model({"images": []})})()})()
    empty_res = SearchImagesTool(lambda value, limit: str(value or "")[:limit]).execute(
        {"query": "不存在的图片"}, AgentToolContext(runtime=empty_runtime, seen={})
    )
    assert empty_res == {"ok": True, "images": [], "total": 0}


def test_public_ui_stream_preserves_prefix_and_matches_limit() -> None:
    prefix = '{"document":{"version":1,"root":{"type":"text","props":{"text":"'
    oversized = prefix + ("a" * (MAX_UI_STREAM_CHARS + 500))
    projected = public_ui_stream({"ui_stream": {"tool": "render_ui", "arguments": oversized}})
    assert projected["tool"] == "render_ui"
    assert len(projected["arguments"]) == MAX_UI_STREAM_CHARS
    assert projected["arguments"].startswith(prefix)
    assert public_ui_stream({"ui_stream": {"tool": "other", "arguments": "{}"}}) == {}


def test_public_run_projects_streaming_ui_and_clears_on_completion(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor({"answer": "完成"})
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    partial_args = '{"document":{"version":1,"title":"流式测试","root":{"type":"text","props":{"text":"生成'
    active_run = {
        "id": "r-stream",
        "status": "researching",
        "result": {
            "partial": True,
            "execution": {
                "version": 2,
                "ui": [],
                "ui_stream": {"tool": "render_ui", "arguments": partial_args},
            },
        },
    }
    public_active = service._public_run(active_run)
    assert public_active["result"]["ui_stream"] == {"tool": "render_ui", "arguments": partial_args}

    completed_run = {
        "id": "r-stream",
        "status": "completed",
        "result": {
            "answer": "已生成",
            "ui": [document()],
            "ui_stream": {"tool": "render_ui", "arguments": partial_args},
            "execution": {
                "version": 2,
                "ui": [document()],
                "ui_stream": {"tool": "render_ui", "arguments": partial_args},
            },
        },
    }
    public_done = service._public_run(completed_run)
    assert "ui_stream" not in public_done["result"]
    assert public_done["result"]["ui"][0]["title"] == "候选对比"


def test_agent_run_context_partial_result_has_single_stream_owner() -> None:
    ctx = AgentRunContext(
        runtime=Any,  # type: ignore[arg-type]
        repository=Any,  # type: ignore[arg-type]
        run_id="r1",
        job_id="j1",
        lease_owner="w1",
        token="t1",
        steps=[],
    )
    partial = ctx.partial_result(mode="native_tools", warning="", execution={"ui_stream": {"tool": "render_ui", "arguments": "{}"}})
    assert "ui_stream" not in partial
    assert partial["execution"]["ui_stream"]["tool"] == "render_ui"


def test_agent_run_persists_render_ui_artifact(tmp_path: Path) -> None:
    final = {"answer": "已生成可交互候选。", "items": []}

    class VisualAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and self.rounds == 0:
                self.rounds += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "ui-1", "type": "function",
                        "function": {"name": "render_ui", "arguments": json.dumps({"document": document()}, ensure_ascii=False)},
                    }],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = VisualAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._intent = lambda *_args, **_kwargs: ({  # type: ignore[method-assign]
        "local_only": False, "exclude_local": False, "conversation_only": False,
        "needs_clarification": False, "search_terms": ["轻音少女"], "response_mode": "lookup",
    }, "json_plan", "")
    queued = service.enqueue({"id": "owner", "username": "owner"}, "找几部校园番并做成可交互卡片", action_key="visual-ui")

    service.run_job(str(queued["job"]["id"]))

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run and run["status"] == "completed"
    assert "ui_stream" not in run["result"]
    assert run["result"]["ui"][0]["title"] == "候选对比"
    assert run["result"]["execution"]["version"] == 2
    message = repository.list_agent_messages(str(run["thread_id"]), "owner")[-1]
    assert message["payload"]["ui"][0]["root"]["type"] == "stack"


def test_find_html_node_only_returns_sandbox_nodes() -> None:
    value = normalize_ui_document({"version": 1, "root": {"type": "html", "id": "app", "props": {"html": "<b>ok</b>"}}})
    assert find_html_node(value, "app") == "<b>ok</b>"
    assert find_html_node(value, "other") is None


def test_agent_ui_http_routes_image_proxy_and_sandbox_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    active_user = {"id": "owner-a"}
    sandbox_doc = normalize_ui_document({
        "version": 1,
        "root": {"type": "html", "id": "mini-app", "props": {"html": "<div id='x'>hi</div>", "height": 320}},
    })
    runs = {
        ("run-1", "owner-a"): {"id": "run-1", "result": {"ui": [sandbox_doc]}},
    }

    class FakeService:
        def get_run(self, run_id: str, owner_id: str) -> dict[str, Any] | None:
            return runs.get((run_id, owner_id))

    fake_rt: Any = type("RT", (), {"research": type("Research", (), {"public_proxy": lambda self: None})()})()

    app = FastAPI()
    app.include_router(
        build_agent_ui_router(
            lambda: fake_rt,
            lambda: FakeService(),  # type: ignore[arg-type]
            lambda: active_user,
        )
    )
    client = TestClient(app)

    # Owner gets sandbox with strict CSP
    resp = client.get("/api/v1/agent/ui/sandbox/run-1/mini-app")
    assert resp.status_code == 200
    assert "sandbox allow-scripts" in resp.headers["content-security-policy"]
    assert "allow-same-origin" not in resp.headers["content-security-policy"]
    assert "connect-src 'none'" in resp.headers["content-security-policy"]
    assert "<div id='x'>hi</div>" in resp.text

    # Missing node returns 404
    assert client.get("/api/v1/agent/ui/sandbox/run-1/missing").status_code == 404

    # Different owner is isolated (404)
    active_user["id"] = "owner-b"
    assert client.get("/api/v1/agent/ui/sandbox/run-1/mini-app").status_code == 404

    # Image proxy: SSRF / private IP rejected with 400
    assert client.get("/api/v1/agent/ui/image", params={"url": "http://127.0.0.1/secret.png"}).status_code == 400
    assert client.get("/api/v1/agent/ui/image", params={"url": "javascript:alert(1)"}).status_code == 400

    # Image proxy: valid public image returns bytes + nosniff
    monkeypatch.setattr("ab_monitor.api.agent_ui.validate_public_url", _public_url)
    monkeypatch.setattr(
        "ab_monitor.api.agent_ui.fetch_agent_ui_image",
        lambda url, *, proxy: (b"\x89PNG\r\n", "image/png"),
    )
    img_resp = client.get("/api/v1/agent/ui/image", params={"url": "https://example.com/pic.png"})
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.headers["x-content-type-options"] == "nosniff"
    assert img_resp.content == b"\x89PNG\r\n"

    # fetch_agent_ui_image enforces 4MiB and accepted image types via fetch_public_bytes
    captured: dict[str, Any] = {}

    def fake_fetch(url: str, **kwargs: Any) -> tuple[str, str, bytes]:
        captured.update(kwargs)
        return url, "image/webp", b"WEBP"

    monkeypatch.setattr("ab_monitor.agents.ui_runtime.fetch_public_bytes", fake_fetch)
    data, ctype = fetch_agent_ui_image("https://example.com/a.webp", proxy=None)
    assert data == b"WEBP" and ctype == "image/webp"
    assert captured["max_bytes"] == MAX_AGENT_UI_IMAGE_BYTES == 4 * 1024 * 1024
    assert captured["max_redirects"] == 3
    assert "image/svg+xml" not in captured["accepted_types"]


def test_ui_schema_state_path_rejects_dunder_and_backend_escapes_sandbox_identity() -> None:
    """P3 修复: 后端 _state_path 与前端同向禁下划线前缀段; sandbox identity
    注入 HTML 转义(</script> 逃逸不可破坏桥接脚本块)。"""
    from ab_monitor.agents.ui_runtime import sandbox_html
    from ab_monitor.agents.ui_schema import normalize_ui_document

    base = {"version": 1, "root": {"type": "card", "children": []}}
    proto = {
        "version": 1,
        "root": {
            "type": "card",
            "state": {"items": [1, 2, 3]},
            "children": [{
                "type": "input",
                "bind": "__proto__.polluted",
            }],
        },
    }
    merged = {**base, **proto}
    normalized = normalize_ui_document(merged)
    assert normalized is None or "polluted" not in json.dumps(normalized)

    escaped = sandbox_html("<b>hi</b>", run_id="r1", node_id="</script><script>alert(1)</script>")
    assert "</script><script>alert(1)</script>" not in escaped.split("<body>")[1].split("<script>")[0]
    # identity 里的 < 已转义, 桥接脚本块不被逃逸出的 node_id 提前截断
    bridge = escaped.split("const identity = ")[1].split(";")[0]
    assert "<" not in bridge
