"""Fail-closed authentication, exact host filtering and pinned DNS for proxy.py.

ANIPLAYER_PROXYGUARD_CREDFILE configures a username/password file. A configured
but invalid file denies access. Without this variable, only an explicit loopback
listener permits unauthenticated access. ANIPLAYER_PROXYGUARD_FILTERED_HOSTS is
an optional JSON array of exact hostnames (case/IDNA/trailing-dot normalized);
subdomains are not implicitly matched. Invalid configuration denies all access.

Every DNS answer must be globally routable and unicast. The selected validated
numeric address is passed through resolve_dns, preserving the original Host and
TLS hostname. Connection pooling must remain disabled because proxy.py's pool
bypasses this address override. No cross-request DNS authorization cache exists.
"""
from __future__ import annotations

import base64
import hmac
import ipaddress
import json
import os
import re
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .proxy_contract import BLOCK_PRIVATE_ENV as BLOCK_PRIVATE_ENV
from .proxy_contract import CREDFILE_ENV, FILTERED_HOSTS_ENV
from .rules.netaddr import nat64_embedded_ipv4, sixtofour_embedded_ipv4

try:
    from proxy.http.exception.http_request_rejected import HttpRequestRejected
    from proxy.http.exception.proxy_auth_failed import ProxyAuthenticationFailed
    from proxy.http.parser import HttpParser
    from proxy.http.proxy import HttpProxyBasePlugin
except ImportError:  # pragma: no cover
    HttpProxyBasePlugin = object  # type: ignore[assignment,misc]
    HttpRequestRejected = Exception  # type: ignore[assignment,misc]
    ProxyAuthenticationFailed = Exception  # type: ignore[assignment,misc]
    HttpParser = Any  # type: ignore[assignment,misc]

