"""MCP configuration validation, secret redaction, JSON import, and GLM Coding Plan preset."""
from __future__ import annotations

import copy
import json
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

MCP_CONFIG_KEY = "mcp_servers"
GLM_WEB_SEARCH_SERVER_ID = "glm_web_search"
GLM_WEB_SEARCH_CN_URL = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
GLM_WEB_SEARCH_INTL_URL = "https://api.z.ai/api/mcp/web_search_prime/mcp"

MAX_CUSTOM_MCP_SERVERS = 24
MAX_MCP_HEADERS = 16
MAX_TOOL_FILTERS = 64
VALID_TRANSPORTS = frozenset({"streamable_http", "sse"})
VALID_EFFECTS = frozenset({"read", "mutate"})
VALID_GLM_REGIONS = frozenset({"cn", "intl", "custom"})

_SERVER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_SENSITIVE_HEADER_MARKERS = ("auth", "token", "key", "secret", "cookie", "pass", "sign")
_GLM_CN_HOSTS = ("bigmodel.cn",)
_GLM_INTL_HOSTS = ("z.ai",)


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    id: str
    name: str
    transport: str
    url: str
    enabled: bool = True
    builtin: bool = False
    auth_token: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    use_proxy: bool = False
    timeout_seconds: float = 25.0
    effect: str = "read"
    allowed_tools: tuple[str, ...] = ()
    denied_tools: tuple[str, ...] = ()
    region: str = ""
    using_inherited_ai_key: bool = False

    def request_headers(self) -> dict[str, str]:
        merged = dict(self.headers)
        if self.auth_token and not any(k.lower() == "authorization" for k in merged):
            token = self.auth_token.strip()
            merged["Authorization"] = token if token.lower().startswith("bearer ") else f"Bearer {token}"
        return merged


def _clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _slugify_server_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw.lower()).strip("_-")
    if not slug or not slug[0].isalnum():
        slug = "mcp_" + slug.lstrip("_-")
    return slug[:32]


def _validate_mcp_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or len(raw) > 500 or any(ord(c) < 32 or c.isspace() for c in raw):
        raise ValueError("MCP 服务器 URL 无效")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("MCP 服务器 URL 必须为合法的 http 或 https 地址")
    return raw


def _is_sensitive_header(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in _SENSITIVE_HEADER_MARKERS)


def _validate_headers(raw: Any, existing: Mapping[str, str] | None = None) -> dict[str, str]:
    if raw is None:
        return dict(existing or {})
    if not isinstance(raw, Mapping):
        raise ValueError("headers 必须为键值对象")
    prev = dict(existing or {})
    cleaned: dict[str, str] = {}
    for raw_key, raw_val in list(raw.items())[:MAX_MCP_HEADERS]:
        key = str(raw_key or "").strip()
        if not key or not _HEADER_NAME_RE.fullmatch(key):
            raise ValueError(f"无效的 HTTP Header 名称：{key[:32]}")
        val = str(raw_val or "").strip()
        if any(ch in val for ch in ("\r", "\n")):
            raise ValueError(f"HTTP Header {key} 包含非法换行符")
        if not val or val == "********":
            if key in prev:
                cleaned[key] = prev[key]
            continue
        cleaned[key] = val[:1_024]
    return cleaned


def _validate_tool_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,，\s]+", raw) if part.strip()]
    elif isinstance(raw, list):
        items = [str(item or "").strip() for item in raw if str(item or "").strip()]
    else:
        return []
    seen: list[str] = []
    for item in items[:MAX_TOOL_FILTERS]:
        cleaned = item[:80]
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _normalize_transport(raw: Any) -> str:
    text = str(raw or "streamable_http").strip().lower().replace("-", "_")
    if text in {"http", "streamablehttp", "streamable_http"}:
        return "streamable_http"
    if text == "sse":
        return "sse"
    raise ValueError("仅支持 streamable_http 或 sse 传输协议")


