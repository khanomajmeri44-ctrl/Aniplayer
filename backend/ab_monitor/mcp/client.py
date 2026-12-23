"""Synchronous MCP JSON-RPC 2.0 client supporting Streamable HTTP and legacy HTTP+SSE."""
from __future__ import annotations

import contextlib
import json
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from .config import McpServerConfig

MCP_PROTOCOL_VERSION = "2025-03-26"
MAX_MCP_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_MCP_TOOLS_PER_SERVER = 64
MAX_MCP_RESULT_CHARS = 16_000


class McpClientError(RuntimeError):
    """Sanitized MCP transport or protocol error."""


@dataclass(frozen=True, slots=True)
class McpToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]


_MAX_REDIRECT_HOPS = 3
_CREDENTIAL_HEADER_NAMES = ("authorization", "cookie", "mcp-session-id")


def _effective_port(parts: urllib.parse.SplitResult) -> int | None:
    if parts.port is not None:
        return parts.port
    if parts.scheme == "https":
        return 443
    if parts.scheme == "http":
        return 80
    return None


def _same_origin_url(base_url: str, location: str) -> str | None:
    """Resolve a redirect or SSE endpoint URL only when it stays on the same origin.

    严格禁止跨主机、跨端口与 https→http 降级(避免 Authorization / Mcp-Session-Id
    明文外泄或探测同主机其他端口服务); 仅允许同协议同端口跳转及默认端口的
    http→https 升级。
    """
    try:
        base = urllib.parse.urlsplit(base_url)
        target = urllib.parse.urlsplit(urllib.parse.urljoin(base_url, location))
    except ValueError:
        return None
    if target.scheme not in {"http", "https"} or not target.netloc:
        return None
    if (target.hostname or "").lower() != (base.hostname or "").lower():
        return None
    if base.scheme == "https" and target.scheme != "https":
        return None
    base_port = _effective_port(base)
    target_port = _effective_port(target)
    if target_port != base_port:
        is_default_https_upgrade = (
            base.scheme == "http"
            and target.scheme == "https"
            and base.port is None
            and target.port is None
        )
        if not is_default_https_upgrade:
            return None
    return urllib.parse.urlunsplit(target)


def _same_origin_redirect(base_url: str, location: str) -> str | None:
    return _same_origin_url(base_url, location)


def _credential_free_headers(headers: dict[str, str]) -> dict[str, str]:
    lowered = {str(k).lower(): k for k in headers}
    cleaned = dict(headers)
    for name in _CREDENTIAL_HEADER_NAMES:
        key = lowered.get(name)
        if key:
            cleaned.pop(key, None)
    return cleaned


def _read_bounded_bytes(response: httpx.Response, *, limit: int = MAX_MCP_RESPONSE_BYTES) -> bytes:
    """Read an httpx streaming response up to ``limit`` bytes, aborting on overflow."""
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > limit:
            raise McpClientError("MCP 响应体超过 4MiB 上限")
        chunks.append(chunk)
    return b"".join(chunks)


def _post_following_same_origin(
    client: httpx.Client, url: str, headers: dict[str, str], *, json_body: Any
) -> tuple[int, httpx.Headers, bytes]:
    """POST with bounded same-origin redirect following and 4MiB body cap."""
    current_url, current_headers = url, headers
    for _ in range(_MAX_REDIRECT_HOPS + 1):
        with client.stream("POST", current_url, headers=current_headers, json=json_body) as response:
            status = response.status_code
            resp_headers = response.headers
            if status in {301, 302, 303, 307, 308}:
                location = resp_headers.get("location") or ""
                if not location:
                    return status, resp_headers, _read_bounded_bytes(response)
                if status in {301, 302, 303}:
                    # 常见框架按规范把 301/302/303 的 POST 降级为 GET; MCP 端点不
                    # 应依赖该行为, 直接拒绝以免静默改语义。
                    raise McpClientError("MCP 端点重定向到 GET 语义，已拒绝跟随")
                next_url = _same_origin_redirect(current_url, location)
                if next_url is None:
                    raise McpClientError("MCP 端点重定向跨源或降级协议，已拒绝跟随")
                if (urllib.parse.urlsplit(next_url).netloc or "").lower() != (
                    urllib.parse.urlsplit(current_url).netloc or ""
                ).lower():
                    current_headers = _credential_free_headers(current_headers)
                current_url = next_url
                continue
            return status, resp_headers, _read_bounded_bytes(response)
    raise McpClientError(f"MCP 重定向次数超过 {_MAX_REDIRECT_HOPS} 次，已中止")


