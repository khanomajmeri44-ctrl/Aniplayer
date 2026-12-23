"""Model capability adaptation without runtime state initialization."""
from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, EXTERNAL_EXECUTION_COMMIT, external_execution
from ..config import AppConfig
from ..integrations.capabilities import (
    LegacyModelAdapter,
)
from ..integrations.model_client import OpenAICompatClient
from ..integrations.model_trace import current_model_trace


def _probe_ai_client(client: Any) -> dict[str, Any]:
    from urllib.parse import urlsplit

    metadata = {"enabled": bool(client.enabled), "key_set": bool(client.api_key),
                "model": str(client.model), "host": str(urlsplit(client.base_url).hostname or ""),
                "proxy_set": bool(client.proxy)}
    try:
        value = client.chat_json([
            {"role": "system", "content": "Only output a JSON object."},
            {"role": "user", "content": "Return JSON with ok set to true."},
        ], max_tokens=80)
        return {"metadata": metadata, "success": True, "value": value}
    except Exception as exc:
        # Provider error text can contain keys/headers; diagnostics only expose type.
        return {"metadata": metadata, "success": False, "type": type(exc).__name__}


def probe_ai_configuration(config: AppConfig, values: dict[str, Any], proxy: str | None) -> dict[str, Any]:
    """Standalone diagnostic; does not build a runtime or initialize state."""
    return _probe_ai_client(OpenAICompatClient({"ai": values}, proxy=proxy))


def _call_external(scope: Callable[..., Any], operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    check = EXTERNAL_EXECUTION_CHECK.get()
    with scope(check):
        value = operation(*args, **kwargs)
        if check is not None:
            check()
        return value


def _model_port(client: Any, scope: Callable[..., Any]) -> LegacyModelAdapter:
    return LegacyModelAdapter(str(client.model), str(client.base_url), client.available,
                              partial(_call_external, scope, client.chat_json),
                              partial(_call_external, scope, client.chat_tools),
                              partial(_call_external, scope, client.chat_tools_stream), client.parse_json_content)


def _model_execution_scope(check: Callable[[], None] | None) -> Any:
    return external_execution(check or (lambda: None), EXTERNAL_EXECUTION_COMMIT.get())


def configured_model(config: AppConfig, values: dict[str, Any], proxy: str | None = None) -> LegacyModelAdapter:
    """Standalone model port, without state initialization or core exposure."""
    return _model_port(OpenAICompatClient({"ai": values}, proxy=proxy), _model_execution_scope)


def diagnostic_model_trace(config: AppConfig) -> str:
    return current_model_trace()
