"""Stable agent AI error-code contract."""

from __future__ import annotations

from ab_monitor.agents.errors import (
    AGENT_AI_AUTH,
    AGENT_AI_BALANCE,
    AGENT_AI_INVALID_RESPONSE,
    AGENT_AI_RATE_LIMIT,
    AGENT_AI_TIMEOUT,
    AGENT_INTERNAL,
    AgentAIError,
    classify_ai_exception,
    code_from_warning,
    error_result,
    format_error,
)


def test_classifier_maps_provider_failures_to_stable_user_codes() -> None:
    assert classify_ai_exception(TimeoutError("timed out")).code == AGENT_AI_TIMEOUT
    assert classify_ai_exception(RuntimeError("HTTP 429 rate limit")).code == AGENT_AI_RATE_LIMIT
    assert classify_ai_exception(RuntimeError("HTTP 402 insufficient balance")).code == AGENT_AI_BALANCE
    assert classify_ai_exception(RuntimeError("401 unauthorized api_key=sk-x")).code == AGENT_AI_AUTH
    assert classify_ai_exception(ValueError("invalid json parse")).code == AGENT_AI_INVALID_RESPONSE
    assert classify_ai_exception(RuntimeError("unexpected bug"), default=AGENT_INTERNAL).code == AGENT_INTERNAL


def test_warning_mapping_and_user_format_include_the_code() -> None:
    assert code_from_warning("AI 模型账户余额不足（欠费）") == AGENT_AI_BALANCE
    assert code_from_warning("AI 模型鉴权失败") == AGENT_AI_AUTH
    assert code_from_warning("AI 模型当前请求繁忙") == AGENT_AI_RATE_LIMIT
    text = format_error(AGENT_AI_TIMEOUT)
    assert "错误码 AGENT_AI_TIMEOUT" in text


def test_error_result_is_structured_and_has_no_answer_or_items() -> None:
    error = AgentAIError(AGENT_AI_AUTH)
    result = error_result(error, steps=[{"id": "understand", "status": "completed"}], activity=[{"kind": "info", "text": "x"}])
    assert result["error_code"] == AGENT_AI_AUTH
    assert result["error_message"] == error.user_message
    assert result["steps"][0]["id"] == "understand"
    assert "answer" not in result
    assert "items" not in result
