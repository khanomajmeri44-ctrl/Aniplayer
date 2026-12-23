from __future__ import annotations

import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, cast

from ..agents.usage import active_usage_tracker, merge_token_usage, normalize_token_usage
from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..outbound_proxy import build_outbound_opener
from .model_ports import ModelRoutes, ModelTransport
from .model_trace import record_model_trace, record_model_usage

USER_AGENT = "AniPlayer/0.1 (AutoBangumi status dashboard)"
# 单次 AI 响应体读入上限(AG-06, 2026-11-30 审查): 正常补全远低于此,
# 上限只防不可信/异常端点把进程内存读穿。
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
DEFAULT_AI_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_AI_MODEL = "deepseek-chat"
_NATIVE_SEARCH_HOST_SUFFIXES = (
    "dashscope.aliyuncs.com",
    "dashscope-intl.aliyuncs.com",
)


def base_url_supports_native_search(base_url: str) -> bool:
    """Return True only for providers that natively execute OpenAI-compat ``enable_search``."""
    try:
        host = (urllib.parse.urlparse(str(base_url or "").strip()).hostname or "").strip().lower()
    except Exception:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _NATIVE_SEARCH_HOST_SUFFIXES)


class OpenAICompatClient:
    # Thinking models spend the same completion budget on hidden reasoning
    # before emitting any visible content, so the requested max_tokens needs
    # generous headroom.  Measured on deepseek thinking variants: a routine
    # intent-parse prompt can reason for 1500-3300+ tokens; the old 2.5x
    # multiplier (600 -> 1500) truncated reasoning, returned finish_reason=
    # "length" with an empty content, and surfaced as "模型不可用".
    # The ceiling stays below the common 8192 provider output cap.
    THINKING_BUDGET_MULTIPLIER = 6
    THINKING_BUDGET_CEILING = 8_000
    # GLM-5.3/4.7 force thinking on and reject thinking.type=disabled. Their
    # default reasoning can consume a JSON task's whole max_tokens and leave
    # content empty; budget headroom (and low effort where supported) keeps
    # room for the answer. reasoning_effort is documented for GLM-5.2+ only.
    FORCED_THINKING_PREFIXES = ("glm-5.3", "glm-4.7")
    REASONING_EFFORT_PREFIXES = ("glm-5.3",)
    FORCED_THINKING_HEADROOM = 6_000
    FORCED_THINKING_CEILING = 16_000

    # 主模型不可用时允许切换的错误类别: 网络/超时、鉴权/欠费、限流、5xx。
    FAILOVER_ERROR_MARKERS = (
        "ai http 401", "ai http 402", "ai http 403", "ai http 408", "ai http 429",
        "ai http 500", "ai http 502", "ai http 503", "ai http 504",
        "rate limit", "timed out", "temporarily unavailable", "connection reset", "unexpected_eof",
    )

    def __init__(self, settings: dict[str, Any], proxy: str | None = None, *, routes: ModelRoutes | None = None,
                 execution: ExecutionControl | None = None, trace: Callable[[str], None] = record_model_trace,
                 fallback_factory: Callable[[dict[str, Any]], OpenAICompatClient] | None = None) -> None:
        self.initial_proxy = proxy
        self.routes = routes
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.trace = trace
        self.fallback_factory = fallback_factory
        ai = cast(dict[str, Any], settings.get("ai")) if isinstance(settings.get("ai"), dict) else {}
        self.enabled = bool(ai.get("enabled") and ai.get("api_key"))
        self.base_url = str(ai.get("base_url") or DEFAULT_AI_BASE_URL).rstrip("/")
        self.model = str(ai.get("model") or DEFAULT_AI_MODEL)
        self.api_key = str(ai.get("api_key") or "")
        self.use_proxy = ai.get("use_proxy")
        self.proxy = str(proxy or "").strip() or None
        self.opener: ModelTransport = build_outbound_opener(self.proxy)
        self.direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # 备用 AI: 有序 providers 列表(0 号=主 AI, 其余按优先级递补), 嵌套
        # 构建链式客户端(内层不含已消费的头部, 递归自然终止)。未配置 providers
        # 的旧数据回落到 fallback_enabled + fallback_* 单备用字段。
        providers: list[dict[str, Any]] = []
        for entry in ai.get("providers") or []:
            if not isinstance(entry, dict):
                continue
            if not entry.get("enabled", True):
                continue
            base_url = str(entry.get("base_url") or "").strip()
            api_key = str(entry.get("api_key") or "")
            if not base_url or not api_key:
                continue
            providers.append({
                "base_url": base_url,
                "model": str(entry.get("model") or "").strip() or DEFAULT_AI_MODEL,
                "api_key": api_key,
                "use_proxy": entry.get("use_proxy"),
            })
        self.fallback: OpenAICompatClient | None = None
        if providers:
            head = providers[0]
            self.enabled = True
            self.base_url = head["base_url"]
            self.model = head["model"]
            self.api_key = head["api_key"]
            self.use_proxy = head.get("use_proxy")
            if len(providers) > 1:
                self.fallback = self._new_fallback(
                    {"ai": {"enabled": True, "base_url": head["base_url"], "model": head["model"], "api_key": head["api_key"], "providers": providers[1:]}},
                )
        elif (
            ai.get("fallback_enabled")
            and str(ai.get("fallback_base_url") or "").strip()
            and str(ai.get("fallback_api_key") or "").strip()
        ):
            self.fallback = self._new_fallback(
                {
                    "ai": {
                        "enabled": True,
                        "base_url": str(ai.get("fallback_base_url") or "").strip().rstrip("/"),
                        "model": str(ai.get("fallback_model") or "").strip() or DEFAULT_AI_MODEL,
                        "api_key": str(ai.get("fallback_api_key") or "").strip(),
                    }
                },
            )

        if routes is not None:
            self.proxy, self.opener = routes.resolve(self.base_url, self.use_proxy)

    def _new_fallback(self, settings: dict[str, Any]) -> OpenAICompatClient:
        if self.fallback_factory is not None:
            return self.fallback_factory(settings)
        return OpenAICompatClient(settings, proxy=self.initial_proxy, routes=self.routes,
                                  execution=self.execution, trace=self.trace)

    def available(self) -> bool:
        if self.enabled and self.api_key and self.model and self.base_url:
            return True
        return bool(self.fallback is not None and self.fallback.available())

    def _failover_client(self, exc: BaseException) -> OpenAICompatClient | None:
        """主模型本次调用失败时返回备用客户端; 仅对可切换的错误类别。"""
        if self.fallback is None or not self.fallback.available():
            return None
        if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ssl.SSLError)):
            return self.fallback
        message = str(exc).lower()
        if any(marker in message for marker in self.FAILOVER_ERROR_MARKERS):
            return self.fallback
        return None

    def _request_chat(self, body: dict[str, Any], *, timeout: float = 45) -> dict[str, Any]:
        tracker = active_usage_tracker()
        if tracker and tracker.before_request:
            tracker.before_request()
        endpoint = self.base_url.rstrip("/") + "/chat/completions"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        # An explicitly selected proxy is a routing/privacy boundary.
        # Failure must remain on that route, including the fallback model.
        openers = [self.opener]
        raw = ""
        last_exc: BaseException | None = None
        for opener in openers:
            req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
            try:
                self.execution.checkpoint()
                with opener.open(req, timeout=timeout) as resp:
                    raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
                    if len(raw_bytes) > _MAX_RESPONSE_BYTES:
                        raise ValueError("AI 响应超过大小上限")
                    raw = raw_bytes.decode("utf-8", "replace")
                    self.execution.checkpoint()
                self.execution.checkpoint()
                last_exc = None
                break
            except InterruptedError:
                raise
            except urllib.error.HTTPError as exc:
                try:
                    raw = exc.read(_MAX_RESPONSE_BYTES + 1).decode("utf-8", "replace")
                    self.execution.checkpoint()
                finally:
                    exc.close()
                self.execution.checkpoint()
                logging.getLogger("ab_monitor.ai").warning(
                    "AI HTTP %s", exc.code
                )
                # Keep the upstream body out of the exception message (it may contain
                # internal URLs/proxy/account details echoed to end users), but preserve
                # the downgrade keywords that _request_chat_compatible matches on.
                message = f"AI HTTP {exc.code}"
                lowered_raw = raw.lower()
                for keyword in ("temperature", "enable_search", "search_options", "response_format",
                                "enable_thinking", "reasoning_effort", "thinking", "stream_options"):
                    if keyword in lowered_raw:
                        message += f" unsupported_parameter={keyword}"
                raise ValueError(message) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ssl.SSLError) as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("AI response must be a JSON object")
        # 记录本线程最近一次实际成功的模型(备用切换后即备用模型), 供对话标注。
        usage = normalize_token_usage(value.get("usage"))
        if usage is not None:
            record_model_usage(usage, model=self.model)
        self.execution.commit(lambda: self.trace(self.model))
        return value

    def _request_chat_compatible(
        self,
        body: dict[str, Any],
        *,
        allow_response_format_fallback: bool = False,
        optional_fields: tuple[str, ...] = (),
        timeout: float = 45,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Retry only request-body options explicitly rejected by a provider."""
        current = dict(body)
        for _attempt in range(3):
            try:
                try:
                    return self._request_chat(current, timeout=timeout), current
                except TypeError as exc:
                    if "timeout" not in str(exc).lower():
                        raise
                    return self._request_chat(current), current
            except ValueError as exc:
                message = str(exc).lower()
                parameter_error = "ai http 400" in message or "ai http 422" in message
                if parameter_error and "temperature" in current and "temperature" in message:
                    current = dict(current)
                    current.pop("temperature", None)
                    continue
                rejected_optional = next(
                    (field for field in optional_fields if field in current and field.lower() in message),
                    "",
                )
                if parameter_error and rejected_optional:
                    current = dict(current)
                    current.pop(rejected_optional, None)
                    continue
                if parameter_error and allow_response_format_fallback and "response_format" in current:
                    current = dict(current)
                    current.pop("response_format", None)
                    continue
                raise
        raise ValueError("AI request options are not supported by this model")

    def parse_json_content(self, content: str) -> dict[str, Any]:
        content = (content or "").strip()
        if not content:
            raise ValueError("AI response is empty")
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        try:
            value = json.loads(content)
        except json.JSONDecodeError:
            start = content.find("{")
            end = content.rfind("}")
            if start < 0 or end <= start:
                raise
            value = json.loads(content[start : end + 1])
        if not isinstance(value, dict):
            raise ValueError("AI JSON response must be an object")
        return value

    def supports_native_search(self) -> bool:
        return base_url_supports_native_search(self.base_url)

    def chat_json(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 900,
        *,
        enable_search: bool = False,
        require_search: bool = False,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            return self._chat_json_impl(
                messages,
                max_tokens,
                enable_search=enable_search,
                require_search=require_search,
                enable_thinking=enable_thinking,
                timeout=timeout,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            self.execution.checkpoint()
            fallback = self._failover_client(exc)
            if fallback is None:
                raise
            logging.getLogger("ab_monitor.ai").warning(
                "AI primary unavailable (%s), failing over to fallback model %s",
                type(exc).__name__, fallback.model,
            )
            return fallback.chat_json(
                messages,
                max_tokens,
                enable_search=enable_search,
                require_search=require_search,
                enable_thinking=enable_thinking,
                timeout=timeout,
            )

    def _forces_thinking(self) -> bool:
        return self.model.lower().startswith(self.FORCED_THINKING_PREFIXES)

    def _json_token_budget(self, requested: int, *, enable_thinking: bool, forced_thinking: bool) -> int:
        requested = int(requested)
        if enable_thinking:
            budget = requested * self.THINKING_BUDGET_MULTIPLIER
            if forced_thinking:
                # 强制思考模型的 max effort 会吃掉意图解析的 600*6 额度;
                # 低档推理 + 与普通 JSON 任务相同的正文余量。
                budget = max(budget, requested + self.FORCED_THINKING_HEADROOM, 8_000)
                return min(self.FORCED_THINKING_CEILING, budget)
            return min(self.THINKING_BUDGET_CEILING, budget)
        if forced_thinking:
            return min(self.FORCED_THINKING_CEILING,
                       max(requested + self.FORCED_THINKING_HEADROOM, 8_000))
        return min(16_000, requested)

    def _tool_token_budget(self, requested: int, *, enable_thinking: bool) -> int:
        requested = int(requested)
        if self._forces_thinking():
            budget = requested * (self.THINKING_BUDGET_MULTIPLIER if enable_thinking else 1)
            budget = max(budget, requested + self.FORCED_THINKING_HEADROOM, 8_000)
            return min(self.FORCED_THINKING_CEILING, budget)
        if enable_thinking:
            return min(self.THINKING_BUDGET_CEILING, requested * self.THINKING_BUDGET_MULTIPLIER)
        return min(16_000, requested)

    def _tool_thinking_fields(self, *, enable_thinking: bool) -> dict[str, Any]:
        if self._forces_thinking():
            # GLM-5.3/4.7 强制思考且不接受关闭; 工具轮用 low 避免每轮
            # max effort 拖到 45s+ / 空正文。enable_thinking 对这类模型无意义。
            return {"reasoning_effort": "low"} if self.model.lower().startswith(
                self.REASONING_EFFORT_PREFIXES
            ) else {}
        return {"enable_thinking": True} if enable_thinking else {}

    def _chat_json_impl(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 900,
        *,
        enable_search: bool = False,
        require_search: bool = False,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if not self.available():
            raise ValueError("AI API is not configured")
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url is invalid")
        forced_thinking = self._forces_thinking()
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.6 if enable_thinking else 0,
            # Thinking tokens draw from the same completion budget on several
            # OpenAI-compatible providers; keep room for the final answer.
            "max_tokens": self._json_token_budget(max_tokens, enable_thinking=enable_thinking,
                                                  forced_thinking=forced_thinking),
        }
        if enable_thinking and not forced_thinking:
            body["enable_thinking"] = True
        if self.model.lower().startswith(self.REASONING_EFFORT_PREFIXES):
            # 强制思考模型无法关闭思考; 低档推理仍留出足够额度给正文。
            # 即使调用方要求 thinking, 也只能用 low (GLM-5.3 的 max 会吃光额度)。
            body["reasoning_effort"] = "low"
        if not self.model.lower().startswith("glm-"):
            body["response_format"] = {"type": "json_object"}
        optional_fields = [] if require_search else ["enable_search"]
        if "enable_thinking" in body:
            optional_fields.append("enable_thinking")
        if "reasoning_effort" in body:
            optional_fields.append("reasoning_effort")
        if enable_search:
            if require_search and not self.supports_native_search():
                raise ValueError("当前模型提供商不支持原生联网搜索")
            body["enable_search"] = True
            if base_url_supports_native_search(self.base_url):
                body["search_options"] = {
                    "forced_search": True,
                    "search_strategy": "max",
                }
                optional_fields.append("search_options")
        payload, accepted_body = self._request_chat_compatible(
            body,
            allow_response_format_fallback=True,
            optional_fields=tuple(optional_fields),
            timeout=timeout or 45,
        )
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            raise ValueError("AI response has no choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if (content is None or content == "" or content == []) and "response_format" in accepted_body:
            fallback_body = dict(accepted_body)
            fallback_body.pop("response_format", None)
            payload, accepted_body = self._request_chat_compatible(fallback_body, timeout=timeout or 45)
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if not choices:
                raise ValueError("AI response has no choices")
            message = choices[0].get("message") or {}
            content = message.get("content")
        if not str(content or "").strip() and str(choices[0].get("finish_reason") or "") == "length":
            # Reasoning consumed the whole budget before any visible content;
            # retry once with a doubled ceiling instead of reporting the
            # model unavailable.
            retry_body = dict(accepted_body)
            retry_body["max_tokens"] = min(
                self.FORCED_THINKING_CEILING if self._forces_thinking() else self.THINKING_BUDGET_CEILING,
                max(1, int(retry_body.get("max_tokens") or 0)) * 2,
            )
            payload, _retry_body = self._request_chat_compatible(
                retry_body,
                allow_response_format_fallback=True,
                timeout=timeout or 45,
            )
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if not choices:
                raise ValueError("AI response has no choices")
            message = choices[0].get("message") or {}
            content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or part.get("content") or "")
                if isinstance(part, dict)
                else str(part)
                for part in content
            )
        return self.parse_json_content(str(content or ""))

    def chat_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1_400,
        *,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            return self._chat_tools_impl(messages, tools, max_tokens, enable_thinking=enable_thinking, timeout=timeout)
        except InterruptedError:
            raise
        except Exception as exc:
            self.execution.checkpoint()
            fallback = self._failover_client(exc)
            if fallback is None:
                raise
            logging.getLogger("ab_monitor.ai").warning(
                "AI primary unavailable (%s), failing over to fallback model %s for tool call",
                type(exc).__name__, fallback.model,
            )
            return fallback.chat_tools(messages, tools, max_tokens, enable_thinking=enable_thinking, timeout=timeout)

    def _chat_tools_impl(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1_400,
        *,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """One OpenAI-compatible function-calling round.

        Returns the raw assistant message (content and/or tool_calls) so the
        caller can loop: append tool results, call again, until the model
        answers without requesting tools. Rejected tool support is a hard
        error (the caller falls back to the legacy pipeline).
        """
        if not self.available():
            raise ValueError("AI API is not configured")
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url is invalid")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.6 if enable_thinking else 0.2,
            "max_tokens": self._tool_token_budget(max_tokens, enable_thinking=enable_thinking),
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        body.update(self._tool_thinking_fields(enable_thinking=enable_thinking))
        optional_fields: tuple[str, ...] = ("temperature",)
        if "enable_thinking" in body:
            optional_fields += ("enable_thinking",)
        if "reasoning_effort" in body:
            optional_fields += ("reasoning_effort",)
        payload, accepted_body = self._request_chat_compatible(body, optional_fields=optional_fields, timeout=timeout or 45)
        usage = normalize_token_usage(payload.get("usage"))
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            raise ValueError("AI response has no choices")
        message = choices[0].get("message") or {}
        if not isinstance(message, dict):
            raise ValueError("AI response message is invalid")
        if message.get("tool_calls"):
            return {**message, "_usage": usage} if usage else message
        content = message.get("content")
        if not str(content or "").strip() and str(choices[0].get("finish_reason") or "") == "length":
            # Reasoning consumed the whole budget before the final answer;
            # retry once with a doubled ceiling (a tool-call round never
            # reaches this branch, so loop semantics stay intact).
            retry_body = dict(accepted_body)
            retry_body["max_tokens"] = min(
                self.FORCED_THINKING_CEILING if self._forces_thinking() else self.THINKING_BUDGET_CEILING,
                max(1, int(retry_body.get("max_tokens") or 0)) * 2,
            )
            payload, _retry_body = self._request_chat_compatible(retry_body, optional_fields=optional_fields, timeout=timeout or 45)
            usage = merge_token_usage(usage, payload.get("usage"))
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if not choices:
                raise ValueError("AI response has no choices")
            message = choices[0].get("message") or {}
            if not isinstance(message, dict):
                raise ValueError("AI response message is invalid")
            if message.get("tool_calls"):
                return {**message, "_usage": usage} if usage else message
            content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or part.get("content") or "")
                if isinstance(part, dict)
                else str(part)
                for part in content
            )
            message = dict(message)
            message["content"] = content
        return {**message, "_usage": usage} if usage else message

    def chat_tools_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1_400,
        *,
        enable_thinking: bool = False,
        on_delta: Callable[[str], None] | None = None,
        on_tool_delta: Callable[[str, str], None] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """chat_tools 的流式版本: 内容增量实时回调 on_delta(累计文本)。

        语义与 chat_tools 完全一致(返回含拼接后 tool_calls 的完整 assistant
        message)。任何流式失败(供应商不支持 stream/网络中断/空流)都自动回退
        到非流式 chat_tools——后者自带备用 AI 故障切换, 行为永不劣化。
        """
        started = time.monotonic()
        try:
            return self._chat_tools_stream_impl(messages, tools, max_tokens, enable_thinking=enable_thinking, on_delta=on_delta, on_tool_delta=on_tool_delta, timeout=timeout)
        except InterruptedError:
            raise
        except Exception as exc:
            self.execution.checkpoint()
            from ..agents.model_calls import context_overflow_error

            if context_overflow_error(exc):
                raise
            logging.getLogger("ab_monitor.ai").info(
                "AI streaming unavailable (%s), falling back to non-stream call", type(exc).__name__,
            )
            fallback_timeout = timeout
            if timeout is not None:
                elapsed = time.monotonic() - started
                if elapsed >= 0.05:
                    fallback_timeout = max(1.0, round(timeout - elapsed, 2))
            return self.chat_tools(messages, tools, max_tokens, enable_thinking=enable_thinking, timeout=fallback_timeout)

    def _chat_tools_stream_impl(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 1_400,
        *,
        enable_thinking: bool = False,
        on_delta: Callable[[str], None] | None = None,
        on_tool_delta: Callable[[str, str], None] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if not self.available():
            raise ValueError("AI API is not configured")
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url is invalid")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.6 if enable_thinking else 0.2,
            "max_tokens": self._tool_token_budget(max_tokens, enable_thinking=enable_thinking),
            "stream": True,
            # GLM v4/Coding Plan 与主流 OpenAI-compat 供应商均支持流式末包返回 usage;
            # 若遇旧网关 400/422 拒收 stream_options, 下方会自动去掉该字段重试流式。
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        body.update(self._tool_thinking_fields(enable_thinking=enable_thinking))
        endpoint = self.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        active_ui_stream_index: int | None = None
        stream_usage: dict[str, int] | None = None
        self.execution.checkpoint()

        def _open_stream(req_body: dict[str, Any]) -> Any:
            tracker = active_usage_tracker()
            if tracker and tracker.before_request:
                tracker.before_request()
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(req_body, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            return self.opener.open(req, timeout=timeout or 120)

        try:
            resp_ctx = _open_stream(body)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read(8_192).decode("utf-8", "replace").lower()
            except Exception:
                err_body = ""
            if exc.code in {400, 422} and "stream_options" in body and (
                "stream_options" in err_body or "include_usage" in err_body or "unknown" in err_body or "unrecognized" in err_body
            ):
                exc.close()
                fallback_body = dict(body)
                fallback_body.pop("stream_options", None)
                resp_ctx = _open_stream(fallback_body)
            else:
                raise

        try:
            with resp_ctx as resp:
                lines = iter(resp)
                while True:
                    self.execution.checkpoint()
                    try:
                        raw_line = next(lines)
                    except StopIteration:
                        break
                    self.execution.checkpoint()
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    payload_text = line[5:].strip()
                    if payload_text == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload_text)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk, dict):
                        chunk_usage = normalize_token_usage(chunk.get("usage"))
                        if chunk_usage is not None:
                            stream_usage = chunk_usage
                    choices = chunk.get("choices") if isinstance(chunk, dict) else None
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content")
                    if reasoning:
                        reasoning_parts.append(str(reasoning))
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(str(piece))
                        if on_delta:
                            try:
                                on_delta("".join(content_parts))
                            except InterruptedError:
                                raise
                            except Exception:
                                pass
                    for fragment in delta.get("tool_calls") or []:
                        try:
                            index = int(fragment.get("index") or 0)
                        except (TypeError, ValueError):
                            index = 0
                        slot = tool_calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        if fragment.get("id"):
                            slot["id"] = str(fragment["id"])
                        function = fragment.get("function") or {}
                        if function.get("name"):
                            slot["function"]["name"] = str(function["name"])
                        if function.get("arguments"):
                            slot["function"]["arguments"] += str(function["arguments"])
                            if on_tool_delta and slot["function"]["name"] == "render_ui":
                                if active_ui_stream_index is None:
                                    active_ui_stream_index = index
                                if index == active_ui_stream_index:
                                    try:
                                        on_tool_delta("render_ui", slot["function"]["arguments"])
                                    except InterruptedError:
                                        raise
                                    except Exception:
                                        pass
        finally:
            if stream_usage is not None:
                record_model_usage(stream_usage, model=self.model)
        self.execution.checkpoint()
        self.execution.commit(lambda: self.trace(self.model))
        message: dict[str, Any] = {}
        if content_parts:
            message["content"] = "".join(content_parts)
        if reasoning_parts:
            message["reasoning_content"] = "".join(reasoning_parts)
        if tool_calls:
            message["tool_calls"] = [tool_calls[index] for index in sorted(tool_calls)]
        if stream_usage is not None:
            message["_usage"] = stream_usage
        return message

    def test_chat(self) -> dict[str, Any]:
        if not self.available():
            raise ValueError("AI API is not configured")
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("AI base_url is invalid")
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "You are a connectivity test endpoint. Reply briefly."},
                {"role": "user", "content": "请回复 pong"},
            ],
            "temperature": 0,
            "max_tokens": 64,
        }
        payload, _accepted_body = self._request_chat_compatible(body)
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not choices:
            raise ValueError("AI response has no choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or part.get("content") or "")
                if isinstance(part, dict)
                else str(part)
                for part in content
            )
        content_text = str(content or "").strip()
        if not content_text:
            reasoning = message.get("reasoning_content")
            content_text = str(reasoning or "").strip()
        if not content_text:
            finish = choices[0].get("finish_reason")
            if finish:
                content_text = f"finish_reason={finish}"
        if not content_text:
            raise ValueError("AI response is empty")
        return {"content": content_text[:500]}
