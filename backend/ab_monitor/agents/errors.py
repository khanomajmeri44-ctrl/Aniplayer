"""Stable user-facing error codes for Agent AI failures.

The agent must not hide an AI failure behind a deterministic recommendation or
a canned answer.  Every failure gets a stable code that the web, Android, iOS
and task pages can display; upstream provider details stay in logs only.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .model_calls import context_overflow_error

AGENT_AI_UNAVAILABLE = "AGENT_AI_UNAVAILABLE"
AGENT_AI_AUTH = "AGENT_AI_AUTH"
AGENT_AI_BALANCE = "AGENT_AI_BALANCE"
AGENT_AI_RATE_LIMIT = "AGENT_AI_RATE_LIMIT"
AGENT_AI_TIMEOUT = "AGENT_AI_TIMEOUT"
AGENT_AI_INVALID_RESPONSE = "AGENT_AI_INVALID_RESPONSE"
AGENT_AI_CONTEXT_OVERFLOW = "AGENT_AI_CONTEXT_OVERFLOW"
AGENT_AI_FAILED = "AGENT_AI_FAILED"
AGENT_COMPLETION_UNVERIFIED = "AGENT_COMPLETION_UNVERIFIED"
AGENT_INTERRUPTED = "AGENT_INTERRUPTED"
AGENT_INCOMPLETE = "AGENT_INCOMPLETE"
AGENT_INTERNAL = "AGENT_INTERNAL"

_MESSAGES = {
    AGENT_AI_UNAVAILABLE: "AI 服务暂时不可用，本次请求未执行。请稍后重试。",
    AGENT_AI_AUTH: "AI 服务鉴权失败，本次请求未执行。请联系管理员检查模型配置。",
    AGENT_AI_BALANCE: "AI 服务余额不足，本次请求未执行。请联系管理员充值。",
    AGENT_AI_RATE_LIMIT: "AI 服务当前请求繁忙，本次请求未执行。请稍后重试。",
    AGENT_AI_TIMEOUT: "AI 服务响应超时，本次请求未执行。请稍后重试。",
    AGENT_AI_INVALID_RESPONSE: "AI 返回结果无法解析，本次请求未执行。请稍后重试。",
    AGENT_AI_CONTEXT_OVERFLOW: "对话上下文过长，已压缩后重试仍无法完成。请缩小问题范围后重试。",
    AGENT_AI_FAILED: "AI 执行失败，本次请求未执行。请稍后重试。",
    AGENT_COMPLETION_UNVERIFIED: "回答未通过完成校验，未找到对应操作证据。请补充说明或重试。",
    AGENT_INTERRUPTED: "上次运行在工具执行中中断，可能已产生副作用，请人工核对后再试。",
    AGENT_INCOMPLETE: "任务尚未完成，已达到执行预算。已完成的操作会保留，可继续对话续做。",
    AGENT_INTERNAL: "服务内部错误，本次请求未执行。请稍后重试。",
}


class AgentAIError(RuntimeError):
    """A classified Agent failure carrying the user-visible code."""

    def __init__(self, code: str, message: str = "", *, detail: str = "") -> None:
        self.code = code
        self.user_message = message or _MESSAGES.get(code, _MESSAGES[AGENT_AI_FAILED])
        self.detail = detail
        super().__init__(self.user_message)


def user_message(code: str) -> str:
    return _MESSAGES.get(code, _MESSAGES[AGENT_AI_FAILED])


def format_error(code: str, message: str = "") -> str:
    text = message or user_message(code)
    return f"错误码 {code}：{text}"


def _lower(exc: BaseException) -> str:
    return f"{type(exc).__name__} {exc}".lower()


def classify_ai_exception(exc: BaseException, *, default: str = AGENT_AI_FAILED) -> AgentAIError:
    if isinstance(exc, AgentAIError):
        return exc
    text = _lower(exc)
    if any(marker in text for marker in ("arrearage", "overdue", "402", "insufficient balance", "余额", "欠费")):
        code = AGENT_AI_BALANCE
    elif any(marker in text for marker in ("401", "403", "unauthorized", "forbidden", "api key", "api_key", "api-key", "bearer", "鉴权", "认证")):
        code = AGENT_AI_AUTH
    elif any(marker in text for marker in ("429", "rate limit", "too many requests", "繁忙", "限流")):
        code = AGENT_AI_RATE_LIMIT
    elif isinstance(exc, (TimeoutError, ConnectionError, OSError)) or any(
        marker in text for marker in ("timed out", "timeout", "connection", "网络", "连接")
    ):
        code = AGENT_AI_TIMEOUT
    elif context_overflow_error(exc) or any(marker in text for marker in ("上下文",)):
        # 与 model_calls._OVERFLOW_PATTERN 同源: 错误码分类与重试压缩判定
        # 必须一致(死字面量 "超过.*上下文" 已造成两层判定分叉)。
        code = AGENT_AI_CONTEXT_OVERFLOW
    elif isinstance(exc, (json.JSONDecodeError, ValueError)) and any(
        marker in text for marker in ("json", "parse", "解析", "格式", "empty", "为空")
    ):
        code = AGENT_AI_INVALID_RESPONSE
    else:
        code = default
    return AgentAIError(code, detail=f"{type(exc).__name__}: {str(exc)[:300]}")


def code_from_warning(warning: str) -> str:
    # B1 雷区:标记集扩充英文词(保留中文词)——上游错误文案语言不定,
    # 分类不得因本地化/上游改版漏判。
    text = str(warning or "")
    if any(marker in text for marker in ("余额", "欠费", "balance", "arrear", "insufficient")):
        return AGENT_AI_BALANCE
    if any(marker in text for marker in ("鉴权", "认证", "unauthorized", "forbidden", "api key", "api_key", "auth")):
        return AGENT_AI_AUTH
    if any(marker in text for marker in ("繁忙", "限流", "rate limit", "too many requests", "busy")):
        return AGENT_AI_RATE_LIMIT
    if any(marker in text for marker in ("网络", "连接", "超时", "network", "connection", "timeout")):
        return AGENT_AI_TIMEOUT
    if any(marker in text for marker in ("上下文", "context length", "context window", "too many tokens", "token 超")):
        return AGENT_AI_CONTEXT_OVERFLOW
    if any(marker in text for marker in ("解析", "格式", "parse", "format", "json")):
        return AGENT_AI_INVALID_RESPONSE
    return AGENT_AI_UNAVAILABLE


def error_result(error: AgentAIError, *, steps: list[dict[str, Any]] | None = None,
                 activity: list[dict[str, Any]] | None = None,
                 operations: list[dict[str, Any]] | None = None,
                 stages: list[dict[str, Any]] | None = None,
                 answer: str = "", partial: bool = False) -> dict[str, Any]:
    result = {
        "error_code": error.code,
        "error_message": error.user_message,
        "steps": steps or [],
        "log": activity or [],
        "operations": operations or [],
        "stages": stages or [],
        "partial": partial or bool(operations),
        "generated_at": time.time(),
    }
    if answer:
        result["answer"] = answer
    return result
