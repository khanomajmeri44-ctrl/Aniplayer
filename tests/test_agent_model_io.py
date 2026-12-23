"""Model transport, structured replies, images and conversational payloads."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
    _clean_markdown,
)
from agent_test_support import (
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    TransientModelMonitor,
    runtime_with_jobs,
)

from ab_bangumi_monitor import OpenAICompatClient


def test_agent_retries_transient_model_rate_limit(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = TransientModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    monkeypatch.setattr("ab_monitor.services.agent.time.sleep", lambda _seconds: None)

    intent, mode, warning = AgentService(runtime)._intent("想看校园恋爱番")  # type: ignore[arg-type]

    assert mode == "json_plan"
    assert warning == ""
    assert intent["search_terms"] == ["校园恋爱"]
    assert monitor.model.calls == 2


def test_openai_compatible_client_drops_rejected_optional_search_parameter() -> None:
    class RejectingSearchClient(OpenAICompatClient):
        def __init__(self) -> None:
            super().__init__(
                {
                    "ai": {
                        "enabled": True,
                        "api_key": "test-key",
                        "model": "test-model",
                        "base_url": "https://example.com/v1",
                    }
                }
            )
            self.bodies: list[dict[str, Any]] = []

        def _request_chat(self, body: dict[str, Any]) -> dict[str, Any]:
            self.bodies.append(dict(body))
            if body.get("enable_search"):
                raise ValueError("AI HTTP 400: enable_search is unsupported")
            return {"choices": [{"message": {"content": '{"ok":true}'}}]}

    client = RejectingSearchClient()

    value = client.chat_json([{"role": "user", "content": "test"}], enable_search=True)

    assert value == {"ok": True}
    assert len(client.bodies) == 2
    assert client.bodies[0]["enable_search"] is True
    assert "enable_search" not in client.bodies[1]


def test_openai_compatible_client_forces_dashscope_web_search() -> None:
    class RecordingSearchClient(OpenAICompatClient):
        def __init__(self) -> None:
            super().__init__(
                {
                    "ai": {
                        "enabled": True,
                        "api_key": "test-key",
                        "model": "qwen3.7-max",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    }
                }
            )
            self.body: dict[str, Any] = {}

        def _request_chat(self, body: dict[str, Any]) -> dict[str, Any]:
            self.body = dict(body)
            return {"choices": [{"message": {"content": '{"ok":true}'}}]}

    client = RecordingSearchClient()

    assert client.chat_json([{"role": "user", "content": "test"}], enable_search=True) == {"ok": True}
    assert client.body["enable_search"] is True
    assert client.body["search_options"] == {
        "forced_search": True,
        "search_strategy": "max",
    }


def test_ai_client_thinking_mode_and_downgrade(monkeypatch: Any) -> None:
    from ab_bangumi_monitor import OpenAICompatClient

    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })
    captured: list[dict[str, Any]] = []

    def fake_request(body: dict[str, Any]) -> dict[str, Any]:
        captured.append(dict(body))
        if len(captured) == 1 and body.get("enable_thinking"):
            raise ValueError("AI HTTP 400 unsupported_parameter=enable_thinking")
        return {"choices": [{"message": {"content": "{\"ok\": true}"}}]}

    monkeypatch.setattr(client, "_request_chat", fake_request)
    value = client.chat_json([{"role": "user", "content": "hi"}], max_tokens=400, enable_thinking=True)

    assert value == {"ok": True}
    assert captured[0]["enable_thinking"] is True
    assert captured[0]["temperature"] == 0.6
    assert captured[0]["max_tokens"] == 2_400  # scaled for thinking budget
    assert "enable_thinking" not in captured[1]  # downgraded after provider rejection

    # function-calling primitive passes tools through unchanged
    tool_message = {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "search_bangumi", "arguments": "{}"}}]}
    monkeypatch.setattr(
        client,
        "_request_chat",
        lambda body: {"choices": [{"message": tool_message}]},
    )
    tools = [{"type": "function", "function": {"name": "search_bangumi", "parameters": {"type": "object"}}}]
    message = client.chat_tools([{"role": "user", "content": "q"}], tools)
    assert message["tool_calls"][0]["function"]["name"] == "search_bangumi"


def test_ai_client_stream_parses_sse_and_stitches_tool_calls(monkeypatch: Any) -> None:
    """流式 SSE: content 增量回调(累计文本), 分片 tool_calls 拼接, [DONE] 终止。"""
    from ab_bangumi_monitor import OpenAICompatClient

    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })
    def sse(delta: dict[str, Any]) -> bytes:
        return b"data: " + json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False).encode("utf-8") + b"\n"

    lines = [
        sse({"role": "assistant"}),
        b": keepalive\n",
        sse({"content": '{"ans'}),
        sse({"content": 'wer": "你好"}'}),
        sse({"tool_calls": [{"index": 0, "id": "c9", "function": {"name": "search_bangumi", "arguments": '{"query'}}]}),
        sse({"tool_calls": [{"index": 0, "function": {"arguments": '":"恋爱"}'}}]}),
        b"data: [DONE]\n",
        sse({"content": "MUST_NOT_APPEAR"}),
    ]

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def __iter__(self) -> Any:
            return iter(lines)

    opened: list[dict[str, Any]] = []

    def fake_open(request: Any, timeout: float) -> FakeResponse:
        opened.append({"timeout": timeout, "body": json.loads(request.data.decode("utf-8"))})
        return FakeResponse()

    monkeypatch.setattr(client.opener, "open", fake_open)
    deltas: list[str] = []
    message = client.chat_tools_stream(
        [{"role": "user", "content": "q"}],
        [{"type": "function", "function": {"name": "search_bangumi"}}],
        max_tokens=500,
        enable_thinking=True,
        on_delta=deltas.append,
    )

    assert message["content"] == '{"answer": "你好"}'
    assert message["tool_calls"][0]["id"] == "c9"
    assert message["tool_calls"][0]["function"]["name"] == "search_bangumi"
    assert message["tool_calls"][0]["function"]["arguments"] == '{"query":"恋爱"}'
    # on_delta 收到累计文本(不是增量片段), 且 [DONE] 后不再有内容。
    assert deltas == ['{"ans', '{"answer": "你好"}']
    assert opened[0]["body"]["stream"] is True
    assert opened[0]["timeout"] >= 60


def test_ai_client_stream_failure_falls_back_to_non_stream(monkeypatch: Any) -> None:
    from ab_bangumi_monitor import OpenAICompatClient

    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })

    def broken_open(_request: Any, timeout: float) -> Any:
        raise ValueError("AI HTTP 400 stream unsupported")

    monkeypatch.setattr(client.opener, "open", broken_open)
    sentinel = {"role": "assistant", "content": "非流式结果"}
    monkeypatch.setattr(client, "chat_tools", lambda *args, **kwargs: sentinel)

    message = client.chat_tools_stream([{"role": "user", "content": "q"}], None, on_delta=lambda _text: None)
    assert message is sentinel


def test_extract_streaming_answer_tolerates_truncation_and_escapes() -> None:
    from ab_monitor.services.agent import _extract_streaming_answer

    complete = '{"answer": "推荐《恋爱情结》，符合要求。", "items": []}'
    assert _extract_streaming_answer(complete) == "推荐《恋爱情结》，符合要求。"
    # 半截 JSON: 已到手的前缀也要能显示(流式进行中)。
    assert _extract_streaming_answer('{"answer": "推荐《恋爱') == "推荐《恋爱"
    # 转义解码: \\n 换行、\\" 引号、截断的 \\u 丢弃不炸。
    assert _extract_streaming_answer('{"answer": "第一行\\n第二行\\"引号\\""}') == "第一行\n第二行\"引号\""
    assert _extract_streaming_answer('{"answer": "你好\\u4f60"}') == "你好你"
    assert _extract_streaming_answer('{"answer": "你好\\u4f') == "你好"
    # markdown 围栏开头与未出现 answer 键。
    assert _extract_streaming_answer('```json\n{"answer": "内容"}') == "内容"
    assert _extract_streaming_answer('{"items": [], "answer": "靠后"}') == "靠后"
    assert _extract_streaming_answer("") == ""
    # 新契约: 自然语言/Markdown 直接流式输出, 不再要求 answer 必须是 JSON。
    assert _extract_streaming_answer("不是 JSON") == "不是 JSON"


def test_vision_probe_detects_image_support_and_caches_verdict() -> None:
    from ab_monitor.services.agent import _red_probe_data_url, probe_ai_vision

    class VisionAI:
        calls: ClassVar[list[Any]] = []

        @staticmethod
        def available() -> bool:
            return True

        @staticmethod
        def chat_json(messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            VisionAI.calls.append(messages)
            return {"color": "红色"}

    class BlindAI:
        @staticmethod
        def available() -> bool:
            return True

        @staticmethod
        def chat_json(_messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"reply": "抱歉，我无法看到图片。"}

    verdict = probe_ai_vision(VisionAI())
    assert verdict["capable"] is True
    # 探测请求必须真的带图(多模态 content 数组)。
    user_turn = VisionAI.calls[0][-1]["content"]
    assert isinstance(user_turn, list) and any(
        part.get("type") == "image_url" and part["image_url"]["url"].startswith("data:image/png;base64,")
        for part in user_turn
    )
    assert probe_ai_vision(BlindAI())["capable"] is False
    assert _red_probe_data_url().startswith("data:image/png;base64,")


def test_vision_capability_reads_cached_verdict_per_model(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()

    class AvailableAI:
        base_url = "https://ai.example/v1"
        model = "test-model"

        @staticmethod
        def available() -> bool:
            return True

    monitor.ai_client = lambda: AvailableAI()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))  # type: ignore[arg-type]

    assert service.vision_capability()["capable"] is None  # 未探测过

    import ab_monitor.services.agent as agent_module

    monkeypatch.setattr(agent_module, "probe_ai_vision", lambda _client: {"capable": True, "detail": "ok", "checked_at": 1.0})
    verdict = service.probe_vision()
    assert verdict["capable"] is True
    # 判定进缓存: capability 直接可读, 不再需要探测。
    assert service.vision_capability()["capable"] is True


def test_store_agent_images_enforces_limit_and_owner(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        service.store_agent_images("owner", ["data:image/png;base64,AAAA"] * 5)
    with pytest.raises(ValueError):
        service.store_agent_images("owner", ["https://not-a-data-url.example/x.png"])
    with pytest.raises(ValueError):
        service.store_agent_images("owner", ["data:image/png;base64," + "A" * 1_600_001])

    ids = service.store_agent_images("owner", ["data:image/png;base64,AAAA", "data:image/jpeg;base64,BBBB"])
    assert len(ids) == 2
    # 本人可取, 他人不可; 管理员可取。
    assert len(service.load_agent_images(ids, "owner")) == 2
    assert service.load_agent_images(ids, "someone-else") == []
    assert len(service.load_agent_images(ids, "someone-else", is_admin=True)) == 2
    assert service.get_agent_image(ids[0], "owner") == "data:image/png;base64,AAAA"
    assert service.get_agent_image(ids[0], "intruder") is None
    assert service.get_agent_image("missing-id", "owner") is None


def test_enqueue_with_images_wires_ids_and_requires_vision(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    vision = {"capable": True}
    monkeypatch.setattr(service, "vision_capability", lambda: vision)

    data_url = "data:image/png;base64,AAAA"
    queued = service.enqueue(
        {"id": "owner", "username": "owner"}, "这张截图是什么动画？",
        images=[data_url], action_key="vision-1",
    )
    job = monitor.jobs[queued["job"]["id"]]
    image_ids = [str(value) for value in job["payload"]["images"]]
    assert len(image_ids) == 1
    # 用户消息带图片引用, 供历史会话渲染。
    thread_messages = repository.list_agent_messages(queued["thread_id"], "owner")
    assert thread_messages[-1]["payload"]["images"] == image_ids

    # 模型不支持图片时提交被拒(前端此时也不显示入口, 双保险)。
    vision["capable"] = False
    with pytest.raises(ValueError):
        service.enqueue(
            {"id": "owner", "username": "owner"}, "再看一张",
            images=[data_url], action_key="vision-2",
        )


def test_screenshot_workflow_prompt_only_when_images_present(tmp_path: Path) -> None:
    """截图找番工作流: 带图时系统提示词包含流程与封面比对指引; 无图时不出现。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    captured: list[Any] = []

    class PromptAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({})

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            captured.append(messages)
            return {"role": "assistant", "content": json.dumps({"answer": "好的", "items": []}, ensure_ascii=False)}

    class PromptMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = PromptAI()

        def ai_client(self) -> PromptAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=PromptMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    intent = {"search_terms": [], "conversation_only": False, "needs_clarification": False}

    service._agentic_research(intent, "你好", [])
    assert not any("截图找番" in str(message.get("content")) for message in captured[-1][:1])

    service._agentic_research(intent, "这是哪部动画？", [], images=["data:image/png;base64,AAAA"])
    system_text = str(captured[-1][0].get("content") or "")
    assert "【截图找番】" in system_text
    assert "with_cover=true" in system_text
    assert "封面" in system_text


