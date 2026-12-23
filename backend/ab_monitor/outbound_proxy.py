"""Explicit application proxy routes, unaffected by ambient bypass settings."""
from __future__ import annotations

import base64
import contextlib
import ipaddress
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any, cast

from .capabilities.thread_timing import observed_thread
from .outbound_transport_pool import ConnectionPools, route_key, transport_manager
from .proxy_contract import (
    CORE_DEFAULT_MIXED_PORT,
    CORE_ENABLED_KEY,
    CORE_PORT_KEY,
    CORE_USE_FOR_APP_KEY,
)
from .rules.netaddr import nat64_embedded_ipv4, sixtofour_embedded_ipv4

# proxy_for 是图片本地化、AI 调用、RSS 抓取等高频路径的必经点, 而其配置
# provider(legacy private_payload)每次调用都会从 SQLite 全量重读设置。
# 生产实测(2026-09-29): 媒体库 2700 条目 x 每条几十张图片的封面本地化把
# worker 主循环与 web 连接池同时拖垮(QueuePool 15 连接耗尽, 请求 30s 超时)。
# 这里给 provider 结果加秒级 TTL: 高频路径每 3 秒至多重读一次设置;
# 管理端改代理配置最迟 3 秒生效, 对该场景完全够用。
PROXY_CONFIG_CACHE_TTL_SECONDS = 3.0
_PROXY_CONFIG_CACHE_ATTR = "_proxy_config_cached"


def invalidate_proxy_config_cache(settings: Any) -> None:
    """Drop the cached proxy config so the next config_for() re-reads settings."""
    with contextlib.suppress(Exception):
        setattr(settings, _PROXY_CONFIG_CACHE_ATTR, None)


