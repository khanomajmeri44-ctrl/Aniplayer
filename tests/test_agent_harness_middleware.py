from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ab_monitor.agents.harness import (
    ToolCircuitBreaker,
    partition_execution_batches,
    validate_tool_arguments,
)
from ab_monitor.agents.middleware import (
    ARCHIVED_TOOL_PREFIX,
    compact_conversation,
    estimate_conversation_chars,
    patch_dangling_tool_calls,
)
from ab_monitor.agents.model_calls import (
    agent_llm_call,
    compute_retry_delay,
    context_overflow_error,
    extract_retry_after,
    retryable_ai_error,
)
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService
from agent_test_support import AutonomousMonitor, FakeLegacy, runtime_with_jobs


def test_patch_dangling_tool_calls_repairs_missing_replies_blank_ids_and_orphans() -> None:
    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "tool_call_id": "orphan-0", "content": "stray"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "search_bangumi", "arguments": "{}"}},
                {"id": "", "type": "function", "function": {"name": "search_mikan", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok":true}'},
        {"role": "tool", "tool_call_id": "unknown-9", "content": "extra"},
        {"role": "user", "content": "继续"},
    ]

    repairs = patch_dangling_tool_calls(conversation)
    assert repairs >= 3
    # No orphan tool replies remain; assistant has 2 distinct non-empty IDs followed by 2 matching tool replies.
    assert [m["role"] for m in conversation] == ["system", "assistant", "tool", "tool", "user"]
    call_ids = [c["id"] for c in conversation[1]["tool_calls"]]
    assert len(set(call_ids)) == 2 and all(call_ids)
    assert conversation[2]["tool_call_id"] == call_ids[0]
    assert conversation[3]["tool_call_id"] == call_ids[1]
    patched_payload = json.loads(conversation[3]["content"])
    assert patched_payload["ok"] is False and patched_payload["patched"] is True
    # Idempotent on repaired conversation.
    assert patch_dangling_tool_calls(conversation) == 0


def test_compact_conversation_prunes_reasoning_preserves_excluded_tools_and_shrinks_overflow_args() -> None:
    big_ui_args = json.dumps({"document": {"version": 1, "title": "x" * 6_000}}, ensure_ascii=False)
    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "思" * 4_000,
            "tool_calls": [
                {"id": "p1", "type": "function", "function": {"name": "update_plan", "arguments": "{}"}},
                {"id": "s1", "type": "function", "function": {"name": "search_bangumi", "arguments": "{}"}},
                {"id": "u1", "type": "function", "function": {"name": "render_ui", "arguments": big_ui_args}},
            ],
        },
        {"role": "tool", "tool_call_id": "p1", "content": json.dumps({"ok": True, "plan": [{"step": "查片库", "status": "completed"}]}, ensure_ascii=False)},
        {"role": "tool", "tool_call_id": "s1", "content": json.dumps({"ok": True, "total": 12, "items": [{"title": "x" * 500} for _ in range(8)]}, ensure_ascii=False)},
        {"role": "tool", "tool_call_id": "u1", "content": json.dumps({"ok": True, "title": "卡片"}, ensure_ascii=False)},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "最新思考" * 100,
            "tool_calls": [{"id": "s2", "type": "function", "function": {"name": "search_mikan", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "s2", "content": json.dumps({"ok": True, "items": [{"title": "新结果"}]}, ensure_ascii=False)},
    ]

    before = estimate_conversation_chars(conversation)
    saved = compact_conversation(conversation, budget_chars=3_000, keep_recent=1)
    assert saved > 0
    assert estimate_conversation_chars(conversation) < before
    # Older reasoning pruned; latest assistant turn keeps reasoning_content.
    assert "reasoning_content" not in conversation[1]
    assert "reasoning_content" in conversation[5]
    # update_plan result is protected from archiving.
    assert not str(conversation[2]["content"]).startswith(ARCHIVED_TOOL_PREFIX)
    # Older search_bangumi result archived with structured summary preserving total/items_count.
    assert str(conversation[3]["content"]).startswith(ARCHIVED_TOOL_PREFIX)
    assert '"total":12' in conversation[3]["content"]
    assert '"items_count":8' in conversation[3]["content"]
    # Latest tool reply untouched.
    assert not str(conversation[6]["content"]).startswith(ARCHIVED_TOOL_PREFIX)

    # Aggressive mode (context overflow) shrinks huge historical render_ui arguments.
    saved_aggressive = compact_conversation(conversation, budget_chars=2_000, keep_recent=1, aggressive=True)
    assert saved_aggressive >= 0
    assert "_archived" in conversation[1]["tool_calls"][2]["function"]["arguments"]


def test_validate_tool_arguments_enforces_types_enums_and_safe_coercion() -> None:
    schema = {
        "type": "object",
        "properties": {
            "bangumi_id": {"type": "integer"},
            "action": {"type": "string", "enum": ["pause", "resume"]},
            "recursive": {"type": "boolean"},
            "score": {"type": "number"},
        },
        "required": ["bangumi_id", "action"],
    }

    # Missing required
    _, err = validate_tool_arguments(schema, {"action": "pause"})
    assert "bangumi_id" in err

    # Safe string coercion ("false" -> False, "42" -> 42, "8.5" -> 8.5)
    coerced, err = validate_tool_arguments(schema, {"bangumi_id": "42", "action": "pause", "recursive": "false", "score": "8.5"})
    assert err == ""
    assert coerced == {"bangumi_id": 42, "action": "pause", "recursive": False, "score": 8.5}

    # Invalid enum rejected
    _, err = validate_tool_arguments(schema, {"bangumi_id": 1, "action": "destroy"})
    assert "仅允许" in err and "pause" in err

    # Invalid integer (bool or non-numeric string) rejected
    _, err = validate_tool_arguments(schema, {"bangumi_id": True, "action": "pause"})
    assert "类型错误" in err
    _, err = validate_tool_arguments(schema, {"bangumi_id": "abc", "action": "pause"})
    assert "类型错误" in err


def test_circuit_breaker_and_read_write_partitioning() -> None:
    cb = ToolCircuitBreaker(threshold=3)
    # Validation errors never trip the circuit breaker.
    for _ in range(5):
        assert cb.record_failure("search_mikan", is_validation_error=True) is False
    assert not cb.is_open("search_mikan")

    assert cb.record_failure("search_mikan") is False
    assert cb.record_failure("search_mikan") is False
    cb.record_success("search_mikan")  # Resets streak
    assert cb.record_failure("search_mikan") is False
    assert cb.record_failure("search_mikan") is False
    assert cb.record_failure("search_mikan") is True
    assert cb.is_open("search_mikan")
    assert cb.open_tools() == ["search_mikan"]

    specs = [
        {"name": "search_bangumi"},
        {"name": "search_mikan"},
        {"name": "follow_anime"},
        {"name": "scan_media_library"},
        {"name": "list_recent_jobs"},
    ]
    effects = {
        "search_bangumi": "read",
        "search_mikan": "read",
        "follow_anime": "submit",
        "scan_media_library": "submit",
        "list_recent_jobs": "read",
    }
    batches = partition_execution_batches(specs, lambda name: effects[name])
    assert batches == [
        (True, [{"name": "search_bangumi"}, {"name": "search_mikan"}]),
        (False, [{"name": "follow_anime"}]),
        (False, [{"name": "scan_media_library"}]),
        (False, [{"name": "list_recent_jobs"}]),
    ]


def test_model_retry_helpers_overflow_regex_retry_after_and_preserved_tokens() -> None:
    assert context_overflow_error(RuntimeError("输入超过模型上下文上限"))
    assert context_overflow_error(RuntimeError("context_length_exceeded: prompt is too long"))
    assert not context_overflow_error(RuntimeError("AI HTTP 502 bad gateway"))

    assert not retryable_ai_error(RuntimeError("AI HTTP 400 invalid_request_error"))
    assert not retryable_ai_error(RuntimeError("AI HTTP 401 unauthorized"))
    assert retryable_ai_error(RuntimeError("AI HTTP 429 rate limit Retry-After: 3"))
    assert extract_retry_after(RuntimeError("AI HTTP 429 Retry-After: 4.5")) == 4.5
    assert compute_retry_delay(0, retry_after=5.0, remaining=10.0, jitter=False) == 5.0
    assert compute_retry_delay(0, retry_after=20.0, remaining=4.0, jitter=False) == 3.0

    # Stream failure falls back to chat_tools with preserved max_tokens=8000 and invokes on_retry.
    seen_tokens: list[int] = []
    retries: list[tuple[str, int, float]] = []

    class FlakyModel:
        def chat_tools_stream(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("AI HTTP 503 temporarily unavailable")

        def chat_tools(self, _messages: Any, _tools: Any, *, max_tokens: int, **_kwargs: Any) -> dict[str, Any]:
            seen_tokens.append(max_tokens)
            return {"role": "assistant", "content": '{"answer":"ok"}'}

    res = agent_llm_call(
        FlakyModel(),
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "render_ui"}}],
        stream_sink=lambda _s: None,
        wait=lambda _d: None,
        on_retry=lambda r, a, d: retries.append((r, a, d)),
    )
    assert res["content"] == '{"answer":"ok"}'
    assert seen_tokens == [8_000]
    assert len(retries) == 1


