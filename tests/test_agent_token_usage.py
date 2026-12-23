"""Regression tests for per-round and total token usage tracking (GLM-first + provider-universal)."""
from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

from ab_monitor.agents.usage import (
    RunUsageTracker,
    bind_usage_tracker,
    commit_round_usage,
    format_round_usage_event,
    is_glm_endpoint,
    merge_token_usage,
    normalize_token_usage,
    reset_usage_tracker,
    sanitize_public_usage,
)
from ab_monitor.integrations.model_client import OpenAICompatClient


class _FakeHTTPResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __iter__(self):
        return iter(self._buf)

    def __enter__(self):
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


def _glm_client(opener: Any, *, model: str = "glm-5.3-flash") -> OpenAICompatClient:
    client = OpenAICompatClient(
        {
            "ai": {
                "enabled": True,
                "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
                "model": model,
                "api_key": "test-key",
            }
        }
    )
    client.opener = opener
    return client


def test_normalize_usage_supports_glm_openai_deepseek_anthropic_and_gemini() -> None:
    assert is_glm_endpoint("glm-5.3-flash", "") is True
    assert is_glm_endpoint("custom", "https://open.bigmodel.cn/api/paas/v4") is True
    assert is_glm_endpoint("deepseek-chat", "https://api.deepseek.com/v1") is False

    # GLM-5.3 / GLM-4.7 response shape with prompt cache + reasoning breakdown.
    glm = normalize_token_usage({
        "prompt_tokens": 1820,
        "completion_tokens": 640,
        "total_tokens": 2460,
        "prompt_tokens_details": {"cached_tokens": 1024},
        "completion_tokens_details": {"reasoning_tokens": 310},
    })
    assert glm == {
        "prompt_tokens": 1820,
        "completion_tokens": 640,
        "total_tokens": 2460,
        "cached_tokens": 1024,
        "reasoning_tokens": 310,
    }

    # DeepSeek prompt_cache_hit_tokens + auto-computed total.
    ds = normalize_token_usage({
        "prompt_tokens": 900,
        "completion_tokens": 250,
        "prompt_cache_hit_tokens": 400,
    })
    assert ds == {"prompt_tokens": 900, "completion_tokens": 250, "total_tokens": 1150, "cached_tokens": 400}

    # Anthropic input_tokens/output_tokens/cache_read_input_tokens.
    anth = normalize_token_usage({"input_tokens": 500, "output_tokens": 120, "cache_read_input_tokens": 200})
    assert anth == {"prompt_tokens": 500, "completion_tokens": 120, "total_tokens": 620, "cached_tokens": 200}

    # Gemini aliases.
    gem = normalize_token_usage({
        "promptTokenCount": 300,
        "candidatesTokenCount": 90,
        "thoughtsTokenCount": 40,
    })
    assert gem == {"prompt_tokens": 300, "completion_tokens": 90, "total_tokens": 390, "reasoning_tokens": 40}

    # Empty or zero payloads return None.
    assert normalize_token_usage({}) is None
    assert normalize_token_usage({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}) is None

    merged = merge_token_usage(glm, ds)
    assert merged == {
        "prompt_tokens": 2720,
        "completion_tokens": 890,
        "total_tokens": 3610,
        "cached_tokens": 1424,
        "reasoning_tokens": 310,
    }


