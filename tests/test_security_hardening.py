"""Regression tests for the VULN-001..021 security hardening batch."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from ab_monitor.services.rate_limit import SlidingWindowLimiter  # isort: skip

ROOT = Path(__file__).resolve().parents[1]


def _legacy():
    from legacy_test_support import load_legacy_module

    return load_legacy_module(ROOT / "ab_bangumi_monitor.py")


# ---- VULN-002: RSS/torrent fetch scheme whitelist ---------------------------

def test_fetch_bytes_rejects_non_http_schemes(tmp_path: Path) -> None:
    from ab_monitor.capabilities.cache import MetadataCacheView
    from ab_monitor.integrations.rss import RssClient

    class Settings:
        bgm_retries = 1
        bgm_timeout_seconds = 1
        bgm_retry_delay_seconds = 0

    calls = []

    class RejectTransport:
        def open(self, request, *, timeout):
            calls.append(request)
            raise AssertionError("non-HTTP URL reached transport")

    transport = RejectTransport()
    cache = MetadataCacheView(lambda *_: None, lambda *_: None, lambda *_: None)
    rss = RssClient(configuration=Settings(), cache=cache, transport=transport,
                    purpose_transport=lambda _: transport)
    for url in ("file:///etc/passwd", "ftp://example.test/x.torrent", "data:text/plain,x"):
        with pytest.raises(ValueError, match="scheme"):
            rss.fetch_bytes(url)
    assert calls == []


# ---- VULN-003: per-(IP, username) login failure lockout ---------------------

def test_rate_limiter_count_and_hit_support_failure_lockout() -> None:
    limiter = SlidingWindowLimiter()
    assert limiter.count("login-fail:1.2.3.4:alice", 300) == 0
    for _ in range(8):
        limiter.hit("login-fail:1.2.3.4:alice")
    assert limiter.count("login-fail:1.2.3.4:alice", 300) == 8
    # Other accounts and IPs keep their own buckets.
    assert limiter.count("login-fail:1.2.3.4:bob", 300) == 0
    assert limiter.count("login-fail:5.6.7.8:alice", 300) == 0


# ---- VULN-004: session epoch revokes outstanding tokens ---------------------

def test_session_epoch_revokes_tokens(tmp_path: Path) -> None:
    legacy = _legacy()

    class Auth(legacy.AuthStore):
        def __init__(self, users: list[dict]) -> None:
            super().__init__(tmp_path / "auth.json")
            self.data = {"version": 1, "session_secret": "unit-secret", "users": users}

    user = {"id": "u1", "username": "alice", "role": "user", "enabled": True,
            "permissions": ["monitor.view"], "password_hash": "x", "session_epoch": 0}
    auth = Auth([user])
    token = auth.make_session(user)
    assert auth.verify_session(token) is not None

    auth.bump_session_epoch("u1")
    assert auth.verify_session(token) is None

    refreshed = auth.user_by_id("u1")
    new_token = auth.make_session(refreshed)
    assert auth.verify_session(new_token) is not None


# ---- VULN-013: XML parser rejects DTD-bearing documents ---------------------

def test_parse_untrusted_xml_rejects_dtd() -> None:
    legacy = _legacy()
    assert legacy.parse_untrusted_xml(b"<rss><channel/></rss>") is not None
    with pytest.raises(ValueError, match="DTD"):
        legacy.parse_untrusted_xml(
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "xxxx">]><r>&x;</r>'
        )


# ---- VULN-014: internal paths scrubbed from error payloads ------------------

def test_scrub_internal_payload_masks_registered_paths() -> None:
    legacy = _legacy()
    legacy._INTERNAL_PATH_PREFIXES.clear()
    legacy.register_internal_path("/mnt/nas-download")
    payload = {"error": "failed at /mnt/nas-download/Anime/x.mkv", "nested": ["/mnt/nas-download/y"]}
    scrubbed = legacy.scrub_internal_payload(payload)
    assert "/mnt/nas-download" not in str(scrubbed)
    assert scrubbed["error"] == "failed at [server]/Anime/x.mkv"
    legacy._INTERNAL_PATH_PREFIXES.clear()


# ---- VULN-001: pinned fetch connects to the validated IP only ---------------

def test_pinned_target_accepts_global_numeric_ips() -> None:
    from ab_monitor.agents.network import _pinned_target

    # Numeric hosts skip DNS entirely (no network in unit tests).
    ip, host, port, path, addresses = _pinned_target("https://8.8.8.8/a?b=c")
    assert (host, port, path) == ("8.8.8.8", 443, "/a?b=c")
    assert addresses == ["8.8.8.8"] and ip == "8.8.8.8"


def test_pinned_target_rejects_non_global_targets() -> None:
    from ab_monitor.agents.network import _pinned_target

    for url in (
        "http://127.0.0.1:80/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://10.220.110.30/",
    ):
        with pytest.raises(ValueError, match="内网"):
            _pinned_target(url)


def test_pinned_target_rejects_rebinding_resolution(monkeypatch) -> None:
    """One non-global address in the resolution result must fail the request
    even when a global address is also present - that is the rebinding case."""
    from ab_monitor.agents import network

    def fake_getaddrinfo(host, port):
        assert host == "rebind.example.com"
        return [(socket.AF_INET, 1, 6, "", ("192.0.2.9", port)),
                (socket.AF_INET, 1, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(network.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="内网"):
        network._pinned_target("https://rebind.example.com/x")

    monkeypatch.setattr(
        network.socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, 1, 6, "", ("93.184.216.34", port))],
    )
    ip, _host, _port, path, _addresses = network._pinned_target("https://rebind.example.com/x")
    assert (ip, path) == ("93.184.216.34", "/x")


# ---- proxied fetch keeps hostname CONNECT (per-hop validation retained) ------

class _FakeProxiedResponse:
    def __init__(self, url: str) -> None:
        import email.message

        self.headers = email.message.Message()
        self.headers["Content-Type"] = "image/jpeg"
        self._url = url
        self._read = False

    def get_content_type(self) -> str:
        return self.headers.get_content_type()

    def geturl(self) -> str:
        return self._url

    def read(self, amount: int | None = None) -> bytes:
        if self._read:
            return b""
        self._read = True
        return b"jpeg-bytes"

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def test_proxied_fetch_connects_by_hostname_not_pinned_ip(monkeypatch) -> None:
    """经代理取图必须保持域名 CONNECT: 钉扎 IP 的 CONNECT 会击穿代理域名分流
    (数字 IP 被代理按 IP 规则直连出网, 全部图片 TLS 失败 502, 2026-09-28)。
    逐跳 _pinned_target 公网校验仍然执行(SSRF 门禁保留)。"""
    from ab_monitor.agents import network

    created: list[dict] = []

    class FakeOpener:
        def __init__(self, proxy, *, follow_redirects=True, pinned_ip=None, real_host=None):
            created.append({"proxy": proxy, "pinned_ip": pinned_ip, "real_host": real_host})

        def open(self, request, data=None, timeout=20):
            assert request.full_url.startswith("https://covers.example.com/"), request.full_url
            return _FakeProxiedResponse(request.full_url)

    monkeypatch.setattr(network, "TransportOpener", FakeOpener)
    monkeypatch.setattr(
        network.socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, 1, 6, "", ("93.184.216.34", port))],
    )
    final_url, content_type, content = network.fetch_public_bytes(
        "https://covers.example.com/a.jpg",
        max_bytes=1024,
        accepted_types=("image/jpeg",),
        max_redirects=3,
        proxy="http://127.0.0.1:7897",
    )
    assert content == b"jpeg-bytes" and content_type == "image/jpeg"
    assert final_url == "https://covers.example.com/a.jpg"
    assert created == [{"proxy": "http://127.0.0.1:7897", "pinned_ip": None, "real_host": None}]


def test_proxied_fetch_still_rejects_private_resolution(monkeypatch) -> None:
    """代理路径的逐跳公网校验必须保留: 解析出内网地址仍直接拒绝。"""
    from ab_monitor.agents import network

    def unexpected_opener(*_args, **_kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("opener must not be constructed for private targets")

    monkeypatch.setattr(network, "TransportOpener", unexpected_opener)
    monkeypatch.setattr(
        network.socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, 1, 6, "", ("10.0.0.5", port))],
    )
    with pytest.raises(ValueError, match="内网"):
        network.fetch_public_bytes(
            "https://covers.example.com/a.jpg",
            max_bytes=1024,
            accepted_types=("image/jpeg",),
            max_redirects=3,
            proxy="http://127.0.0.1:7897",
        )
