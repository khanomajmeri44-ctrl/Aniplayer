"""RSS/种子旁路钉扎传输的焦点安全测试(安全审查 2026-11-05 P1)。

覆盖: pinned_public_target 同轮解析钉扎的判定面(IP 字面量与伪造 DNS 离线可测)
+ PurposeOpener.open_public 的直连钉扎/代理逐跳校验/重定向重校验分支
+ RssClient 把 pinned_public_target 接进公开抓取。真实域名解析行为由
test_security_scan_20261026 的既有门禁用例覆盖。
"""
from __future__ import annotations

import http.server
import socket
import threading
import urllib.error
import urllib.request

import pytest
from ab_monitor.agents.network import pinned_public_target
from ab_monitor.outbound_proxy import PurposeOpener

# ---- pinned_public_target: 判定面(IP 字面量, 离线) ----


def test_pinned_feed_target_accepts_public_literal_and_custom_port() -> None:
    ip, host = pinned_public_target("http://93.184.216.34:8080/feed")
    assert (ip, host) == ("93.184.216.34", "93.184.216.34")


def test_pinned_feed_target_accepts_global_ipv6_literal() -> None:
    ip, _host = pinned_public_target("http://[2606:4700:4700::1111]/rss")
    assert ip == "2606:4700:4700::1111"


@pytest.mark.parametrize("bad", [
    "http://127.0.0.1/rss",
    "http://10.0.0.5/rss",
    "http://10.220.1.10/rss",
    "http://169.254.169.254/latest/meta-data",
    "http://100.64.0.10/rss",
    "http://198.18.0.5/rss",
    "http://[::1]/rss",
    "http://[fe80::1]/rss",
    "http://[64:ff9b::7f00:1]/rss",   # NAT64 内嵌 127.0.0.1
    "http://[2002:7f00:1::]/rss",     # 6to4 内嵌 127.0.0.1(本批新增判定)
    "ftp://93.184.216.34/feed",
    "http://user:pass@93.184.216.34/feed",
    "not a url",
    "",
])
def test_pinned_feed_target_rejects_non_public_or_malformed(bad: str) -> None:
    with pytest.raises(ValueError):
        pinned_public_target(bad)


def test_pinned_feed_target_hostname_resolves_then_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int]] = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        calls.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    ip, host = pinned_public_target("https://feeds.example.test/rss")
    assert (ip, host) == ("93.184.216.34", "feeds.example.test")
    assert calls == [("feeds.example.test", 443)]


def test_pinned_feed_target_rejects_when_any_round_resolves_private(monkeypatch: pytest.MonkeyPatch) -> None:
    # 攻击者自控域名: 权威记录每轮都含内网地址 → 有界重试不构成绕过。
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.220.1.5", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError):
        pinned_public_target("https://evil.example.test/rss")


# ---- PurposeOpener.open_public: 分支路由与逐跳校验 ----


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
        elif self.path == "/missing":
            self.send_response(404)
            self.end_headers()
        else:
            body = b"final-body"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture()
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_open_public_pins_direct_route_and_revalidates_redirects(local_server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ab_monitor.outbound_proxy.proxy_for", lambda *args, **kwargs: None)
    pinned: list[str] = []

    def pin(url: str) -> tuple[str, str]:
        pinned.append(url)
        return "127.0.0.1", "localhost"

    opener = PurposeOpener(object(), "general")
    request = urllib.request.Request(f"http://localhost:{local_server}/redirect")
    with opener.open_public(request, timeout=5, pin_target=pin) as response:
        assert response.read() == b"final-body"
    # 每跳(初始 + 重定向)各自校验一轮, 同轮解析结果进连接。
    assert len(pinned) == 2
    assert pinned[0].endswith("/redirect")
    assert pinned[1].endswith("/final")


def test_open_public_propagates_http_errors(local_server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ab_monitor.outbound_proxy.proxy_for", lambda *args, **kwargs: None)
    opener = PurposeOpener(object(), "general")
    request = urllib.request.Request(f"http://localhost:{local_server}/missing")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        opener.open_public(request, timeout=5, pin_target=lambda url: ("127.0.0.1", "localhost"))
    assert excinfo.value.code == 404


def test_open_public_proxy_branch_validates_before_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    # 代理分支: CONNECT 保持域名(钉扎会击穿域名分流), 但每跳仍先过校验。
    pinned: list[str] = []

    def pin(url: str) -> tuple[str, str]:
        pinned.append(url)
        return "93.184.216.34", "localhost"

    monkeypatch.setattr("ab_monitor.outbound_proxy.proxy_for", lambda *args, **kwargs: "http://127.0.0.1:9")
    opener = PurposeOpener(object(), "mikan")
    request = urllib.request.Request("http://localhost:1/feed")
    with pytest.raises(urllib.error.URLError):
        opener.open_public(request, timeout=2, pin_target=pin)
    assert pinned == ["http://localhost:1/feed"]


# ---- RssClient 接线: 公开抓取必须使用 pinned_feed_target ----


def test_rss_client_fetch_uses_pinned_public_target() -> None:
    from rss_parity_scenarios import FEED, URL, Cache, Transport
    from test_rss_provider import provider

    seen: dict[str, object] = {}

    class RecordingTransport(Transport):
        def open_public(self, request, *, timeout, pin_target=None):
            seen["pin_target"] = pin_target
            return super().open_public(request, timeout=timeout, pin_target=pin_target)

    cache = Cache()
    client = provider(cache, RecordingTransport([FEED]))
    items = client.feed_items(URL)
    assert items and items[0]["episode"] == 21
    from ab_monitor.agents.network import pinned_public_target as expected
    assert seen["pin_target"] is expected
