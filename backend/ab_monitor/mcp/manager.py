"""Runtime MCP manager: tool discovery cache, namespacing, testing, and GLM web search."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..agents.contracts import AgentToolSpec
from ..agents.network import validate_public_url
from .client import McpClientError, McpToolDefinition, call_mcp_tool, list_mcp_tools
from .config import (
    GLM_WEB_SEARCH_SERVER_ID,
    MAX_CUSTOM_MCP_SERVERS,
    MCP_CONFIG_KEY,
    McpServerConfig,
    parse_mcp_servers_json,
    raw_mcp_store,
    redact_mcp_server,
    resolve_builtin_glm_web_search,
    resolve_effective_mcp_servers,
    validate_custom_mcp_server,
    validate_glm_web_search_patch,
)

LOG = logging.getLogger("ab_monitor.mcp")
TOOL_CACHE_TTL_SECONDS = 600.0
_TOOL_SLUG_RE = re.compile(r"[^a-z0-9_]+")


@dataclass(frozen=True, slots=True)
class BoundMcpTool:
    namespaced_name: str
    server: McpServerConfig
    remote_name: str
    label: str
    spec: AgentToolSpec


def _namespaced_tool_name(server_id: str, remote_name: str) -> str:
    clean_server = _TOOL_SLUG_RE.sub("_", server_id.lower()).strip("_")[:20] or "srv"
    clean_tool = _TOOL_SLUG_RE.sub("_", remote_name.lower()).strip("_")[:36] or "tool"
    return f"mcp__{clean_server}__{clean_tool}"[:64]


def _extract_web_results(payload: Any, limit: int = 8) -> list[dict[str, str]]:
    """Normalize diverse search MCP output shapes (including GLM webSearchPrime) to results."""
    candidates: list[Mapping[str, Any]] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 4 or len(candidates) >= limit * 2:
            return
        if isinstance(node, list):
            for item in node[:32]:
                walk(item, depth + 1)
        elif isinstance(node, Mapping):
            url = node.get("url") or node.get("link") or node.get("href")
            if isinstance(url, str) and url.strip().startswith(("http://", "https://")):
                candidates.append(node)
                return
            for key in ("results", "data", "search_result", "items", "webPages", "value"):
                if key in node:
                    walk(node[key], depth + 1)

    walk(payload)
    rows: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in candidates:
        raw_url = str(item.get("url") or item.get("link") or item.get("href") or "").strip()
        try:
            safe_url = validate_public_url(raw_url)
        except Exception:
            continue
        if safe_url in seen_urls:
            continue
        seen_urls.add(safe_url)
        title = str(item.get("title") or item.get("name") or item.get("media") or safe_url).strip()[:200]
        snippet = str(
            item.get("content") or item.get("snippet") or item.get("summary") or item.get("description") or ""
        ).strip()[:360]
        rows.append({"title": title, "url": safe_url, "snippet": snippet})
        if len(rows) >= limit:
            break
    return rows


class McpManager:
    """Thread-safe coordinator for built-in and admin-configured MCP servers."""

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime
        self._lock = threading.RLock()
        self._tool_cache: dict[str, tuple[float, str, list[McpToolDefinition]]] = {}

    def _private_payload(self) -> dict[str, Any]:
        cfg = getattr(self.runtime, "configuration", None)
        if cfg is None or not hasattr(cfg, "private_payload"):
            return {}
        try:
            payload = cfg.private_payload()
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

    def _proxy(self) -> str | None:
        research = getattr(self.runtime, "research", None)
        if research is not None and callable(getattr(research, "public_proxy", None)):
            try:
                proxy = research.public_proxy()
                return str(proxy) if proxy else None
            except Exception:
                return None
        return None

    def _server_fingerprint(self, server: McpServerConfig) -> str:
        # 纳入密钥与自定义请求头的摘要, 保证 Web 进程更新凭据/请求头后,
        # 独立运行的 Worker 进程无需等 10 分钟 TTL 即可自动感知并刷新工具缓存。
        auth_digest = hashlib.sha256(server.auth_token.encode("utf-8")).hexdigest()[:16] if server.auth_token else ""
        headers_digest = (
            hashlib.sha256(
                json.dumps(sorted(server.headers.items()), ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:16]
            if server.headers
            else ""
        )
        return "|".join((
            server.transport,
            server.url,
            auth_digest,
            headers_digest,
            str(server.use_proxy),
            ",".join(server.allowed_tools),
            ",".join(server.denied_tools),
        ))

    def invalidate_cache(self, server_id: str | None = None) -> None:
        with self._lock:
            if server_id is None:
                self._tool_cache.clear()
            else:
                self._tool_cache.pop(server_id, None)

    def _cached_tools(self, server: McpServerConfig, *, force_refresh: bool = False) -> list[McpToolDefinition]:
        fp = self._server_fingerprint(server)
        now = time.monotonic()
        with self._lock:
            cached = self._tool_cache.get(server.id)
            if not force_refresh and cached is not None:
                ts, cached_fp, defs = cached
                if cached_fp == fp and (now - ts) < TOOL_CACHE_TTL_SECONDS:
                    return list(defs)

        defs = list_mcp_tools(server, proxy=self._proxy())
        with self._lock:
            self._tool_cache[server.id] = (time.monotonic(), fp, list(defs))
        return defs

    def list_public_servers(self) -> dict[str, Any]:
        payload = self._private_payload()
        store = raw_mcp_store(payload)
        raw_glm = store["builtin"].get(GLM_WEB_SEARCH_SERVER_ID)
        servers = resolve_effective_mcp_servers(payload)
        rows: list[dict[str, Any]] = []
        with self._lock:
            for server in servers:
                row = redact_mcp_server(server, raw_builtin=raw_glm if server.builtin else None)
                cached = self._tool_cache.get(server.id)
                row["cached_tools"] = (
                    [{"name": t.name, "description": t.description[:140]} for t in cached[2]]
                    if cached is not None
                    else []
                )
                rows.append(row)
        return {
            "ok": True,
            "builtin": rows[0] if rows else None,
            "servers": rows[1:],
        }

    def save_glm_web_search(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            payload = self._private_payload()
            store = raw_mcp_store(payload)
            existing = store["builtin"].get(GLM_WEB_SEARCH_SERVER_ID)
            validated = validate_glm_web_search_patch(patch, existing if isinstance(existing, Mapping) else None)
            store["builtin"][GLM_WEB_SEARCH_SERVER_ID] = validated
            self.runtime.configuration.patch_services({MCP_CONFIG_KEY: store})
            self.invalidate_cache(GLM_WEB_SEARCH_SERVER_ID)
        return self.list_public_servers()

    def upsert_custom_server(
        self,
        body: Mapping[str, Any],
        *,
        server_id_override: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            payload = self._private_payload()
            store = raw_mcp_store(payload)
            servers = list(store["servers"])
            target_id = (server_id_override or str(body.get("id") or "").strip().lower())
            existing_idx = next(
                (i for i, item in enumerate(servers) if str(item.get("id") or "") == target_id and target_id),
                None,
            )
            existing = servers[existing_idx] if existing_idx is not None else None
            validated = validate_custom_mcp_server(body, existing, server_id_override=server_id_override)
            # Re-check by resolved ID if id was auto-slugified from name.
            if existing_idx is None:
                existing_idx = next(
                    (i for i, item in enumerate(servers) if str(item.get("id") or "") == validated["id"]),
                    None,
                )
            if existing_idx is not None:
                servers[existing_idx] = validated
            else:
                if len(servers) >= MAX_CUSTOM_MCP_SERVERS:
                    raise ValueError(f"自定义 MCP 服务器最多添加 {MAX_CUSTOM_MCP_SERVERS} 个")
                servers.append(validated)
            store["servers"] = servers
            self.runtime.configuration.patch_services({MCP_CONFIG_KEY: store})
            self.invalidate_cache(validated["id"])
        return self.list_public_servers()

    def delete_custom_server(self, server_id: str) -> dict[str, Any]:
        if server_id == GLM_WEB_SEARCH_SERVER_ID:
            raise ValueError("内置 GLM Coding Plan 联网搜索不可删除，可关闭开关停用")
        with self._lock:
            payload = self._private_payload()
            store = raw_mcp_store(payload)
            before = len(store["servers"])
            store["servers"] = [item for item in store["servers"] if str(item.get("id") or "") != server_id]
            if len(store["servers"]) == before:
                raise KeyError("MCP 服务器不存在")
            self.runtime.configuration.patch_services({MCP_CONFIG_KEY: store})
            self.invalidate_cache(server_id)
        return self.list_public_servers()

    def import_json_servers(self, raw_json: str) -> dict[str, Any]:
        imported = parse_mcp_servers_json(raw_json)
        with self._lock:
            payload = self._private_payload()
            store = raw_mcp_store(payload)
            servers = list(store["servers"])
            by_id = {str(item.get("id") or ""): i for i, item in enumerate(servers)}
            added = 0
            updated = 0
            for item in imported:
                sid = item["id"]
                if sid in by_id:
                    servers[by_id[sid]] = item
                    updated += 1
                else:
                    if len(servers) >= MAX_CUSTOM_MCP_SERVERS:
                        raise ValueError(f"自定义 MCP 服务器总数超过上限 {MAX_CUSTOM_MCP_SERVERS}")
                    by_id[sid] = len(servers)
                    servers.append(item)
                    added += 1
                self.invalidate_cache(sid)
            store["servers"] = servers
            self.runtime.configuration.patch_services({MCP_CONFIG_KEY: store})
        listing = self.list_public_servers()
        listing["imported"] = {"added": added, "updated": updated}
        return listing

    def test_server(self, server_id: str) -> dict[str, Any]:
        payload = self._private_payload()
        servers = resolve_effective_mcp_servers(payload)
        target = next((s for s in servers if s.id == server_id), None)
        if target is None:
            raise KeyError("MCP 服务器不存在")
        if target.builtin and not target.auth_token:
            return {"ok": False, "error": "尚未配置 GLM Coding Plan API Key（可在上方 AI 模型或此处填写）", "tools": []}
        started = time.monotonic()
        try:
            defs = self._cached_tools(target, force_refresh=True)
            elapsed_ms = round((time.monotonic() - started) * 1000, 1)
            return {
                "ok": True,
                "server_id": target.id,
                "latency_ms": elapsed_ms,
                "tools": [{"name": d.name, "description": d.description[:200]} for d in defs],
                "total": len(defs),
            }
        except McpClientError as exc:
            return {"ok": False, "server_id": target.id, "error": str(exc), "tools": []}
        except Exception as exc:
            return {"ok": False, "server_id": target.id, "error": f"连接失败({type(exc).__name__})", "tools": []}

    def discover_agent_tools(self) -> dict[str, BoundMcpTool]:
        """Discover active MCP tools for an Agent run (best-effort per server)."""
        payload = self._private_payload()
        servers = [s for s in resolve_effective_mcp_servers(payload) if s.enabled]
        bound: dict[str, BoundMcpTool] = {}
        for server in servers:
            if server.builtin and not server.auth_token:
                continue
            try:
                defs = self._cached_tools(server)
            except Exception as exc:
                LOG.warning("mcp tool discovery failed server=%s type=%s", server.id, type(exc).__name__)
                continue
            for item in defs:
                ns_name = _namespaced_tool_name(server.id, item.name)
                if ns_name in bound:
                    # server/tool 名超长被截断后可能与前一工具同命名空间:
                    # 静默丢弃会让管理员以为工具已上线, 必须告警可见。
                    LOG.warning(
                        "mcp tool namespace collision server=%s tool=%s ns=%s (skipped)",
                        server.id,
                        item.name,
                        ns_name,
                    )
                    continue
                description = f"[MCP:{server.name}] {item.description or item.name}"
                spec = AgentToolSpec(
                    name=ns_name,
                    description=description[:600],
                    parameters=item.input_schema,
                    # MCP 是注册表之外的第二工具来源, 必须映射业务权限键:
                    # 模型可见层与执行硬门禁都按请求账户的 agent.mcp 权限过滤,
                    # 管理员配置的 MCP 服务器不再对所有 agent.use 用户裸露。
                    required_permission="agent.mcp",
                    risk="low" if server.effect == "read" else "medium",
                    effect=server.effect,
                )
                bound[ns_name] = BoundMcpTool(
                    namespaced_name=ns_name,
                    server=server,
                    remote_name=item.name,
                    label=f"MCP · {server.name}/{item.name}",
                    spec=spec,
                )
        return bound

    def execute_bound_tool(self, tool: BoundMcpTool, arguments: Mapping[str, Any]) -> dict[str, Any]:
        try:
            result = call_mcp_tool(tool.server, tool.remote_name, arguments, proxy=self._proxy())
            result.setdefault("mcp_server", tool.server.id)
            result.setdefault("mcp_tool", tool.remote_name)
            return result
        except McpClientError as exc:
            return {"ok": False, "error": str(exc), "mcp_server": tool.server.id, "mcp_tool": tool.remote_name}
        except Exception as exc:
            return {
                "ok": False,
                "error": f"MCP 工具调用失败({type(exc).__name__})",
                "mcp_server": tool.server.id,
                "mcp_tool": tool.remote_name,
            }

    def glm_web_search(self, query: str, *, count: int = 8) -> dict[str, Any] | None:
        """Run built-in GLM Coding Plan web search MCP when enabled; returns None if unavailable."""
        payload = self._private_payload()
        server = resolve_builtin_glm_web_search(payload)
        if not server.enabled or not server.auth_token:
            return None
        try:
            defs = self._cached_tools(server)
        except Exception as exc:
            LOG.info("glm web search mcp discovery failed type=%s", type(exc).__name__)
            return None
        if not defs:
            return None
        preferred = next(
            (d for d in defs if d.name.lower() in {"websearchprime", "web_search_prime", "web_search"}),
            defs[0],
        )
        props = preferred.input_schema.get("properties") if isinstance(preferred.input_schema, dict) else {}
        args: dict[str, Any] = {}
        if isinstance(props, Mapping):
            if "search_query" in props:
                args["search_query"] = query
            elif "query" in props:
                args["query"] = query
            else:
                first_req = (preferred.input_schema.get("required") or ["search_query"])[0]
                args[str(first_req)] = query
            if "count" in props:
                args["count"] = max(1, min(int(count), 10))
        else:
            args["search_query"] = query
        try:
            raw = call_mcp_tool(server, preferred.name, args, proxy=self._proxy())
        except Exception as exc:
            LOG.info("glm web search mcp call failed type=%s", type(exc).__name__)
            return None
        if not raw.get("ok"):
            return None
        results = _extract_web_results(raw.get("data") if "data" in raw else raw, limit=count)
        if not results and raw.get("text"):
            return {"ok": True, "results": [], "text": raw["text"], "total": 0, "source": "glm_coding_mcp"}
        return {"ok": True, "results": results, "total": len(results), "source": "glm_coding_mcp"}