def _normalize_host(host: Any) -> str:
    if isinstance(host, bytes):
        host = host.decode("ascii")
    host = str(host or "").strip().removesuffix(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or "%" in host:
        raise ValueError("invalid host")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        host = host.encode("idna").decode("ascii").lower()
        if len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            raise ValueError("invalid hostname") from None
        return str(host)


def _public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4 映射、NAT64 与 6to4 内嵌 IPv4 都按内嵌地址判定(外层 is_global
        # 恒为 True, 不能只看外层; 网关会翻译内嵌目标)。
        ip = ip.ipv4_mapped or nat64_embedded_ipv4(ip) or sixtofour_embedded_ipv4(ip) or ip
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified


def _resolve_public(host: str) -> str:
    host = _normalize_host(host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        # getaddrinfo uses the operating system resolver's configured timeout.
        # Do not spawn timeout threads: abandoned DNS workers permit resource DoS.
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        addresses = [str(info[4][0]) for info in infos]
    else:
        addresses = [host]
    if not addresses or any(not _public_address(ip) for ip in addresses):
        raise ValueError("non-public target")
    return addresses[0]


def is_private_target(host: Any, *, resolve: bool = True, now: float | None = None) -> tuple[bool, str]:
    """Compatibility classifier; no stale allow/deny cache is retained."""
    try:
        host = _normalize_host(host)
        if not resolve:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                return host in {"localhost", "host.docker.internal"}, "resolution-disabled"
        _resolve_public(host)
        return False, "public"
    except (OSError, ValueError, UnicodeError):
        return True, "private-or-unresolvable"


def confirmed_non_public_target(host: Any) -> bool:
    """True only when the host is malformed or resolves to a non-public address.

    与 is_private_target 的差别: DNS 暂时失败(OSError)返回 False, 让调用方
    自己的传输层重试语义接手(生产 DNS 间歇抖动是常态, 不能当 SSRF 拒绝);
    只有「确实解析出非公网地址」或「主机形态非法」才判 True。供 RSS 刷新
    逐次复核等需要保留重试语义的出网前门禁使用(安全扫描 2026-10-26)。
    """
    try:
        normalized = _normalize_host(host)
    except (ValueError, UnicodeError):
        return True
    try:
        _resolve_public(normalized)
    except OSError:
        return False
    except ValueError:
        return True
    return False


def _load_credentials(path_env: str) -> tuple[str, str] | None:
    try:
        path = os.environ.get(path_env, "")
        if not path:
            return None
        with Path(path).open(encoding="utf-8") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None
        fields = {}
        for line in raw.splitlines():
            key, sep, value = line.partition("=")
            key = key.strip().lower()
            if not sep or key not in {"username", "password"} or key in fields or not value.strip():
                return None
            fields[key] = value.strip()
        if set(fields) != {"username", "password"} or ":" in fields["username"]:
            return None
        return fields["username"], fields["password"]
    except (OSError, UnicodeError, ValueError):
        return None


def _authorized(request: Any, credfile_env: str) -> bool:
    expected = _load_credentials(credfile_env)
    if expected is None:
        return False
    headers = request.headers or {}
    token = headers.get(b"proxy-authorization") or headers.get(b"Proxy-Authorization")
    if isinstance(token, (list, tuple)):
        token = token[1] if len(token) == 2 else None
    try:
        if isinstance(token, bytes):
            token = token.decode("ascii")
        parts = (token or "").split()
        if len(parts) != 2 or parts[0].lower() != "basic" or len(parts[1]) > 16384:
            return False
        supplied = base64.b64decode(parts[1], validate=True)
        return hmac.compare_digest(supplied, f"{expected[0]}:{expected[1]}".encode())
    except (ValueError, UnicodeError):
        return False


def _blocked_target(request: Any) -> tuple[bool, str]:
    return is_private_target(getattr(request, "host", None))


def _filtered(host: str) -> bool:
    raw = os.environ.get(FILTERED_HOSTS_ENV, "[]")
    if len(raw) > 65536:
        raise ValueError("filter too large")
    entries = json.loads(raw)
    if not isinstance(entries, list) or len(entries) > 1024 or any(not isinstance(value, str) for value in entries):
        raise ValueError("invalid host filter")
    return host in {_normalize_host(value) for value in entries}


class ProxyGuardPlugin(HttpProxyBasePlugin):
    """Validate before connecting, then override DNS with that exact address."""

    def before_upstream_connection(self, request: HttpParser) -> HttpParser | None:
        self._validated_target = None
        if CREDFILE_ENV in os.environ:
            authorized = _authorized(request, CREDFILE_ENV)
        else:
            try:
                listeners = [self.flags.hostname, *(getattr(self.flags, "hostnames", None) or [])]
                authorized = all(ipaddress.ip_address(str(host)).is_loopback for host in listeners)
            except (AttributeError, ValueError):
                authorized = False
        if not authorized:
            raise ProxyAuthenticationFailed()
        try:
            if getattr(self.flags, "enable_conn_pool", False):
                raise ValueError("connection pooling bypasses DNS pin")
            host = _normalize_host(request.host)
            if _filtered(host):
                raise ValueError("filtered host")
            address = _resolve_public(host)
            self._validated_target = (host, request.port, address)
        except (OSError, ValueError, UnicodeError):
            body = b"blocked: forbidden or unresolvable target"
            self.client.queue(memoryview(
                b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain; charset=utf-8\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
            ))
            return None
        return request

    def handle_client_request(self, request: HttpParser) -> HttpParser | None:
        # proxy.py invokes this both for the initial request (even after a
        # before_upstream_connection rejection) and each HTTP keep-alive request.
        # Its pipeline path does NOT remove Proxy-Authorization for plugins.
        target = getattr(self, "_validated_target", None)
        if target is None:
            return None
        if CREDFILE_ENV in os.environ and not _authorized(request, CREDFILE_ENV):
            raise ProxyAuthenticationFailed()
        try:
            host = _normalize_host(request.host)
            if (host, request.port) != target[:2] or _filtered(host):
                raise ValueError("target changed on established connection")
            header = (request.headers or {}).get(b"host")
            if header is not None:
                authority = urlsplit("//" + header[1].decode("ascii"))
                header_port = authority.port if authority.port is not None else request.port
                if authority.username is not None or authority.password is not None or authority.path or authority.query or authority.fragment:
                    raise ValueError("invalid Host header")
                if (_normalize_host(authority.hostname), header_port) != target[:2]:
                    raise ValueError("Host header does not match upstream")
        except (ValueError, UnicodeError):
            raise HttpRequestRejected(status_code=403, reason=b"Forbidden", body=b"blocked: upstream target mismatch") from None
        request.del_headers([b"proxy-authorization", b"proxy-connection"])
        return request

    def resolve_dns(self, host: str, port: int) -> tuple[str, None]:
        target = getattr(self, "_validated_target", None)
        if target is None or (_normalize_host(host), port) != target[:2]:
            raise OSError("upstream target was not validated")
        return target[2], None