def test_get_bangumi_subject_with_cover_returns_image_and_survives_truncation(tmp_path: Path, monkeypatch: Any) -> None:
    """with_cover: 返回缩小后的封面 data URL; _fit_tool_result 截断时封面独立行保留。"""
    from ab_monitor.agents.builtin_tools import GetBangumiSubjectTool

    subject = {
        "id": 1, "name": "恋爱情结", "name_cn": "恋爱情结",
        "images": {"large": "https://lain.bgm.tv/pic/cover/l/aa.jpg"},
        "rating": {"score": 8.0, "total": 100}, "tags": [{"name": "恋爱", "count": 9}],
        "summary": "校园恋爱喜剧", "date": "2007-01-01", "eps": 25,
    }
    monitor = SimpleNamespace(
        bgm=SimpleNamespace(subject=lambda _id: subject),
        mikan=SimpleNamespace(
            prefetch_cover=lambda _url: True,
            image_cache_path=lambda _url: Path("/tmp/cover.jpg"),
        ),
        settings=SimpleNamespace(ffmpeg_path="ffmpeg"),
    )
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set()}, service=None)

    def fake_run(argv: list[str], **_kwargs: Any) -> Any:
        return SimpleNamespace(returncode=0, stdout=b"\xff\xd8small-cover")

    import ab_monitor.agents.builtin_tools as bt

    monkeypatch.setattr(bt.subprocess, "run", fake_run)
    result = GetBangumiSubjectTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"subject_id": 1, "with_cover": True}, context
    )

    assert result["cover_image"].startswith("data:image/jpeg;base64,")
    assert result["subject"]["bangumi_subject_id"] == 1

    # 无 with_cover: 不带封面字段。
    plain = GetBangumiSubjectTool(lambda value, limit=500: str(value or "")[:limit]).execute({"subject_id": 1}, context)
    assert "cover_image" not in plain

    # 拉取失败: 字段缺省, 结果仍可用。
    def failing_run(_argv: list[str], **_kwargs: Any) -> Any:
        return SimpleNamespace(returncode=1, stdout=b"")

    monkeypatch.setattr(bt.subprocess, "run", failing_run)
    failed = GetBangumiSubjectTool(lambda value, limit=500: str(value or "")[:limit]).execute(
        {"subject_id": 1, "with_cover": True}, context
    )
    assert "cover_image" not in failed and failed["ok"] is True

    # _fit_tool_result: 封面不参与 JSON 截断, 独立行保留在尾部。
    from ab_monitor.services.agent import _fit_tool_result

    big = {"ok": True, "results": [{"row": index, "pad": "x" * 200} for index in range(50)], "cover_image": "data:image/jpeg;base64,COVER123"}
    fitted = _fit_tool_result(big, cap=2_000)
    assert "COVER_IMAGE:data:image/jpeg;base64,COVER123" in fitted
    json_head = fitted.split("\nCOVER_IMAGE:")[0]
    json.loads(json_head)  # JSON 主体仍可解析