def detect_glm_ai_credentials(private_payload: Mapping[str, Any]) -> tuple[str, str, bool]:
    """Inspect configured AI providers for a GLM / Z.AI Coding Plan key.

    Returns ``(api_key, region, is_coding_plan)``.
    """
    raw_ai = private_payload.get("ai")
    ai = raw_ai if isinstance(raw_ai, Mapping) else {}
    candidates: list[tuple[str, str, bool]] = []

    raw_providers = ai.get("providers")
    if isinstance(raw_providers, list):
        for entry in raw_providers:
            if not isinstance(entry, Mapping) or not entry.get("enabled", True):
                continue
            url = str(entry.get("base_url") or "").strip()
            key = str(entry.get("api_key") or "").strip()
            if url and key:
                candidates.append((url, key, True))

    if str(ai.get("base_url") or "").strip() and str(ai.get("api_key") or "").strip():
        candidates.append((str(ai.get("base_url") or "").strip(), str(ai.get("api_key") or "").strip(), bool(ai.get("enabled"))))
    if str(ai.get("fallback_base_url") or "").strip() and str(ai.get("fallback_api_key") or "").strip():
        candidates.append((
            str(ai.get("fallback_base_url") or "").strip(),
            str(ai.get("fallback_api_key") or "").strip(),
            bool(ai.get("fallback_enabled")),
        ))

    best: tuple[str, str, bool] | None = None
    for base_url, api_key, _enabled in candidates:
        parsed = urllib.parse.urlsplit(base_url)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
        region = ""
        if any(host == h or host.endswith("." + h) for h in _GLM_CN_HOSTS):
            region = "cn"
        elif any(host == h or host.endswith("." + h) for h in _GLM_INTL_HOSTS):
            region = "intl"
        if not region:
            continue
        is_coding = "/coding/" in path
        if is_coding:
            return api_key, region, True
        if best is None:
            best = (api_key, region, False)
    return best if best is not None else ("", "cn", False)


def raw_mcp_store(private_payload: Mapping[str, Any]) -> dict[str, Any]:
    services = private_payload.get("services")
    raw = services.get(MCP_CONFIG_KEY) if isinstance(services, Mapping) else None
    if not isinstance(raw, Mapping):
        return {"builtin": {}, "servers": []}
    raw_builtin = raw.get("builtin")
    builtin = dict(raw_builtin) if isinstance(raw_builtin, Mapping) else {}
    servers = [dict(item) for item in (raw.get("servers") or []) if isinstance(item, Mapping)]
    return {"builtin": copy.deepcopy(builtin), "servers": servers}


def resolve_builtin_glm_web_search(private_payload: Mapping[str, Any]) -> McpServerConfig:
    store = raw_mcp_store(private_payload)
    saved = store["builtin"].get(GLM_WEB_SEARCH_SERVER_ID)
    cfg = saved if isinstance(saved, Mapping) else {}

    ai_key, ai_region, is_coding_plan = detect_glm_ai_credentials(private_payload)
    explicit_token = str(cfg.get("auth_token") or "").strip()
    token = explicit_token or ai_key
    using_inherited = not explicit_token and bool(ai_key)

    region = str(cfg.get("region") or "").strip().lower()
    if region not in VALID_GLM_REGIONS:
        region = ai_region

    if region == "custom" and str(cfg.get("url") or "").strip():
        url = str(cfg.get("url") or "").strip()
    elif region == "intl":
        url = GLM_WEB_SEARCH_INTL_URL
    else:
        url = GLM_WEB_SEARCH_CN_URL

    if "enabled" in cfg and cfg["enabled"] is not None:
        enabled = bool(cfg["enabled"])
    else:
        # Auto-enable when a GLM Coding Plan AI provider is configured.
        enabled = bool(token and is_coding_plan)

    raw_timeout = cfg.get("timeout_seconds", 25.0)
    try:
        timeout = max(5.0, min(float(raw_timeout), 90.0))
    except (TypeError, ValueError):
        timeout = 25.0

    return McpServerConfig(
        id=GLM_WEB_SEARCH_SERVER_ID,
        name="GLM Coding Plan 联网搜索",
        transport="streamable_http",
        url=url,
        enabled=enabled and bool(token),
        builtin=True,
        auth_token=token,
        headers={},
        use_proxy=bool(cfg.get("use_proxy", False)),
        timeout_seconds=timeout,
        effect="read",
        allowed_tools=(),
        denied_tools=(),
        region=region,
        using_inherited_ai_key=using_inherited,
    )