def _build_client(server: McpServerConfig, *, proxy: str | None = None) -> httpx.Client:
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(server.timeout_seconds, connect=min(10.0, server.timeout_seconds)),
        # 重定向一律手工同源跟随: httpx 自动跟随会把 Authorization/Mcp-Session-Id
        # 原样发往 Location 指向的任意主机(被劫持/恶意 MCP 服务器的外带通道)。
        "follow_redirects": False,
        "trust_env": False,
    }
    if server.use_proxy and proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)


def _extract_jsonrpc_from_sse(text: str, request_id: int) -> dict[str, Any] | None:
    data_lines: list[str] = []
    last_message: dict[str, Any] | None = None

    def flush() -> dict[str, Any] | None:
        nonlocal last_message
        if not data_lines:
            return None
        raw = "\n".join(data_lines).strip()
        data_lines.clear()
        if not raw or raw == "[DONE]":
            return None
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        if isinstance(payload, dict):
            if payload.get("id") == request_id:
                return payload
            if "result" in payload or "error" in payload:
                last_message = payload
        return None

    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line.strip() == "":
            hit = flush()
            if hit is not None:
                return hit
    hit = flush()
    return hit if hit is not None else last_message


def _parse_rpc_response(
    status_code: int, headers: Mapping[str, str], raw_bytes: bytes, request_id: int
) -> dict[str, Any]:
    if status_code >= 400:
        raise McpClientError(f"MCP HTTP {status_code}")
    if len(raw_bytes) > MAX_MCP_RESPONSE_BYTES:
        raise McpClientError("MCP 响应体超过 4MiB 上限")
    if not raw_bytes.strip():
        return {}
    content_type = (headers.get("content-type") or "").lower()
    text = raw_bytes.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type or text.lstrip().startswith(("event:", "data:")):
        parsed = _extract_jsonrpc_from_sse(text, request_id)
        if parsed is None:
            raise McpClientError("MCP SSE 响应未包含有效 JSON-RPC 结果")
        return parsed
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise McpClientError("MCP 返回了非 JSON 响应") from exc
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and item.get("id") == request_id:
                return item
        for item in payload:
            if isinstance(item, dict):
                return item
        raise McpClientError("MCP 批量响应为空")
    if not isinstance(payload, dict):
        raise McpClientError("MCP JSON-RPC 响应格式无效")
    return payload


def _unwrap_rpc_result(payload: dict[str, Any]) -> dict[str, Any]:
    error = payload.get("error")
    if isinstance(error, Mapping):
        code = error.get("code")
        msg = str(error.get("message") or "MCP 工具返回错误")[:240]
        raise McpClientError(f"MCP 错误({code}): {msg}" if code is not None else msg)
    result = payload.get("result")
    return result if isinstance(result, dict) else {}


class _StreamableHttpSession:
    def __init__(self, client: httpx.Client, server: McpServerConfig) -> None:
        self.client = client
        self.server = server
        self.session_id = ""
        self._next_id = 1

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "User-Agent": "AniPlayer-MCP/1.0",
            **self.server.request_headers(),
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            body["params"] = params
        try:
            status_code, resp_headers, raw_bytes = _post_following_same_origin(
                self.client, self.server.url, self._headers(), json_body=body
            )
        except httpx.TimeoutException as exc:
            raise McpClientError("MCP 请求超时") from exc
        except httpx.HTTPError as exc:
            raise McpClientError(f"MCP 网络连接失败({type(exc).__name__})") from exc
        sid = resp_headers.get("mcp-session-id") or resp_headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = sid.strip()
        return _unwrap_rpc_result(_parse_rpc_response(status_code, resp_headers, raw_bytes, req_id))

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        with contextlib.suppress(httpx.HTTPError, McpClientError):
            _post_following_same_origin(self.client, self.server.url, self._headers(), json_body=body)

    def initialize(self) -> None:
        self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "aniplayer", "version": "1.0"},
            },
        )
        self.notify("notifications/initialized")