def test_glm_streaming_captures_usage_on_final_chunk_and_empty_choices_chunk_and_retries_stream_options() -> None:
    seen_bodies: list[dict[str, Any]] = []

    class _StreamOpener:
        def open(self, req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            del timeout
            body = json.loads(req.data.decode("utf-8"))
            seen_bodies.append(body)
            # First call simulates a strict gateway rejecting stream_options with HTTP 400.
            if len(seen_bodies) == 1 and "stream_options" in body:
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(b'{"error":{"message":"unknown parameter stream_options"}}'),
                )
            sse = "\n".join([
                'data: {"choices":[{"delta":{"reasoning_content":"思考一下"},"finish_reason":null}],"usage":null}',
                'data: {"choices":[{"delta":{"content":"谷歌蓝配好了"},"finish_reason":"stop"}]}',
                'data: {"choices":[],"usage":{"prompt_tokens":1500,"completion_tokens":420,"total_tokens":1920,"prompt_tokens_details":{"cached_tokens":800},"completion_tokens_details":{"reasoning_tokens":190}}}',
                "data: [DONE]",
                "",
            ]).encode("utf-8")
            return _FakeHTTPResponse(sse)

    client = _glm_client(_StreamOpener())
    tracker = RunUsageTracker()
    tokens = bind_usage_tracker(tracker)
    try:
        tracker.begin_round(1)
        msg = client.chat_tools_stream([{"role": "user", "content": "帮我配主题"}])
        events: list[tuple[str, str]] = []
        ledger: dict[str, Any] = {}
        entry = commit_round_usage(tracker, 1, msg.get("_usage"), ledger=ledger, on_event=lambda k, t: events.append((k, t)))
    finally:
        reset_usage_tracker(tokens)

    # Sent stream_options on attempt 1, automatically stripped on retry without falling back to non-stream.
    assert "stream_options" in seen_bodies[0]
    assert "stream_options" not in seen_bodies[1]
    assert msg["content"] == "谷歌蓝配好了"
    assert msg["_usage"]["total_tokens"] == 1920
    assert msg["_usage"]["cached_tokens"] == 800
    assert msg["_usage"]["reasoning_tokens"] == 190
    # Recorded exactly once (no double counting between model_trace sink and fallback_usage).
    assert entry is not None and entry["total_tokens"] == 1920
    snap = tracker.snapshot()
    assert snap is not None
    assert snap["calls"] == 1
    assert snap["total_tokens"] == 1920
    assert len(snap["rounds"]) == 1
    assert ledger["usage"]["total_tokens"] == 1920
    assert events and events[0][0] == "usage"
    assert "第 1 轮结束" in events[0][1]
    assert "1,920" in events[0][1]
    assert "缓存 800" in events[0][1]
    assert "推理 190" in events[0][1]


def test_non_stream_glm_length_retry_merges_usage_and_multi_round_tracker_accumulates() -> None:
    calls = 0

    class _JsonOpener:
        def open(self, req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            nonlocal calls
            del req, timeout
            calls += 1
            if calls == 1:
                body = {
                    "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
                }
            else:
                body = {
                    "choices": [{"message": {"content": "最终结果"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 300, "total_tokens": 1300},
                }
            return _FakeHTTPResponse(json.dumps(body).encode("utf-8"))

    client = _glm_client(_JsonOpener())
    tracker = RunUsageTracker()
    tokens = bind_usage_tracker(tracker)
    try:
        # Round 1 via fallback mock usage (no OpenAICompatClient).
        tracker.begin_round(1)
        commit_round_usage(
            tracker,
            1,
            {"prompt_tokens": 600, "completion_tokens": 150, "total_tokens": 750},
        )
        # Round 2 via real OpenAICompatClient with length retry (2 HTTP calls merged).
        tracker.begin_round(2)
        msg = client.chat_tools([{"role": "user", "content": "继续"}])
        events: list[tuple[str, str]] = []
        commit_round_usage(tracker, 2, msg.get("_usage"), on_event=lambda k, t: events.append((k, t)))
    finally:
        reset_usage_tracker(tokens)

    assert msg["_usage"]["total_tokens"] == 2800
    snap = tracker.snapshot()
    assert snap is not None
    assert snap["total_tokens"] == 3550
    assert snap["prompt_tokens"] == 2600
    assert snap["completion_tokens"] == 950
    assert len(snap["rounds"]) == 2
    assert events and "本次累计 3,550" in events[0][1]
    public = sanitize_public_usage(snap)
    assert public is not None and public["total_tokens"] == 3550 and len(public["rounds"]) == 2
    assert "第 2 轮结束" in format_round_usage_event(2, public["rounds"][1], cumulative=public)
