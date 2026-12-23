from __future__ import annotations

import html.parser
import http.client
import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ..outbound_proxy import SafeRedirectHandler, TransportOpener
from ..rules.netaddr import nat64_embedded_ipv4, sixtofour_embedded_ipv4

# Agent 网页读取的安全上限(任意公网页面, 2MB 封顶)。
WEB_PAGE_MAX_BYTES = 2 * 1024 * 1024
MAGNET_PATTERN = re.compile(r"magnet:\?xt=urn:btih:[0-9A-Za-z]{4,64}(?:&[^\s\"'<>]*)*")


def validate_quark_share_url(value: Any) -> str:
    """严格校验夸克分享链接, 返回去空白后的原值。

    子串匹配 (`"pan.quark.cn/s/" in url`) 会被 query 携带绕过
    (https://evil.com/?x=pan.quark.cn/s/..) (VULN-033): 必须按 URL 解析,
    scheme 为 https、主机名恰为 pan.quark.cn、路径以 /s/ 开头。
    """
    url = str(value or "").strip()
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "pan.quark.cn"
        or not parsed.path.startswith("/s/")
    ):
        raise ValueError("需要有效的夸克网盘分享链接（https://pan.quark.cn/s/...）")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        del req, fp, code, msg, headers, newurl
        return None