def test_agentic_research_builds_multimodal_user_turn(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    conversations: list[Any] = []

    final_json = json.dumps({
        "answer": "这张截图是《恋爱情结》。",
        "items": [
            {"title": "恋爱情结", "original_title": "ラブ★コン", "year": 2007, "rating": 8.0,
             "bangumi_subject_id": 1, "reason": "画面一致"},
        ],
    }, ensure_ascii=False)

    class MultimodalAI(ScriptedToolsAI):
        def __init__(self) -> None:
            super().__init__({})

        def chat_tools(self, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            conversations.append(messages)
            if tools:
                # 先检索一轮(证据层要求条目来自工具结果), 再作答。
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call-1", "type": "function",
                     "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "恋爱情结"})}},
                ]}
            return {"role": "assistant", "content": final_json}

    class MultimodalMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = MultimodalAI()

        def ai_client(self) -> MultimodalAI:
            return self.model

    runtime = runtime_with_jobs(repository=repository, monitor=MultimodalMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    data_url = "data:image/png;base64,AAAA"

    result = service._agentic_research(
        {"search_terms": ["恋爱情结"], "conversation_only": False, "needs_clarification": False},
        "这张截图是什么动画？",
        [],
        images=[data_url],
    )

    first_user = conversations[0][1]
    assert isinstance(first_user["content"], list)
    assert first_user["content"][0]["type"] == "text"
    assert any(part.get("type") == "image_url" and part["image_url"]["url"] == data_url for part in first_user["content"])
    assert result["answer"] == "这张截图是《恋爱情结》。"


def test_ai_client_retries_with_doubled_budget_when_thinking_exhausts_length(monkeypatch: Any) -> None:
    """finish_reason=length with empty content means reasoning consumed the
    whole budget (deepseek thinking models); the client must retry once with a
    doubled ceiling instead of surfacing "AI response is empty"."""
    from ab_bangumi_monitor import OpenAICompatClient


    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })
    captured: list[dict[str, Any]] = []

    def fake_request(body: dict[str, Any]) -> dict[str, Any]:
        captured.append(dict(body))
        if body["max_tokens"] < 7_200:
            return {
                "choices": [{
                    "finish_reason": "length",
                    "message": {"content": "", "reasoning_content": "长推理被截断"},
                }],
            }
        return {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "{\"search_terms\":[\"ok\"]}"},
            }],
        }

    monkeypatch.setattr(client, "_request_chat", fake_request)
    value = client.chat_json([{"role": "user", "content": "hi"}], max_tokens=600, enable_thinking=True)

    assert value == {"search_terms": ["ok"]}
    assert [body["max_tokens"] for body in captured] == [3_600, 3_600, 7_200]
    assert [bool(body.get("response_format")) for body in captured] == [True, False, False]