def _sse_exchange(
    client: httpx.Client,
    server: McpServerConfig,
    operations: list[tuple[str, dict[str, Any] | None]],
) -> list[dict[str, Any]]:
    """Legacy HTTP+SSE MCP transport: open GET stream, discover endpoint, run RPCs."""
    headers = {
        "Accept": "text/event-stream",
        "User-Agent": "AniPlayer-MCP/1.0",
        **server.request_headers(),
    }
    results: list[dict[str, Any]] = []
    try:
        with client.stream("GET", server.url, headers=headers) as stream:
            if stream.status_code >= 400:
                raise McpClientError(f"MCP SSE HTTP {stream.status_code}")
            line_iter = stream.iter_lines()
            stream_bytes_read = 0

            def next_event() -> tuple[str, str]:
                nonlocal stream_bytes_read
                event_name = "message"
                data_buf: list[str] = []
                event_bytes = 0
                for raw_line in line_iter:
                    line = str(raw_line)
                    line_size = len(line.encode("utf-8", errors="ignore")) + 1
                    stream_bytes_read += line_size
                    event_bytes += line_size
                    if stream_bytes_read > MAX_MCP_RESPONSE_BYTES or event_bytes > MAX_MCP_RESPONSE_BYTES:
                        raise McpClientError("MCP SSE 响应体超过 4MiB 上限")
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_buf.append(line[5:].lstrip())
                    elif line.strip() == "" and data_buf:
                        return event_name, "\n".join(data_buf).strip()
                raise McpClientError("MCP SSE 连接提前关闭")

            endpoint_url = ""
            for _ in range(16):
                ev, data = next_event()
                if ev == "endpoint" and data:
                    candidate = _same_origin_url(server.url, data)
                    # Authorization 等凭据头会随 endpoint POST 原样携带: endpoint
                    # 跨主机/跨端口或从 https 降级为 http 一律拒绝。
                    if candidate is None:
                        raise McpClientError("MCP SSE endpoint 跨源或降级协议，已拒绝跟随")
                    endpoint_url = candidate
                    break
            if not endpoint_url:
                raise McpClientError("MCP SSE 未返回 endpoint 地址")

            post_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "User-Agent": "AniPlayer-MCP/1.0",
                **server.request_headers(),
            }

            def rpc(req_id: int, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
                body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
                if params is not None:
                    body["params"] = params
                status_code, resp_headers, raw_bytes = _post_following_same_origin(
                    client, endpoint_url, post_headers, json_body=body
                )
                if status_code >= 400:
                    raise McpClientError(f"MCP SSE POST HTTP {status_code}")
                if raw_bytes.strip() and "application/json" in (resp_headers.get("content-type") or "").lower():
                    parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict) and parsed.get("id") == req_id:
                        return _unwrap_rpc_result(parsed)
                for _ in range(64):
                    ev, data = next_event()
                    if ev != "message" or not data:
                        continue
                    try:
                        parsed = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict) and parsed.get("id") == req_id:
                        return _unwrap_rpc_result(parsed)
                raise McpClientError("MCP SSE 未收到对应响应")

            rpc(
                1,
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "aniplayer", "version": "1.0"},
                },
            )
            with contextlib.suppress(httpx.HTTPError, McpClientError):
                _post_following_same_origin(
                    client,
                    endpoint_url,
                    post_headers,
                    json_body={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )

            req_id = 2
            for method, params in operations:
                results.append(rpc(req_id, method, params))
                req_id += 1
    except McpClientError:
        raise
    except httpx.TimeoutException as exc:
        raise McpClientError("MCP SSE 请求超时") from exc
    except httpx.HTTPError as exc:
        raise McpClientError(f"MCP SSE 连接失败({type(exc).__name__})") from exc
    return results


def _normalize_tool_schema(raw_schema: Any) -> dict[str, Any]:
    if not isinstance(raw_schema, Mapping):
        return {"type": "object", "properties": {}}
    schema = dict(raw_schema)
    if schema.get("type") != "object":
        schema["type"] = "object"
    if not isinstance(schema.get("properties"), Mapping):
        schema["properties"] = {}
    return schema


def list_mcp_tools(server: McpServerConfig, *, proxy: str | None = None) -> list[McpToolDefinition]:
    """Connect to an MCP server and list its available tools."""
    with _build_client(server, proxy=proxy) as client:
        raw_tools: list[dict[str, Any]] = []
        if server.transport == "sse":
            pages = _sse_exchange(client, server, [("tools/list", {})])
            for page in pages:
                for item in page.get("tools") or []:
                    if isinstance(item, dict):
                        raw_tools.append(item)
        else:
            session = _StreamableHttpSession(client, server)
            session.initialize()
            cursor: str | None = None
            for _ in range(4):
                params: dict[str, Any] = {"cursor": cursor} if cursor else {}
                page = session.request("tools/list", params)
                for item in page.get("tools") or []:
                    if isinstance(item, dict):
                        raw_tools.append(item)
                next_cursor = page.get("nextCursor")
                if not isinstance(next_cursor, str) or not next_cursor or len(raw_tools) >= MAX_MCP_TOOLS_PER_SERVER:
                    break
                cursor = next_cursor

    allowed = set(server.allowed_tools)
    denied = set(server.denied_tools)
    definitions: list[McpToolDefinition] = []
    seen_names: set[str] = set()
    for item in raw_tools[:MAX_MCP_TOOLS_PER_SERVER]:
        name = str(item.get("name") or "").strip()[:80]
        if not name or name in seen_names:
            continue
        if allowed and name not in allowed:
            continue
        if name in denied:
            continue
        seen_names.add(name)
        desc = str(item.get("description") or "").strip()[:500]
        schema = _normalize_tool_schema(item.get("inputSchema") or item.get("input_schema"))
        definitions.append(McpToolDefinition(name=name, description=desc, input_schema=schema))
    return definitions


def _normalize_call_result(result: dict[str, Any]) -> dict[str, Any]:
    is_error = bool(result.get("isError"))
    texts: list[str] = []
    raw_content = result.get("content")
    if isinstance(raw_content, list):
        for block in raw_content[:32]:
            if isinstance(block, Mapping):
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    texts.append(block["text"])
                elif block.get("type") == "resource" and isinstance(block.get("resource"), Mapping):
                    res_text = block["resource"].get("text")
                    if isinstance(res_text, str):
                        texts.append(res_text)
            elif isinstance(block, str):
                texts.append(block)
    combined = "\n".join(texts).strip()
    structured = result.get("structuredContent")

    if is_error:
        return {"ok": False, "error": (combined or "MCP 工具执行失败")[:400]}

    payload: dict[str, Any] = {"ok": True}
    if isinstance(structured, (dict, list)):
        payload["data"] = structured
    if combined:
        try:
            parsed = json.loads(combined)
            if isinstance(parsed, (dict, list)):
                payload.setdefault("data", parsed)
            else:
                payload["text"] = combined[:MAX_MCP_RESULT_CHARS]
        except ValueError:
            payload["text"] = combined[:MAX_MCP_RESULT_CHARS]
    return payload


def call_mcp_tool(
    server: McpServerConfig,
    tool_name: str,
    arguments: Mapping[str, Any],
    *,
    proxy: str | None = None,
) -> dict[str, Any]:
    """Invoke a remote MCP tool and return a normalized Agent tool dict."""
    call_params = {"name": tool_name, "arguments": dict(arguments)}
    with _build_client(server, proxy=proxy) as client:
        if server.transport == "sse":
            pages = _sse_exchange(client, server, [("tools/call", call_params)])
            raw_result = pages[0] if pages else {}
        else:
            session = _StreamableHttpSession(client, server)
            session.initialize()
            raw_result = session.request("tools/call", call_params)
    return _normalize_call_result(raw_result)