class SafeLinkParser(html.parser.HTMLParser):
    """Bounded-shape HTML link extraction used by external-source adapters."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.links: list[tuple[str, str]] = []
        self._href = ""
        self._text: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "title":
            self._in_title = True
        if tag.lower() != "a":
            return
        values = {key.lower(): value or "" for key, value in attrs}
        self._href = values.get("href", "")
        self._text = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._href:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False
        if tag.lower() == "a" and self._href:
            text = re.sub(r"\s+", " ", " ".join(self._text)).strip()[:240]
            self.links.append((self._href, text))
            self._href = ""
            self._text = []


# Teredo 特殊用途前缀(出公网隧道)。被污染的本地 DNS 会稳定地把该前缀与
# 假 IPv4 混着投喂(2026-10-12 实测 dmhy 每一轮都携带 2001::/32, 30 轮 90 次),
# 使「任一非全球即拒」的判定把正常域名 100% 误杀、有界重试形同虚设。
# 豁免仅限 Teredo: 它经公网 Teredo 服务器转发, 不构成内网/回环/链路本地
# 可达路径; 6to4(2002::/16)内嵌 IPv4、NAT64(64:ff9b::/96)可翻译内网 v4,
# 二者一律不豁免。连接侧从不钉扎到隧道地址(见 _resolve_public_addresses)。
_TEREDO_NETWORK = ipaddress.ip_network("2001::/32")


def _is_tunnel_noise(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return isinstance(ip, ipaddress.IPv6Address) and ip in _TEREDO_NETWORK


def _reject_non_global(addresses: list[str]) -> None:
    """任一解析地址非全球可路由即拒绝(SSRF 门禁的地址判定段)。"""

    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("页面域名解析结果无效") from exc
        if _is_tunnel_noise(ip):
            continue
        # NAT64(64:ff9b::/96)与 6to4(2002::/16)外层 is_global 恒 True,
        # 必须按内嵌 IPv4 判定; 组播/保留/未指定段与 is_global 分开显式
        # 排除, 不依赖 stdlib 对特殊段的归类随版本波动(与另两门禁对齐)。
        ip = nat64_embedded_ipv4(ip) or sixtofour_embedded_ipv4(ip) or ip
        if ip.is_multicast or ip.is_reserved or ip.is_unspecified or not ip.is_global:
            raise ValueError("禁止读取内网、回环或保留地址")


def _resolve_public_addresses(host: str, port: int, *, attempts: int = 3) -> list[str]:
    """解析域名并返回一个全部为全球地址的解析结果(有界重试)。

    生产网络的本地 DNS 会被污染(2026-10-11 实证: bangumi.moe/share.dmhy.org
    间歇性解析到非全球保留地址), SSRF 门禁据此误杀本应经代理正常抓取的
    公网站点。解析器在污染/真实结果间轮换, 因此对「本轮解析含非全球地址」
    做有界重试(默认 3 次): 任何一轮拿到全全球地址即采用——对攻击者自控
    域名无效(其权威记录每轮都含内网地址, 每轮都被拒), 仅放行被污染干扰的
    正常域名; 直连分支用同一份通过校验的地址集钉扎连接, 重绑定防护
    (VULN-001)不回退。IP 字面量主机重试无意义, 一次判定即终局。
    """
    is_literal = False
    try:
        ipaddress.ip_address(host.strip("[]"))
        is_literal = True  # IP 字面量: 无轮换可言, 单次判定。
    except ValueError:
        pass
    rounds = 1 if is_literal else attempts
    last: ValueError | None = None
    for round_index in range(rounds):
        try:
            resolved = [str(row[4][0]).split("%", 1)[0] for row in socket.getaddrinfo(host, port)]
        except OSError as exc:
            raise ValueError("页面域名暂时无法解析") from exc
        addresses = list(dict.fromkeys(resolved))
        if not addresses:
            raise ValueError("页面域名没有可用地址")
        try:
            _reject_non_global(addresses)
        except ValueError as exc:
            last = exc
            if round_index < rounds - 1:
                time.sleep(0.2)
                continue
            raise
        # 隧道噪声地址剔除后再返回: 钉扎连接绝不使用 2001::/32; 剔除后为空
        # 说明本轮只有隧道地址, 视为没有可连接地址。
        usable = []
        for item in addresses:
            if _is_tunnel_noise(ipaddress.ip_address(item)):
                continue
            usable.append(item)
        if not usable:
            raise ValueError("页面域名没有可用地址")
        return usable
    raise last if last else ValueError("页面域名没有可用地址")


def validate_public_url(value: str) -> str:
    """Validate and canonicalize one public HTTP URL before every request."""

    parsed = urllib.parse.urlsplit(str(value or "").strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("只允许读取公网 HTTP/HTTPS 页面")
    if parsed.username or parsed.password:
        raise ValueError("页面地址不能包含登录凭据")
    port = parsed.port
    if port not in {None, 80, 443}:
        raise ValueError("页面地址只能使用标准 HTTP/HTTPS 端口")
    _resolve_public_addresses(parsed.hostname, port or (443 if parsed.scheme == "https" else 80))
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    clean = parsed._replace(fragment="", netloc=host + (f":{port}" if port else ""))
    return urllib.parse.urlunsplit(clean)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP to a validated IP while the Host header stays the real name."""

    def __init__(self, ip_address: str, real_host: str, port: int, timeout: float) -> None:
        super().__init__(real_host, port, timeout=timeout)
        self._pinned_ip = ip_address

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a validated IP with SNI + certificate checks on the real name."""

    def __init__(self, ip_address: str, real_host: str, port: int, timeout: float) -> None:
        self._tls_context = ssl.create_default_context()
        super().__init__(real_host, port, timeout=timeout, context=self._tls_context)
        self._pinned_ip = ip_address

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._tls_context.wrap_socket(self.sock, server_hostname=self.host)


def pinned_public_target(value: str) -> tuple[str, str]:
    """Validate one public http(s) target and resolve it once for pinning.

    RSS/种子与字幕下载旁路修复(安全审查 2026-11-05 P1/P2): 这些路径
    此前只做解析复核或不校验, 门禁轮与传输连接轮各解析一次, 存在 DNS
    rebinding TOCTOU。本函数返回的 IP 就是校验同一轮的解析结果, 直连
    分支必须用它建连。与 validate_public_url 的差异: 保留旁路目标的
    非常规端口(feed/种子历史行为); 其余语义同 VULN-001——fail-closed
    (解析失败即拒绝, 由调用方的整轮重试承担抖动), NAT64/6to4 内嵌与
    组播/保留段判定复用 _resolve_public_addresses。
    """
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("公开抓取地址必须指向公网 http/https 服务器")
    if parsed.username or parsed.password:
        raise ValueError("公开抓取地址不能包含登录凭据")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    # IP 字面量直接按地址分类判定, 不经解析器(与 proxy_guard 的字面量
    # 短路一致; 解析器只服务域名)。
    stripped = parsed.hostname.strip("[]")
    try:
        ipaddress.ip_address(stripped)
    except ValueError:
        addresses = _resolve_public_addresses(parsed.hostname, port)
    else:
        _reject_non_global([stripped])
        addresses = [stripped]
    return addresses[0], parsed.hostname


def _pinned_target(url: str) -> tuple[str, str, int, str, list[str]]:
    """Validate URL and resolve it once; returns (ip, host, port, path, ips).

    The request is sent to the returned IP only, closing the DNS-rebinding
    gap where validation and connection resolved differently (VULN-001):
    连接钉扎用的就是通过校验的那一份解析结果(同一轮), 校验与连接不解析两回。
    """
    canonical = validate_public_url(url)
    parsed = urllib.parse.urlsplit(canonical)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    addresses = _resolve_public_addresses(host, port)
    path = parsed.path or "/"
    if parsed.query:
        path += f"?{parsed.query}"
    return addresses[0], host, port, path, addresses


def _fetch_pinned(
    current: str,
    *,
    max_bytes: int,
    accepted_types: tuple[str, ...],
    max_redirects: int,
    method: str,
    data: bytes | None,
    headers: dict[str, str] | None,
) -> tuple[str, str, bytes]:
    connection: http.client.HTTPConnection | http.client.HTTPSConnection
    for _hop in range(max_redirects + 1):
        ip_address, host, port, path, _addresses = _pinned_target(current)
        if port == 443 and current.startswith("https://"):
            connection = _PinnedHTTPSConnection(ip_address, host, port, timeout=15)
        else:
            connection = _PinnedHTTPConnection(ip_address, host, port, timeout=15)
        request_headers = {
            "User-Agent": "AniPlayer-Agent/1.0",
            "Accept": "text/html, application/xhtml+xml, application/xml, application/rss+xml, application/atom+xml, application/json, application/x-bittorrent, */*;q=0.2",
            "Accept-Encoding": "identity",
            **(headers or {}),
        }
        try:
            # 注意: http.client 连接对象在 Py3.12 不支持 with 协议(实测 TypeError),
            # 必须显式 connect/close。
            connection.connect()
            connection.request(method, path, body=data, headers=request_headers)
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location") or ""
                response.read(0)
                if not location:
                    raise ValueError("页面重定向缺少目标地址")
                current = validate_public_url(urllib.parse.urljoin(current, location))
                continue
            if response.status >= 400:
                raise ValueError(f"页面返回 HTTP {response.status}")
            content_type = str(response.headers.get_content_type() or "application/octet-stream").lower()
            if accepted_types and not any(
                content_type == item or content_type.startswith(item) for item in accepted_types
            ):
                raise ValueError("页面内容类型不受支持")
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise ValueError("页面内容超过安全大小限制")
            content = response.read(max_bytes + 1)
            if len(content) > max_bytes:
                raise ValueError("页面内容超过安全大小限制")
            return current, content_type, content
        except (ValueError, http.client.HTTPException, OSError) as exc:
            if isinstance(exc, ValueError):
                raise
            raise ValueError("页面请求失败，地址可能不可达") from exc
        finally:
            connection.close()
    raise ValueError("页面重定向次数过多")


def fetch_public_bytes(
    value: str,
    *,
    max_bytes: int,
    accepted_types: tuple[str, ...],
    max_redirects: int,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
) -> tuple[str, str, bytes]:
    """Fetch a bounded public resource and revalidate every redirect target.

    VULN-001: without a proxy the request is pinned to an IP that was
    validated in the same resolution step, so DNS rebinding between
    validation and connection cannot reach internal addresses. With an
    outbound proxy the CONNECT target stays a hostname (逐跳公网校验保留):
    钉扎 IP 的 CONNECT 会击穿代理的域名分流——数字 IP 被代理按 IP 规则直连
    出网, 落在黑洞路由上, TLS 握手全部失败(2026-09-28 全站图片 502 根因)。
    """

    if proxy:
        current = validate_public_url(value)
        for _hop in range(max_redirects + 1):
            request_headers = {
                "User-Agent": "AniPlayer-Agent/1.0",
                "Accept": "text/html, application/xhtml+xml, application/xml, application/rss+xml, application/atom+xml, application/json, application/x-bittorrent, */*;q=0.2",
                **(headers or {}),
            }
            request = urllib.request.Request(
                current,
                data=data,
                headers=request_headers,
                method=method,
            )
            # SSRF 门禁: 逐跳校验目标域名解析为公网地址(不解析结果不进连接)。
            _pinned_target(current)
            # CONNECT 保持域名: 经代理钉扎 IP 会击穿域名分流(见 docstring)。
            opener = TransportOpener(proxy, follow_redirects=False)
            try:
                response = opener.open(request, timeout=15)
            except urllib.error.HTTPError as exc:
                try:
                    if exc.code not in {301, 302, 303, 307, 308}:
                        raise ValueError(f"页面返回 HTTP {exc.code}") from exc
                    location = exc.headers.get("Location") or ""
                    if not location:
                        raise ValueError("页面重定向缺少目标地址") from exc
                    target = validate_public_url(urllib.parse.urljoin(current, location))
                    SafeRedirectHandler().redirect_request(request, None, exc.code, "redirect", exc.headers, target)
                finally:
                    exc.close()
                current = target
                continue
            with response:
                content_type = str(response.headers.get_content_type() or "application/octet-stream").lower()
                if accepted_types and not any(
                    content_type == item or content_type.startswith(item) for item in accepted_types
                ):
                    raise ValueError("页面内容类型不受支持")
                declared = response.headers.get("Content-Length")
                if declared:
                    try:
                        declared_size = int(declared)
                    except ValueError:
                        declared_size = 0
                    if declared_size > max_bytes:
                        raise ValueError("页面内容超过安全大小限制")
                content = response.read(max_bytes + 1)
                if len(content) > max_bytes:
                    raise ValueError("页面内容超过安全大小限制")
                final_url = validate_public_url(str(response.geturl() or current))
                return final_url, content_type, content
        raise ValueError("页面重定向次数过多")

    return _fetch_pinned(
        validate_public_url(value),
        max_bytes=max_bytes,
        accepted_types=accepted_types,
        max_redirects=max_redirects,
        method=method,
        data=data,
        headers=headers,
    )