def test_ai_client_sufficient_budget_returns_without_retry(monkeypatch: Any) -> None:
    from ab_bangumi_monitor import OpenAICompatClient

    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })
    captured: list[dict[str, Any]] = []

    def fake_request(body: dict[str, Any]) -> dict[str, Any]:
        captured.append(dict(body))
        return {"choices": [{"finish_reason": "stop", "message": {"content": "{\"ok\": 1}"}}]}

    monkeypatch.setattr(client, "_request_chat", fake_request)
    value = client.chat_json([{"role": "user", "content": "hi"}], max_tokens=600, enable_thinking=True)

    assert value == {"ok": 1}
    assert len(captured) == 1
    assert captured[0]["max_tokens"] == 3_600


def test_ai_client_tools_retry_length_finish_and_keeps_tool_rounds_immediate(monkeypatch: Any) -> None:
    from ab_bangumi_monitor import OpenAICompatClient

    client = OpenAICompatClient({
        "ai": {"enabled": True, "api_key": "k", "base_url": "https://api.example.com/v1", "model": "test-model"},
    })
    captured: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def fake_request(body: dict[str, Any]) -> dict[str, Any]:
        captured.append(dict(body))
        return pending.pop(0)

    monkeypatch.setattr(client, "_request_chat", fake_request)
    tool_message = {
        "role": "assistant",
        "tool_calls": [{"id": "c1", "function": {"name": "search_bangumi", "arguments": "{}"}}],
    }
    # 1) thinking exhausted -> doubled-budget retry yields a tool-call round,
    #    which must be returned as-is for the caller's loop.
    pending = [
        {"choices": [{"finish_reason": "length", "message": {"content": ""}}]},
        {"choices": [{"finish_reason": "stop", "message": tool_message}]},
    ]
    message = client.chat_tools([{"role": "user", "content": "q"}], max_tokens=1_400, enable_thinking=True)
    assert message.get("tool_calls")
    assert [body["max_tokens"] for body in captured] == [8_000, 8_000]
    # 2) a tool-call response never triggers the retry
    pending = [{"choices": [{"finish_reason": "stop", "message": tool_message}]}]
    message = client.chat_tools([{"role": "user", "content": "q"}], max_tokens=1_400, enable_thinking=True)
    assert message.get("tool_calls")
    assert len(captured) == 3
    # 3) thinking exhausted on the final answer -> retry returns text content
    pending = [
        {"choices": [{"finish_reason": "length", "message": {"content": ""}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": "最终回答"}}]},
    ]
    message = client.chat_tools([{"role": "user", "content": "q"}], max_tokens=1_400, enable_thinking=True)
    assert message["content"] == "最终回答"
    assert [body["max_tokens"] for body in captured] == [8_000, 8_000, 8_000, 8_000, 8_000]


def test_clean_markdown_keeps_line_structure() -> None:
    raw = "  **结论**: 如下。\n\n| 番剧 | 评分 |\n|---|---|\n| A | 8.1 |\n\n\n| B | 7.2 |\n\n"
    cleaned = _clean_markdown(raw, 3_000)
    assert cleaned == "**结论**: 如下。\n\n| 番剧 | 评分 |\n|---|---|\n| A | 8.1 |\n\n| B | 7.2 |"
    assert _clean_markdown(None) == ""
    assert _clean_markdown("   \n\n  ") == ""


def test_agent_persona_is_configured() -> None:
    """Agent 人格: 名为小寻, 人设参考绪山真寻; 追问语带人设口吻。"""
    from ab_monitor.services.agent import AGENT_PERSONA

    assert "小寻" in AGENT_PERSONA
    assert "绪山真寻" in AGENT_PERSONA
    # 语气指南与边界必须同时在: 人设可表达, 事实与安全不让步。
    assert "【语气】" in AGENT_PERSONA and "【边界】" in AGENT_PERSONA
    assert "必须准确无误" in AGENT_PERSONA
    assert "不透露" in AGENT_PERSONA
    assert "真拿你没办法" in AgentService._clarifying_question("想看恋爱番")
    assert "小寻" in AgentService._clarifying_question("推荐一些动画")


def test_conversation_preferences_trust_llm_flags() -> None:
    """No server keyword override: the LLM plan owns conversation-only choices."""
    service = AgentService.__new__(AgentService)
    model_decision = service._conversation_preferences(
        {"conversation_only": True, "needs_clarification": False},
        {},
        "目前正在使用的是那个种子",
    )
    assert model_decision["conversation_only"] is True
    greeting = service._conversation_preferences({"conversation_only": True}, {}, "你好")
    assert greeting["conversation_only"] is True


def test_compose_conversation_retries_then_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """AI 超时自动重试三次: 期间恢复则正常回答, 仍失败必须在对话里报错。"""
    import ab_monitor.services.agent as agent_module

    monkeypatch.setattr(agent_module.time, "sleep", lambda _seconds: None)

    class FlakyClient:
        def __init__(self, failures: int) -> None:
            self.failures = failures
            self.calls = 0

        def available(self) -> bool:
            return True

        def chat_json(self, _prompt: Any, max_tokens: int = 500, **_kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if self.calls <= self.failures:
                raise TimeoutError("timed out")
            return {"answer": "正在使用的是 XYCC-SumiSora 的种子"}

    holder: dict[str, Any] = {}
    runtime = runtime_with_jobs(monitor=SimpleNamespace(ai_client=lambda: holder["client"]), repository=object())
    service = AgentService(runtime)  # type: ignore[arg-type]

    holder["client"] = FlakyClient(failures=2)
    answer = service._compose_conversation("目前正在使用的是那个种子", [], {})
    assert "XYCC-SumiSora" in answer

    dead = FlakyClient(failures=3)
    holder["client"] = dead
    from ab_monitor.agents.errors import AGENT_AI_TIMEOUT, AgentAIError

    with pytest.raises(AgentAIError) as excinfo:
        service._compose_conversation("目前正在使用的是那个种子", [], {})
    assert excinfo.value.code == AGENT_AI_TIMEOUT
    assert dead.calls == 3


def test_fit_tool_result_does_not_mutate_cached_result() -> None:
    """_fit_tool_result 不得原地修改结果: tool_cache 复用同一个 dict, 截图
    找番对同一作品二次核对(with_cover)时封面图不能因首次序列化被掏空。"""
    from ab_monitor.services.agent import _fit_tool_result

    result = {
        "ok": True,
        "subject": {"bangumi_subject_id": 1},
        "cover_image": "data:image/png;base64,AAAA",
        "_result_budget": 9_000,
    }
    snapshot = json.dumps(result, sort_keys=True)
    first = _fit_tool_result(result)
    assert "COVER_IMAGE:data:image/png;base64,AAAA" in first
    assert json.dumps(result, sort_keys=True) == snapshot
    second = _fit_tool_result(result)
    assert "COVER_IMAGE:data:image/png;base64,AAAA" in second


def test_extract_streaming_answer_decodes_json_control_escapes() -> None:
    """流式前缀提取必须覆盖全部 JSON 单字符转义, \\r\\b\\f 不能按字面输出。"""
    from ab_monitor.services.agent import _extract_streaming_answer

    decoded = _extract_streaming_answer('{"answer": "第一行\\r\\n第二行\\t\\b\\f末尾"}')
    assert decoded == "第一行\r\n第二行\t\b\f末尾"