class ExplicitProxyHandler(urllib.request.ProxyHandler):
    """Honor an explicit route even when environment/system bypass rules exist."""

    def proxy_open(self, req: Any, proxy: str, type: str) -> Any:
        if proxy == "disabled://builtin-proxy":
            raise urllib.error.URLError("内建代理未启用，请先启用所选代理")
        parsed = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise urllib.error.URLError("Unsupported configured proxy")
        if parsed.username is not None:
            credentials = urllib.parse.unquote(parsed.username) + ":" + urllib.parse.unquote(parsed.password or "")
            auth = base64.b64encode(credentials.encode()).decode("ascii")
            # Do not carry proxy credentials through origin redirects.
            req.add_unredirected_header("Proxy-Authorization", "Basic " + auth)
        host = parsed.hostname
        if ":" in host:
            host = "[" + host + "]"
        if parsed.port:
            host += ":" + str(parsed.port)
        original_type = req.type
        req.set_proxy(host, parsed.scheme)
        if original_type == parsed.scheme or original_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not downgrade TLS or forward origin credentials to another origin."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        def origin(url: Any) -> tuple[str, str | None, int | None]:
            return url.scheme.lower(), url.hostname, url.port or (443 if url.scheme == "https" else 80)
        sensitive = {"authorization", "api-key", "x-api-key", "cookie"}
        credentialed = any(key.lower() in sensitive for key, _value in req.header_items())
        if (old.scheme == "https" and new.scheme != "https") or (credentialed and origin(old) != origin(new)):
            raise urllib.error.HTTPError(req.full_url, code, "Unsafe credential or transport redirect rejected", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_outbound_opener(proxy: str | None) -> Any:
    return urllib.request.build_opener(ExplicitProxyHandler({"http": proxy, "https": proxy})
                                       if proxy else urllib.request.ProxyHandler({}), SafeRedirectHandler())


def _is_public_host(host: str) -> bool:
    """Best-effort DNS classification for redirect hardening.

    Resolves only when a redirect is followed, never on the initial request.
    Mixed or unresolvable answers are treated as non-public.
    """
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError:
            return False
        addresses = [str(info[4][0]).split("%", 1)[0] for info in infos]
    if not addresses:
        return False
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        else:
            # NAT64 外层 is_global 恒 True, 按内嵌 IPv4 判定(64:ff9b::/96)。
            ip = nat64_embedded_ipv4(ip) or sixtofour_embedded_ipv4(ip) or ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    return True


# Purpose is supplied by the feature entrypoint, never inferred from the host.
PROXY_PURPOSES = frozenset({"bangumi", "mikan", "metadata", "tmdb", "subtitles", "opensubtitles", "agent_web", "pikpak", "asr_transcribe"})
CONFIG_KEY = "outbound_proxy_config"


def default_config() -> dict[str, Any]:
    return {"version": 0, "enabled": False, "protocol": "http", "host": "", "port": 8080,
            "username": "", "password": "", "ca_pem": "", "ai_domains": {}, "asr_direct": False}


def configured_proxy_config(services: Any) -> dict[str, Any]:
    """The administrator-saved standalone upstream, without core takeover."""
    raw = services.get(CONFIG_KEY) if isinstance(services, dict) else None
    return dict(raw) if isinstance(raw, dict) else default_config()


def effective_config_from_services(services: Any) -> dict[str, Any]:
    """Effective egress config: core loopback when it owns application traffic."""
    cfg = configured_proxy_config(services)
    if isinstance(services, dict) and services.get(CORE_ENABLED_KEY) and services.get(CORE_USE_FOR_APP_KEY):
        port = services.get(CORE_PORT_KEY)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            port = CORE_DEFAULT_MIXED_PORT
        cfg = {
            **cfg, "enabled": True, "protocol": "http", "host": "127.0.0.1", "port": port,
            "username": "", "password": "", "ca_pem": "",
        }
    return cfg


def effective_proxy_available(services: Any) -> bool:
    """True when purpose-routed traffic actually has a usable upstream."""
    try:
        cfg = validate_config({}, effective_config_from_services(services))
    except (ValueError, TypeError, AttributeError):
        return False
    return bool(cfg["enabled"] and cfg["host"])


def normalize_host(value: str) -> str:
    import ipaddress
    text = value.strip().rstrip(".").lower()
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    try:
        text = text.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("服务器地址或域名无效") from exc
    if not text or len(text) > 253 or any(not x or len(x) > 63 or x.startswith("-") or x.endswith("-") or not all(c.isalnum() or c == "-" for c in x) for x in text.split(".")):
        raise ValueError("请填写主机名或 IP，不要包含协议、路径或端口")
    return text


def validate_config(patch: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    import ssl
    if not isinstance(patch, dict):
        raise ValueError("代理配置必须为对象")
    result = {**default_config(), **(current or {})}
    allowed = set(result) | {"clear_password", "clear_ca"}
    if set(patch) - allowed:
        raise ValueError("代理配置包含未知字段")
    for key in ("enabled", "clear_password", "clear_ca", "asr_direct"):
        if key in patch and type(patch[key]) is not bool:
            raise ValueError("开关必须为布尔值")
    for key in ("protocol", "host", "username", "password", "ca_pem"):
        if key in patch and not isinstance(patch[key], str):
            raise ValueError("配置字段必须为字符串")
    result.update({k: v for k, v in patch.items() if k not in {"version", "clear_password", "clear_ca", "password", "ca_pem"}})
    if patch.get("password"):
        result["password"] = patch["password"]
    if patch.get("ca_pem"):
        result["ca_pem"] = patch["ca_pem"]
    if patch.get("clear_password"):
        result["password"] = ""
    if patch.get("clear_ca"):
        result["ca_pem"] = ""
    if result["protocol"] not in {"http", "https", "socks5"}:
        raise ValueError("只支持 HTTP、HTTPS、SOCKS5 代理")
    if type(result["port"]) is not int or not 1 <= result["port"] <= 65535:
        raise ValueError("代理端口必须为 1–65535 的整数")
    if result["host"] or result["enabled"]:
        result["host"] = normalize_host(result["host"])
    for key in ("username", "password"):
        if len(result[key]) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in result[key]):
            raise ValueError("认证信息过长或包含控制字符")
    if ":" in result["username"]:
        raise ValueError("代理用户名不能包含冒号")
    if result["protocol"] == "socks5" and any(len(result[k].encode()) > 255 for k in ("username", "password")):
        raise ValueError("SOCKS5 认证信息不能超过 255 字节")
    domains = result["ai_domains"]
    if not isinstance(domains, dict) or len(domains) > 256 or any(not isinstance(k, str) or type(v) is not bool for k, v in domains.items()):
        raise ValueError("AI 域名开关无效")
    result["ai_domains"] = {normalize_host(k): v for k, v in domains.items()}
    ca = result["ca_pem"]
    if ca:
        if len(ca) > 128 * 1024 or "PRIVATE KEY" in ca:
            raise ValueError("CA 文件必须为不含私钥的 PEM 证书")
        try:
            ssl.create_default_context().load_verify_locations(cadata=ca)
        except (ValueError, ssl.SSLError) as exc:
            raise ValueError("CA 证书无效") from exc
    return result


class ProxyEndpoint(str):
    ca_pem: str

    def __new__(cls, value: str, ca_pem: str = "") -> ProxyEndpoint:
        obj = super().__new__(cls, value)
        obj.ca_pem = ca_pem
        return obj


def config_for(settings: Any) -> dict[str, Any]:
    provider = getattr(settings, "proxy_config_provider", None)
    if not callable(provider):
        return getattr(settings, "proxy_config", default_config())
    now = time.monotonic()
    cache = getattr(settings, _PROXY_CONFIG_CACHE_ATTR, None)
    if isinstance(cache, tuple) and now - cache[0] < PROXY_CONFIG_CACHE_TTL_SECONDS:
        return cast(dict[str, Any], cache[1])
    cfg = cast(dict[str, Any], provider())
    with contextlib.suppress(Exception):
        setattr(settings, _PROXY_CONFIG_CACHE_ATTR, (now, cfg))
    return cfg


def proxy_for(settings: Any, purpose: str, url: str = "", *, ai_proxy_enabled: bool | None = None) -> ProxyEndpoint | None:
    cfg = config_for(settings)
    if not cfg.get("enabled"):
        return None
    raw_host = urllib.parse.urlsplit(url).hostname
    host = normalize_host(raw_host) if raw_host else ""
    # asr_direct: ASR 音频上传体积大, 代理节点上行拥塞时会持续拥死连接
    # (生产实测: 3MB 上传经核心 6 分钟不出, 直连 2.3s 完成) —— 允许
    # 管理员按需把语音识别这一路切直连, 其余 purpose 语义不变。
    if purpose == "asr_transcribe" and cfg.get("asr_direct"):
        return None
    domains = cfg.get("ai_domains")
    ai_selected = (domains.get(host, False) if isinstance(domains, dict) else False) if ai_proxy_enabled is None else ai_proxy_enabled
    selected = purpose in PROXY_PURPOSES or (purpose == "ai_model" and ai_selected)
    if not selected:
        return None
    # Invalid persisted enabled configuration must never silently become DIRECT.
    cfg = validate_config({}, cfg)
    authority = cfg["host"]
    if ":" in authority:
        authority = "[" + authority + "]"
    credentials = ""
    if cfg["username"] or cfg["password"]:
        credentials = urllib.parse.quote(cfg["username"], safe="") + ":" + urllib.parse.quote(cfg["password"], safe="") + "@"
    scheme = "socks5h" if cfg["protocol"] == "socks5" else cfg["protocol"]
    return ProxyEndpoint(f"{scheme}://{credentials}{authority}:{cfg['port']}", cfg["ca_pem"])


class TransportResponse:
    def __init__(self, raw: Any, manager: Any, url: str, release: Callable[[], None] | None = None):
        from email.message import Message
        self.raw, self.manager, self.url = raw, manager, url
        self._release_manager, self._released = release, False
        self.status = self.code = raw.status
        self.headers = Message()
        for name, value in raw.headers.items():
            self.headers[name] = value

    def read(self, amount: int | None = None) -> bytes:
        try:
            return bytes(self.raw.read(amount, decode_content=True))
        except Exception as exc:
            raise urllib.error.URLError("响应读取失败") from exc

    def __iter__(self) -> Iterator[bytes]:
        # SSE 流式消费按行迭代响应(model_client._chat_tools_stream_impl 的
        # ``iter(resp)``)。缺这个方法会抛 TypeError, 令 AI 流式调用在生产
        # 每次都静默降级非流式(2026-11-30 审查实锤); 委派给底层
        # urllib3 HTTPResponse 的行迭代(decode_content 语义与其一致)。
        return iter(self.raw)

    @property
    def closed(self) -> bool:
        # urllib 的 addbase.__enter__ 会检查 fp.closed; 缺这个属性会让
        # `with response:` 在异常路径(HTTPError 分支)抛 AttributeError
        # (生产实锤: /api/v1/danmaku 兜底 500)。
        raw = getattr(self, "raw", None)
        return bool(getattr(raw, "closed", False))

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def geturl(self) -> str:
        return self.url

    def getcode(self) -> int:
        return int(self.status)

    def info(self) -> Any:
        return self.headers

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            self.raw.close()
            if self._release_manager is not None:
                self.raw.release_conn()
        finally:
            if self._release_manager is not None:
                self._release_manager()
            else:
                self.manager.clear()

    def __enter__(self) -> TransportResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class TransportOpener:
    """Small urllib-compatible adapter; each redirect retains the selected route."""
    def __init__(self, proxy: str | None, *, follow_redirects: bool = True,
                 pinned_ip: str | None = None, real_host: str | None = None, pools: ConnectionPools | None = None):
        self.proxy = proxy
        self.follow_redirects = follow_redirects
        self.pinned_ip, self.real_host = pinned_ip, real_host
        self.pools = pools

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> TransportResponse:
        import urllib3
        req = request if isinstance(request, urllib.request.Request) else urllib.request.Request(request, data=data)
        for _hop in range(6):
            url = req.full_url
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise urllib.error.URLError("请求地址无效")
            headers = dict(req.header_items())
            for key in list(headers):
                if key.lower() in {"proxy-authorization", "proxy-connection"}:
                    del headers[key]
            tls_host = None
            if self.pinned_ip:
                # Never allow a caller to pin once and then follow a new host.
                if self.follow_redirects:
                    raise ValueError("固定地址请求必须逐跳验证")
                host = self.real_host or parsed.hostname
                headers["Host"] = (f"[{host}]" if ":" in host else host) + (f":{parsed.port}" if parsed.port else "")
                ip = f"[{self.pinned_ip}]" if ":" in self.pinned_ip else self.pinned_ip
                url = urllib.parse.urlunsplit(parsed._replace(netloc=ip + (f":{parsed.port}" if parsed.port else "")))
                if parsed.scheme == "https":
                    tls_host = host
            manager: Any = None
            release = None
            try:
                if self.pools is not None:
                    manager, release = self.pools.acquire(route_key(self.proxy, tls_host),
                        partial(transport_manager, self.proxy, tls_host, shared=True))
                else:
                    manager = transport_manager(self.proxy, tls_host)
                raw = manager.request(req.get_method(), url, body=req.data, headers=headers,
                                      timeout=urllib3.Timeout(total=timeout), redirect=False, preload_content=False)
            except Exception as exc:
                if release is not None:
                    release()
                elif manager is not None:
                    manager.clear()
                # Never expose proxy URLs, credentials or query tokens in errors.
                kind = type(exc).__name__
                raise urllib.error.URLError(f"网络连接失败 ({kind})") from exc
            response = TransportResponse(raw, manager, req.full_url, release)
            if raw.status in {301, 302, 303, 307, 308} and self.follow_redirects:
                location = raw.headers.get("Location")
                if not location:
                    response.close()
                    raise urllib.error.HTTPError(req.full_url, raw.status, "重定向缺少目标地址", response.headers, None)
                target = urllib.parse.urljoin(req.full_url, location)
                old_host = urllib.parse.urlsplit(req.full_url).hostname or ""
                new_host = urllib.parse.urlsplit(target).hostname or ""
                if old_host and new_host and _is_public_host(old_host) and not _is_public_host(new_host):
                    response.close()
                    raise urllib.error.HTTPError(
                        req.full_url, raw.status, "重定向目标不是公网地址", response.headers, None,
                    )
                try:
                    redirected = SafeRedirectHandler().redirect_request(req, None, raw.status, "redirect", response.headers, target)
                finally:
                    response.close()
                if redirected is None:
                    raise urllib.error.HTTPError(req.full_url, raw.status, "不支持的重定向", response.headers, None)
                req = redirected
                continue
            if raw.status >= 400 or (300 <= raw.status < 400 and not self.follow_redirects):
                raise urllib.error.HTTPError(req.full_url, raw.status, f"HTTP {raw.status}", response.headers, cast(Any, response))
            return response
        raise urllib.error.URLError("重定向次数过多")


class PurposeOpener:
    def __init__(self, settings: Any, purpose: str, *, ai_proxy_enabled: bool | None = None):
        self.settings, self.purpose = settings, purpose
        self.ai_proxy_enabled = ai_proxy_enabled

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> TransportResponse:
        url = request.full_url if isinstance(request, urllib.request.Request) else request
        return TransportOpener(proxy_for(self.settings, self.purpose, url, ai_proxy_enabled=self.ai_proxy_enabled)).open(request, data, timeout)

    def open_public(
        self,
        request: Any,
        data: bytes | None = None,
        timeout: float = 20,
        *,
        pin_target: Callable[[str], tuple[str, str]],
    ) -> TransportResponse:
        """Open one public target; every hop is validated in its own resolution round.

        RSS/种子旁路修复(安全审查 2026-11-05 P1): 旧路径门禁解析一次、
        传输连接再解析一次, DNS rebinding 可在两轮之间切内网。直连分支
        把 pin_target 返回的同一轮解析结果钉进连接(pinned_ip); 代理分支
        CONNECT 必须保持域名(钉扎 IP 会被代理按 IP 规则直连出网, 击穿
        域名分流——2026-09-28 全站图片 502 根因, 勿回退), 只取 pin_target
        的逐跳校验性。重定向不沿用上一跳的解析, 每跳重新校验。
        """
        current: Any = request
        for _hop in range(6):
            req = current if isinstance(current, urllib.request.Request) else urllib.request.Request(current, data=data)
            url = req.full_url
            proxy = proxy_for(self.settings, self.purpose, url, ai_proxy_enabled=self.ai_proxy_enabled)
            if proxy:
                pin_target(url)
                opener = TransportOpener(proxy, follow_redirects=False)
            else:
                pinned_ip, real_host = pin_target(url)
                opener = TransportOpener(None, follow_redirects=False, pinned_ip=pinned_ip, real_host=real_host)
            try:
                return opener.open(req, timeout=timeout)
            except urllib.error.HTTPError as exc:
                if exc.code not in {301, 302, 303, 307, 308}:
                    raise
                try:
                    location = exc.headers.get("Location") or ""
                finally:
                    exc.close()
                if not location:
                    raise ValueError("重定向缺少目标地址") from None
                current = urllib.parse.urljoin(url, location)
        raise ValueError("重定向次数过多")


def build_purpose_opener(settings: Any, purpose: str, *, ai_proxy_enabled: bool | None = None) -> PurposeOpener:
    return PurposeOpener(settings, purpose, ai_proxy_enabled=ai_proxy_enabled)


class DirectFirstOpener:
    """Unified outbound opener that tries direct transport first and falls back to purpose proxy on failure.

    Used for domestic services (e.g. NetEase Cloud Music NCM-AFP) that suffer risk-control or timeouts
    when forced through an overseas metadata proxy, while retaining unified TransportOpener hardening
    and automatic proxy fallback when direct egress is unavailable.
    """

    def __init__(self, settings: Any, fallback_purpose: str, *, ai_proxy_enabled: bool | None = None):
        self.settings = settings
        self.fallback_purpose = fallback_purpose
        self.ai_proxy_enabled = ai_proxy_enabled

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> TransportResponse:
        url = request.full_url if isinstance(request, urllib.request.Request) else request
        try:
            return TransportOpener(None).open(request, data, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code not in {403, 429}:
                raise
            proxy = proxy_for(self.settings, self.fallback_purpose, url, ai_proxy_enabled=self.ai_proxy_enabled)
            if not proxy:
                raise
            with contextlib.suppress(Exception):
                exc.close()
            return TransportOpener(proxy).open(request, data, timeout)
        except (urllib.error.URLError, OSError):
            proxy = proxy_for(self.settings, self.fallback_purpose, url, ai_proxy_enabled=self.ai_proxy_enabled)
            if not proxy:
                raise
            return TransportOpener(proxy).open(request, data, timeout)


def build_direct_first_opener(
    settings: Any,
    fallback_purpose: str,
    *,
    ai_proxy_enabled: bool | None = None,
) -> DirectFirstOpener:
    return DirectFirstOpener(settings, fallback_purpose, ai_proxy_enabled=ai_proxy_enabled)


class AsyncPurposeClient:
    """Async facade for existing web adapters, sharing the verified transport."""
    def __init__(self, settings: Any, purpose: str, *, timeout: float = 20, follow_redirects: bool = False,
                 max_response_bytes: int = 8 * 1024 * 1024, reuse_connections: bool = False):
        self.settings, self.purpose = settings, purpose
        self.timeout, self.follow_redirects = timeout, follow_redirects
        self.max_response_bytes = max_response_bytes
        self._pools = ConnectionPools() if reuse_connections else None

    async def __aenter__(self) -> AsyncPurposeClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._pools is not None:
            self._pools.close()

    async def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                      params: Any = None, data: Any = None, json: Any = None) -> Any:
        import json as json_module

        import httpx
        parsed_url = urllib.parse.urlsplit(url)
        # Error objects may be logged: never echo query tokens back in them.
        error_url = urllib.parse.urlunsplit(parsed_url._replace(query="", fragment=""))
        if self._pools is not None and self._pools.closed:
            raise httpx.RequestError("provider transport is closed", request=httpx.Request(method, error_url))
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        request_headers = dict(headers or {})
        if json is not None:
            data = json_module.dumps(json).encode()
            request_headers.setdefault("Content-Type", "application/json")
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data).encode()
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        req = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        endpoint = proxy_for(self.settings, self.purpose, url)
        def perform() -> Any:
            response: Any
            try:
                response = TransportOpener(endpoint, follow_redirects=self.follow_redirects, pools=self._pools).open(req, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                response = exc
            # 不用 `with response:`: TransportResponse 与 HTTPError 的上下文
            # 协议实现不一致(HTTPError 走 urllib addbase.__enter__ 会检查
            # fp.closed), 异常路径曾 AttributeError → /api/v1/danmaku 500。
            try:
                content = response.read(self.max_response_bytes + 1)
                if len(content) > self.max_response_bytes:
                    raise httpx.RequestError("响应内容超过安全大小限制", request=httpx.Request(method, error_url))
                headers = dict(response.headers)
                transport = response.fp if isinstance(response, urllib.error.HTTPError) else response
                extensions = {}
                if isinstance(transport, TransportResponse):
                    # urllib3 already decoded this bounded body. Retaining its
                    # wire Content-Encoding makes httpx decompress it twice.
                    headers = {name: value for name, value in headers.items()
                               if name.lower() not in {"content-encoding", "content-length"}}
                    headers["Content-Length"] = str(len(content))
                    extensions["aniplayer_wire_bytes"] = transport.raw.tell()
                return httpx.Response(response.getcode(), headers=headers, content=content,
                                      extensions=extensions, request=httpx.Request(method, url))
            finally:
                response.close()
        try:
            observations: dict[str, int | float] = {}
            result = await observed_thread(perform, observations)
            result.extensions['aniplayer_thread_timing'] = observations
            return result
        except urllib.error.URLError as exc:
            raise httpx.ConnectError("网络连接或响应读取失败", request=httpx.Request(method, error_url)) from exc

    async def get(self, url: str, **kwargs: Any) -> Any:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> Any:
        return await self.request("POST", url, **kwargs)
