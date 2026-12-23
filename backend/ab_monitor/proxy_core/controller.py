"""Loopback REST client for the mihomo external controller.

The controller target is always the fixed loopback listener configured by
this application; requests are never proxied and never leave the host. The
per-installation random secret authenticates every call.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config_builder import GROUP_NAME, PROVIDER_NAME


class CoreControllerError(RuntimeError):
    pass


class CoreController:
    def __init__(self, port: int, secret: str, *, host: str = "127.0.0.1", timeout: float = 5.0) -> None:
        self.host = host
        self.port = int(port)
        self.secret = secret
        self.timeout = timeout

    def _url(self, path: str) -> str:
        return f"http://{self.host}:{self.port}{path}"

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, *,
              timeout: float | None = None) -> Any:
        request = urllib.request.Request(self._url(path), method=method)
        if self.secret:
            request.add_header("Authorization", f"Bearer {self.secret}")
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            request.add_header("Content-Type", "application/json")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, data=payload, timeout=timeout or self.timeout) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise CoreControllerError(f"核心控制器拒绝该操作 (HTTP {exc.code})") from None
        except (urllib.error.URLError, OSError, ValueError):
            raise CoreControllerError("核心控制器无响应, 请确认代理核心正在运行") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise CoreControllerError("核心控制器返回了无法解析的内容") from None

    def version(self) -> dict[str, Any]:
        value = self._call("GET", "/version")
        return value if isinstance(value, dict) else {}

    def proxies(self) -> dict[str, Any]:
        value = self._call("GET", "/proxies")
        return value if isinstance(value, dict) else {}

    def group(self, name: str = GROUP_NAME) -> dict[str, Any]:
        quoted = urllib.parse.quote(name, safe="")
        value = self._call("GET", f"/proxies/{quoted}")
        return value if isinstance(value, dict) else {}

    def group_members(self, name: str = GROUP_NAME) -> list[str]:
        group = self.group(name)
        members = group.get("all")
        return [str(item) for item in members if isinstance(item, str)] if isinstance(members, list) else []

    def nodes_view(self, group_name: str = GROUP_NAME) -> dict[str, Any]:
        payload = self.proxies()
        proxies = payload.get("proxies")
        entries = proxies if isinstance(proxies, dict) else {}
        group = entries.get(group_name)
        if not isinstance(group, dict):
            raise CoreControllerError("核心尚未就绪或未配置订阅")
        members = group.get("all")
        nodes: list[dict[str, Any]] = []
        for name in members if isinstance(members, list) else []:
            entry = entries.get(str(name))
            if not isinstance(entry, dict):
                continue
            history = entry.get("history")
            delay: int | None = None
            if isinstance(history, list) and history:
                last = history[-1]
                if isinstance(last, dict):
                    delay = last.get("delay")
            nodes.append({
                "name": str(name),
                "type": str(entry.get("type") or ""),
                "alive": bool(entry.get("alive")),
                "delay": int(delay) if isinstance(delay, (int, float)) else None,
            })
        return {"group": group_name, "selected": str(group.get("now") or ""), "nodes": nodes}

    def select(self, name: str, *, group_name: str = GROUP_NAME) -> None:
        members = self.group_members(group_name)
        if name not in members:
            raise CoreControllerError("该节点不在当前策略组中")
        quoted = urllib.parse.quote(group_name, safe="")
        self._call("PUT", f"/proxies/{quoted}", {"name": name})

    def delay(self, name: str, *, timeout_ms: int = 5000, url: str = "https://www.gstatic.com/generate_204") -> dict[str, Any]:
        quoted = urllib.parse.quote(name, safe="")
        query = urllib.parse.urlencode({"url": url, "timeout": timeout_ms})
        value = self._call("GET", f"/proxies/{quoted}/delay?{query}", timeout=timeout_ms / 1000 + 4)
        return value if isinstance(value, dict) else {}

    def group_delay(self, group_name: str = GROUP_NAME, *, timeout_ms: int = 5000) -> dict[str, Any]:
        quoted = urllib.parse.quote(group_name, safe="")
        query = urllib.parse.urlencode({"url": "https://www.gstatic.com/generate_204", "timeout": timeout_ms})
        value = self._call("GET", f"/group/{quoted}/delay?{query}", timeout=timeout_ms / 1000 + 4)
        return value if isinstance(value, dict) else {}

    def update_provider(self, name: str = PROVIDER_NAME) -> None:
        quoted = urllib.parse.quote(name, safe="")
        self._call("PUT", f"/providers/proxies/{quoted}", timeout=30)

    def provider_info(self, name: str = PROVIDER_NAME) -> dict[str, Any]:
        quoted = urllib.parse.quote(name, safe="")
        value = self._call("GET", f"/providers/proxies/{quoted}")
        return value if isinstance(value, dict) else {}

    def set_mode(self, mode: str) -> None:
        self._call("PATCH", "/configs", {"mode": mode})