def validate_glm_web_search_patch(
    patch: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prev = dict(existing or {})
    region = str(patch.get("region", prev.get("region") or "cn")).strip().lower()
    if region not in VALID_GLM_REGIONS:
        raise ValueError("region 仅支持 cn / intl / custom")
    url = str(prev.get("url") or "")
    if region == "custom":
        url = _validate_mcp_url(patch.get("url", url))
    elif region == "intl":
        url = GLM_WEB_SEARCH_INTL_URL
    else:
        url = GLM_WEB_SEARCH_CN_URL

    auth_token = str(prev.get("auth_token") or "")
    if patch.get("clear_auth_token"):
        auth_token = ""
    elif "auth_token" in patch:
        candidate = str(patch.get("auth_token") or "").strip()
        if candidate and candidate != "********":
            auth_token = candidate[:512]

    raw_timeout = patch.get("timeout_seconds", prev.get("timeout_seconds", 25.0))
    try:
        timeout = max(5.0, min(float(raw_timeout), 90.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("超时时间无效") from exc

    return {
        "enabled": bool(patch.get("enabled", prev.get("enabled", True))),
        "region": region,
        "url": url,
        "auth_token": auth_token,
        "use_proxy": bool(patch.get("use_proxy", prev.get("use_proxy", False))),
        "timeout_seconds": timeout,
    }


def validate_custom_mcp_server(
    payload: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
    *,
    server_id_override: str | None = None,
) -> dict[str, Any]:
    prev = dict(existing or {})
    name = _clean_text(payload.get("name", prev.get("name") or ""), 80)
    raw_id = server_id_override or str(payload.get("id", prev.get("id") or "")).strip().lower()
    if not raw_id and name:
        raw_id = _slugify_server_id(name)
    if not raw_id or not _SERVER_ID_RE.fullmatch(raw_id):
        raise ValueError("服务器 ID 须为 1-32 位小写字母、数字、下划线或短横线")
    if raw_id == GLM_WEB_SEARCH_SERVER_ID:
        raise ValueError("该 ID 为内置 GLM Coding Plan 联网搜索保留")
    if not name:
        name = raw_id

    transport = _normalize_transport(payload.get("transport", prev.get("transport") or "streamable_http"))
    url = _validate_mcp_url(payload.get("url", prev.get("url") or ""))
    effect = str(payload.get("effect", prev.get("effect") or "read")).strip().lower()
    if effect not in VALID_EFFECTS:
        raise ValueError("effect 仅支持 read 或 mutate")

    auth_token = str(prev.get("auth_token") or "")
    if payload.get("clear_auth_token"):
        auth_token = ""
    elif "auth_token" in payload:
        candidate = str(payload.get("auth_token") or "").strip()
        if candidate and candidate != "********":
            auth_token = candidate[:512]

    headers = _validate_headers(payload.get("headers"), prev.get("headers") if isinstance(prev.get("headers"), Mapping) else None)
    raw_timeout = payload.get("timeout_seconds", prev.get("timeout_seconds", 25.0))
    try:
        timeout = max(5.0, min(float(raw_timeout), 90.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("超时时间无效") from exc

    return {
        "id": raw_id,
        "name": name,
        "transport": transport,
        "url": url,
        "enabled": bool(payload.get("enabled", prev.get("enabled", True))),
        "auth_token": auth_token,
        "headers": headers,
        "use_proxy": bool(payload.get("use_proxy", prev.get("use_proxy", False))),
        "timeout_seconds": timeout,
        "effect": effect,
        "allowed_tools": _validate_tool_list(payload.get("allowed_tools", prev.get("allowed_tools"))),
        "denied_tools": _validate_tool_list(payload.get("denied_tools", prev.get("denied_tools"))),
    }


def resolve_effective_mcp_servers(private_payload: Mapping[str, Any]) -> list[McpServerConfig]:
    """Return built-in GLM web search followed by all validated custom MCP servers."""
    servers: list[McpServerConfig] = [resolve_builtin_glm_web_search(private_payload)]
    store = raw_mcp_store(private_payload)
    seen_ids = {GLM_WEB_SEARCH_SERVER_ID}
    for raw in store["servers"][:MAX_CUSTOM_MCP_SERVERS]:
        try:
            validated = validate_custom_mcp_server(raw)
        except ValueError:
            continue
        if validated["id"] in seen_ids:
            continue
        seen_ids.add(validated["id"])
        servers.append(
            McpServerConfig(
                id=validated["id"],
                name=validated["name"],
                transport=validated["transport"],
                url=validated["url"],
                enabled=validated["enabled"],
                builtin=False,
                auth_token=validated["auth_token"],
                headers=validated["headers"],
                use_proxy=validated["use_proxy"],
                timeout_seconds=validated["timeout_seconds"],
                effect=validated["effect"],
                allowed_tools=tuple(validated["allowed_tools"]),
                denied_tools=tuple(validated["denied_tools"]),
            )
        )
    return servers


def redact_mcp_server(server: McpServerConfig, *, raw_builtin: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Public admin representation: never echoes auth_token or sensitive header values."""
    masked_headers: dict[str, str] = {}
    for key, val in server.headers.items():
        masked_headers[key] = "********" if _is_sensitive_header(key) else val

    explicit_token_set = bool(
        str((raw_builtin or {}).get("auth_token") or "").strip()
        if server.builtin
        else server.auth_token
    )
    return {
        "id": server.id,
        "name": server.name,
        "transport": server.transport,
        "url": server.url,
        "enabled": server.enabled,
        "builtin": server.builtin,
        "auth_token_set": explicit_token_set,
        "has_effective_token": bool(server.auth_token),
        "using_inherited_ai_key": server.using_inherited_ai_key,
        "region": server.region,
        "headers": masked_headers,
        "use_proxy": server.use_proxy,
        "timeout_seconds": server.timeout_seconds,
        "effect": server.effect,
        "allowed_tools": list(server.allowed_tools),
        "denied_tools": list(server.denied_tools),
    }


def parse_mcp_servers_json(raw_text: str) -> list[dict[str, Any]]:
    """Parse standard Claude Code / Cline / Cursor ``mcpServers`` JSON config."""
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError) as exc:
        raise ValueError("JSON 格式无效，请检查语法") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError("配置必须是 JSON 对象")
    mapping = parsed.get("mcpServers") if isinstance(parsed.get("mcpServers"), Mapping) else parsed
    if not isinstance(mapping, Mapping) or not mapping:
        raise ValueError("未找到 mcpServers 配置项")

    results: list[dict[str, Any]] = []
    for raw_name, entry in list(mapping.items())[:MAX_CUSTOM_MCP_SERVERS]:
        if not isinstance(entry, Mapping):
            continue
        if "command" in entry and not entry.get("url"):
            raise ValueError(f"服务器 {raw_name} 使用本地 stdio 命令，当前仅支持远程 HTTP / SSE MCP 服务器")
        headers = dict(entry.get("headers") or {}) if isinstance(entry.get("headers"), Mapping) else {}
        auth_token = ""
        for k in list(headers.keys()):
            if k.lower() == "authorization":
                raw_auth = str(headers.pop(k) or "").strip()
                auth_token = raw_auth[7:].strip() if raw_auth.lower().startswith("bearer ") else raw_auth
        server_id = _slugify_server_id(str(raw_name))
        if server_id == GLM_WEB_SEARCH_SERVER_ID:
            server_id = "custom_glm_web_search"
        validated = validate_custom_mcp_server({
            "id": server_id,
            "name": str(raw_name)[:80],
            "transport": entry.get("type") or entry.get("transport") or "streamable_http",
            "url": entry.get("url") or "",
            "enabled": entry.get("enabled", True),
            "auth_token": auth_token,
            "headers": headers,
            "use_proxy": bool(entry.get("use_proxy", False)),
            "timeout_seconds": entry.get("timeout_seconds", 25.0),
            "effect": entry.get("effect", "read"),
        })
        results.append(validated)
    if not results:
        raise ValueError("未解析出有效的 MCP 服务器配置")
    return results
