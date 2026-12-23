"""Administrator-owned application egress configuration, never a listening proxy."""
from __future__ import annotations

import copy
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
from types import SimpleNamespace
from typing import Any

from ..capabilities.proxy import ProxyRuntime
from ..outbound_proxy import (
    CONFIG_KEY,
    PROXY_PURPOSES,
    TransportOpener,
    default_config,
    effective_proxy_available,
    normalize_host,
    proxy_for,
    validate_config,
)

TEST_TARGETS = {
    "bangumi": "https://api.bgm.tv/",
    "mikan": "https://mikanani.me/",
    "tmdb": "https://api.themoviedb.org/3/configuration",
    "opensubtitles": "https://api.opensubtitles.com/api/v1/subtitles?query=test",
}


class ProxySettingsService:
    def __init__(self, runtime: ProxyRuntime):
        self.runtime = runtime
        self.lock = threading.RLock()
        self.last_test: dict[str, Any] | None = None
        self.imports: dict[str, tuple[float, dict[str, Any]]] = {}

    def current(self) -> dict[str, Any]:
        services = self.runtime.configuration.private_payload().get("services") or {}
        raw = services.get(CONFIG_KEY) if isinstance(services, dict) else None
        return {**default_config(), **(raw if isinstance(raw, dict) else {})}

    def public(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        value = copy.deepcopy(cfg if cfg is not None else self.current())
        value["password_set"] = bool(value.pop("password", ""))
        value["ca_set"] = bool(value.pop("ca_pem", ""))
        payload = self.runtime.configuration.private_payload()
        raw_ai = payload.get("ai")
        ai = raw_ai if isinstance(raw_ai, dict) else {}
        raw_services = payload.get("services")
        services = raw_services if isinstance(raw_services, dict) else {}
        # AI 单卡选择跟随有效出口: 独立上游或内建核心接管都算可用。
        value["can_enable_ai_proxy"] = effective_proxy_available(services)
        # 内建代理核心接管应用出口时, 此处配置仅保留给核心自身启动引导使用。
        via_core = bool(services.get("proxy_core_enabled")) and bool(services.get("proxy_core_use_for_app"))
        providers = ai.get("providers") or [{"id": "primary", "base_url": ai.get("base_url"), "model": ai.get("model")},
                                              {"id": "fallback", "base_url": ai.get("fallback_base_url"), "model": ai.get("fallback_model")}]
        raw_domains = value.get("ai_domains")
        safe_domains = raw_domains if isinstance(raw_domains, dict) else {}
        value["ai_domains"] = safe_domains
        domains: dict[str, list[str]] = {str(key): [] for key in safe_domains}
        for item in providers:
            if not isinstance(item, dict):
                continue
            host = urllib.parse.urlsplit(str(item.get("base_url") or "")).hostname
            if host:
                try:
                    normalized = normalize_host(host)
                except ValueError:
                    continue
                domains.setdefault(normalized, []).append(str(item.get("model") or item.get("id") or host))
        value.update(ok=True, ai_domain_options=[{"host": host, "providers": labels} for host, labels in sorted(domains.items())],
                     purposes=sorted(PROXY_PURPOSES), last_test=self.last_test, via_core=via_core)
        return value

    def draft(self, patch: dict[str, Any]) -> dict[str, Any]:
        patch = dict(patch)
        token = patch.pop("import_token", None)
        current = self.current()
        if token:
            imported = self.imports.get(str(token))
            if imported is None or time.monotonic() - imported[0] > 1800:
                raise ValueError("旧配置导入已过期，请重新导入")
            current = {**current, **imported[1]}
        return validate_config(patch, current)

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            cfg = self.draft(patch)
            cfg["version"] = int(self.current()["version"]) + 1
            store = self.runtime.configuration
            values = {CONFIG_KEY: cfg, "builtin_proxy_enabled": False, "builtin_proxy_allow_lan": False}
            store.patch_services(values)
            self.runtime.refresh_proxy()
            self.last_test = None
            token = patch.get("import_token")
            if token:
                self.imports.pop(str(token), None)
            self.runtime.repository.record_audit(f"proxy:{time.time_ns()}", None, "proxy.settings", "proxy", {"enabled": cfg["enabled"], "version": cfg["version"]})
            return self.public(cfg)

    def import_legacy(self) -> dict[str, Any]:
        # The only runtime read of this legacy variable is this explicit action.
        raw = os.getenv("AB_MONITOR_PROXY", "")
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme not in {"http", "https", "socks5", "socks5h"} or not parsed.hostname:
            raise ValueError("未发现可导入的旧代理配置")
        cfg = validate_config({"protocol": "socks5" if parsed.scheme.startswith("socks5") else parsed.scheme,
                               "host": parsed.hostname, "port": parsed.port or (443 if parsed.scheme == "https" else 1080 if parsed.scheme.startswith("socks") else 80),
                               "username": urllib.parse.unquote(parsed.username or ""), "password": urllib.parse.unquote(parsed.password or "")})
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.imports = {k: v for k, v in self.imports.items() if time.monotonic() - v[0] < 1800}
            if len(self.imports) >= 16:
                self.imports.pop(next(iter(self.imports)))
            self.imports[token] = (time.monotonic(), cfg)
        return {**self.public(cfg), "import_token": token}

    def test(self, patch: dict[str, Any], target: str) -> dict[str, Any]:
        if not isinstance(target, str) or target not in TEST_TARGETS:
            raise ValueError("不支持的测试目标")
        cfg = self.draft(patch)
        cfg["enabled"] = True  # Testing a draft is an explicit request to use it.
        cfg = validate_config({}, cfg)
        endpoint = proxy_for(SimpleNamespace(proxy_config=cfg), target)
        started = time.monotonic()
        result: dict[str, Any] = {"target": target, "tested_at": time.time(), "version": self.current()["version"], "draft": True}
        try:
            with TransportOpener(endpoint).open(TEST_TARGETS[target], timeout=10) as response:
                response.read(1024)
            result.update(success=True, stage="target", message="代理连接及目标请求成功")
        except urllib.error.HTTPError as exc:
            result.update(success=False, stage="authentication" if exc.code == 407 else "target", message=f"HTTP {exc.code}")
            exc.close()
        except urllib.error.URLError as exc:
            # Inspect exception types/causes privately, never expose their text.
            chain, descriptions = [], []
            cause: BaseException = exc
            for _ in range(8):
                chain.append(type(cause).__name__)
                descriptions.append(str(cause))
                next_cause = getattr(cause, "__cause__", None) or getattr(cause, "reason", None) or getattr(cause, "original_error", None)
                if not isinstance(next_cause, BaseException):
                    break
                cause = next_cause
            stage = "certificate" if any("SSL" in x or "Certificate" in x for x in chain) else "connection"
            if any("407" in text or "SOCKS5 authentication" in text or "authentication failed" in text.lower() for text in descriptions):
                stage = "authentication"
            result.update(success=False, stage=stage, message={"certificate": "证书校验失败", "authentication": "代理认证失败"}.get(stage, "代理连接失败或超时"))
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        self.last_test = result
        return {"ok": True, "result": result}