def test_service_level_circuit_breaker_and_no_auto_retry_for_low_risk_mutate(tmp_path: Path) -> None:
    """Verify circuit breaker trips on repeated upstream failures and low-risk mutate tools never auto-retry."""
    final = {"answer": "上游持续失败，已停止重试并如实汇报。", "items": []}
    exec_counts: dict[str, int] = {"search_mikan": 0, "update_my_preferences": 0}

    class ScriptedBreakerAI:
        def __init__(self) -> None:
            self.step = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            self.step += 1
            if tools and self.step == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "m-1", "type": "function", "function": {"name": "search_mikan", "arguments": json.dumps({"query": "番剧1"})}},
                        {"id": "m-2", "type": "function", "function": {"name": "search_mikan", "arguments": json.dumps({"query": "番剧2"})}},
                        {"id": "m-3", "type": "function", "function": {"name": "search_mikan", "arguments": json.dumps({"query": "番剧3"})}},
                        {"id": "b-1", "type": "function", "function": {"name": "search_bangumi", "arguments": json.dumps({"query": "轻音"})}},
                    ],
                }
            if tools and self.step == 2:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "m-4", "type": "function", "function": {"name": "search_mikan", "arguments": json.dumps({"query": "番剧4"})}},
                        {"id": "pref-1", "type": "function", "function": {"name": "update_my_preferences", "arguments": json.dumps({"danmaku_enabled": "false"})}},
                    ],
                }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = ScriptedBreakerAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._intent = lambda *_args, **_kwargs: ({  # type: ignore[method-assign]
        "local_only": False, "exclude_local": False, "conversation_only": False,
        "needs_clarification": False, "search_terms": ["测试"], "response_mode": "action",
    }, "json_plan", "")

    observed_pref_args: list[dict[str, Any]] = []

    def fake_exec(name: str, arguments: dict[str, Any], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        if name == "search_mikan":
            exec_counts["search_mikan"] += 1
            return {"ok": False, "error": "上游服务返回错误"}
        if name == "update_my_preferences":
            exec_counts["update_my_preferences"] += 1
            observed_pref_args.append(dict(arguments))
            # Return transient-looking network error; because effect=="mutate", MUST NOT auto-retry!
            return {"ok": False, "error": "connection timed out"}
        return {"ok": True}

    service._agent_exec_tool = fake_exec  # type: ignore[method-assign]
    queued = service.enqueue({"id": "owner", "username": "owner"}, "帮我关闭弹幕并搜索资源", action_key="cb-test")
    service.run_job(str(queued["job"]["id"]))

    # 4 calls attempted by model, but circuit breaker tripped after 3 -> 4th call short-circuited!
    assert exec_counts["search_mikan"] == 3
    # Mutate tool with risk="low" was called ONCE (never auto-retried on transient error) and received coerced bool False!
    assert exec_counts["update_my_preferences"] == 1
    assert observed_pref_args == [{"danmaku_enabled": False}]

    run = service.get_run(str(queued["run"]["id"]), "owner")
    assert run is not None
    harness = run["result"]["execution"]["harness"]
    assert "search_mikan" in harness["circuit_open_tools"]
