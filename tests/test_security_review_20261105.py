"""安全审查 2026-11-05 修复批的焦点回归(全部离线, 纯函数/临时目录级)。

覆盖: 6to4 内嵌判定+门禁判定面对齐 / redact 补 content_path / push 段脱敏 /
sidecar 目录约束 / 字幕归档解压上限 / OpenSubtitles 下载公网门禁与限幅。
钉扎传输与 open_public 分支路由由 test_rss_pinned_transport.py 覆盖。
"""
from __future__ import annotations

import gzip
import io
import socket
import urllib.request
import zipfile
from pathlib import Path

import pytest
from ab_monitor.agents.network import _reject_non_global
from ab_monitor.api.http_rules import redact_server_details
from ab_monitor.rules.netaddr import nat64_embedded_ipv4, sixtofour_embedded_ipv4
from ab_monitor.services.scrape_sidecar import _constrain_sidecar_dir
from ab_monitor.services.vendor_push import redacted_push_config

# ---- 6to4 + 判定面对齐 ----


def test_sixtofour_embedded_ipv4_extracts_embedded_target() -> None:
    import ipaddress

    v4 = sixtofour_embedded_ipv4(ipaddress.ip_address("2002:7f00:1::"))
    assert v4 == ipaddress.ip_address("127.0.0.1")
    assert sixtofour_embedded_ipv4(ipaddress.ip_address("2002:0adc:0101::")) == ipaddress.ip_address("10.220.1.1")
    assert sixtofour_embedded_ipv4(ipaddress.ip_address("64:ff9b::7f00:1")) is None
    assert sixtofour_embedded_ipv4(ipaddress.ip_address("2606:4700::1111")) is None
    assert sixtofour_embedded_ipv4(ipaddress.ip_address("93.184.216.34")) is None


def test_nat64_helper_still_works() -> None:
    import ipaddress

    assert nat64_embedded_ipv4(ipaddress.ip_address("64:ff9b::7f00:1")) == ipaddress.ip_address("127.0.0.1")


def test_reject_non_global_blocks_sixtofour_loopback() -> None:
    with pytest.raises(ValueError):
        _reject_non_global(["2002:7f00:1::"])


def test_reject_non_global_blocks_multicast_and_reserved() -> None:
    # agents/network 门禁与另两门禁对齐: 组播/保留/未指定段显式排除,
    # 不再单靠 is_global。
    with pytest.raises(ValueError):
        _reject_non_global(["224.0.0.1"])
    with pytest.raises(ValueError):
        _reject_non_global(["ff02::1"])
    with pytest.raises(ValueError):
        _reject_non_global(["0.0.0.0"])


def test_reject_non_global_allows_public_and_teredo_noise() -> None:
    # 公网直通; Teredo(2001::/32)是既有隧道噪声豁免, 不得误杀。
    _reject_non_global(["93.184.216.34", "2606:4700:4700::1111"])
    _reject_non_global(["2001:0:3238:dfe5:1fcd:4a3f:8a2d:9c41"])


# ---- redact 清单补 content_path ----


def test_redact_server_details_strips_content_path_and_trace() -> None:
    payload = {
        "qb_tasks": [{"hash": "a" * 40, "save_path": "/vol1/x", "content_path": "/vol1/x/file.mkv"}],
        "debug": {"trace": "internal"},
        "trace": "top-level",
        "name": "keepme",
    }
    cleaned = redact_server_details(payload)
    assert "content_path" not in cleaned["qb_tasks"][0]
    assert "save_path" not in cleaned["qb_tasks"][0]
    assert "trace" not in cleaned
    assert "debug" not in cleaned
    assert cleaned["name"] == "keepme"


def test_redact_preserves_original_payload() -> None:
    payload = {"qb_tasks": [{"content_path": "/vol1/x"}]}
    redact_server_details(payload)
    assert payload["qb_tasks"][0]["content_path"] == "/vol1/x"


# ---- push 段脱敏 ----


def test_redacted_push_config_masks_all_secret_fields() -> None:
    masked = redacted_push_config({
        "xiaomi": {"app_secret": "supersecretvalue", "app_id": "keep"},
        "oppo": {"app_key": "k", "app_master_secret": "s"},
        "vivo": {"app_id": "i", "app_key": "k", "app_secret": "s"},
        "unknown_provider": {"app_secret": "x"},
    })
    assert masked["xiaomi"] == {"app_secret": True}
    assert masked["oppo"] == {"app_key": True, "app_master_secret": True}
    assert masked["vivo"] == {"app_id": True, "app_key": True, "app_secret": True}
    assert "unknown_provider" not in masked


def test_redacted_push_config_empty_sections_show_false() -> None:
    masked = redacted_push_config({"xiaomi": {"app_id": "configured-but-no-secret"}})
    assert masked["xiaomi"] == {"app_secret": False}


# ---- sidecar 目录约束 ----


def test_constrain_sidecar_dir_rejects_escape(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media")}
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    with pytest.raises(ValueError):
        _constrain_sidecar_dir(root, outside)


def test_constrain_sidecar_dir_rejects_traversal_relative_path(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media")}
    escape = tmp_path / "media" / ".." / "escape"
    with pytest.raises(ValueError):
        _constrain_sidecar_dir(root, escape)


def test_constrain_sidecar_dir_rejects_symlink_target(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media")}
    (tmp_path / "media").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "media" / "linked"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        _constrain_sidecar_dir(root, link)


def test_constrain_sidecar_dir_allows_inside_dir(tmp_path: Path) -> None:
    root = {"host_path": str(tmp_path / "media")}
    inside = tmp_path / "media" / "作品 S1"
    result = _constrain_sidecar_dir(root, inside)
    assert result == inside


def test_constrain_sidecar_dir_requires_host_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _constrain_sidecar_dir({"host_path": ""}, tmp_path / "any")


# ---- 字幕归档解压上限 ----


def _gzip_of(payload: bytes) -> bytes:
    return gzip.compress(payload)


def test_extract_subtitle_archive_gzip_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.playback.subtitle_rules import extract_subtitle_archive

    monkeypatch.setattr("ab_monitor.playback.subtitle_rules.MAX_ARCHIVE_BYTES", 64)
    bomb = _gzip_of(b"0" * 4096)
    with pytest.raises(ValueError):
        extract_subtitle_archive(bomb, "download.srt")


def test_extract_subtitle_archive_zip_member_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.playback.subtitle_rules import extract_subtitle_archive

    monkeypatch.setattr("ab_monitor.playback.subtitle_rules.MAX_ARCHIVE_BYTES", 64)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("episode.srt", b"1\n00:00:01,000 --> 00:00:02,000\n" + b"x" * 4096)
    with pytest.raises(ValueError):
        extract_subtitle_archive(buffer.getvalue(), "download.bin")


def test_extract_subtitle_archive_normal_small_zip_still_works() -> None:
    from ab_monitor.playback.subtitle_rules import extract_subtitle_archive

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("bogus.txt", "ignored")
        archive.writestr("episode.zh.srt", "1\n00:00:01,000 --> 00:00:02,000\nhi")
    name, content = extract_subtitle_archive(buffer.getvalue(), "download.bin")
    assert name == "episode.zh.srt"
    assert content.startswith(b"1\n")


# ---- OpenSubtitles: 下载公网门禁 + 响应限幅 ----


class _FakeResponse:
    def __init__(self, payload: bytes, chunk: int = 256 * 1024) -> None:
        self._stream = io.BytesIO(payload)
        self._chunk = chunk
        self.closed = False

    def read(self, amount: int | None = None) -> bytes:
        return self._stream.read(amount if amount is not None else self._chunk)

    def close(self) -> None:
        self.closed = True


class _StubTransport:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.requested: urllib.request.Request | None = None

    def open(self, request: urllib.request.Request, *, timeout: int) -> _FakeResponse:
        self.requested = request
        return _FakeResponse(self.payload)


def _provider(payload: bytes):
    from ab_monitor.playback.subtitle_providers import OpenSubtitlesConfiguration, OpenSubtitlesProvider

    transport = _StubTransport(payload)
    provider = OpenSubtitlesProvider(transport=lambda: transport)
    config = OpenSubtitlesConfiguration(api_key="k", base_url="https://api.test", timeout_seconds=10)
    return provider, config, transport


def test_download_bytes_rejects_private_download_host(monkeypatch: pytest.MonkeyPatch) -> None:
    # confirmed_non_public_target 对字面量私网不经 DNS 即判 True。
    provider, config, transport = _provider(b"data")
    with pytest.raises(ValueError, match="公网"):
        provider.download_bytes(config, "https://169.254.169.254/latest/meta-data")
    assert transport.requested is None  # 出网前已被门禁拦截


def test_download_bytes_allows_public_download_host(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, config, _ = _provider(b"WEBVTT\n\nhi")
    # 门禁在 proxy_guard 命名空间解析; 假 DNS 返回公网地址即放行。
    monkeypatch.setattr("ab_monitor.proxy_guard.socket.getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    data = provider.download_bytes(config, "https://dl.example.test/sub.srt")
    assert data == b"WEBVTT\n\nhi"


def test_raw_request_bounded_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.playback.subtitle_providers import MAX_API_RESPONSE_BYTES

    provider, _config, _ = _provider(b"z" * (MAX_API_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError):
        provider.raw_request("https://api.test/x", {"User-Agent": "t"})


def test_download_bytes_bounded_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.playback.subtitle_providers import MAX_DOWNLOAD_BYTES

    provider, config, _ = _provider(b"z" * (MAX_DOWNLOAD_BYTES + 1))
    monkeypatch.setattr("ab_monitor.proxy_guard.socket.getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    with pytest.raises(ValueError):
        provider.download_bytes(config, "https://dl.example.test/sub.srt")


# ---- 传输层钉扎分支(直连真连本地回环, IP 与 Host 分离) ----


def test_transport_opener_pinned_direct_reaches_local_server() -> None:
    """pinned_ip 连 IP、Host 头保持真名: 直连分支行为冒烟。"""
    import http.server
    import threading

    from ab_monitor.outbound_proxy import TransportOpener

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b"pinned-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        request = urllib.request.Request(f"http://localhost:{port}/x")
        with TransportOpener(None, follow_redirects=False, pinned_ip="127.0.0.1", real_host="localhost").open(request, timeout=5) as response:
            assert response.read() == b"pinned-ok"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_transport_opener_pinned_rejects_redirect_follow() -> None:
    from ab_monitor.outbound_proxy import TransportOpener

    opener = TransportOpener(None, follow_redirects=True, pinned_ip="93.184.216.34", real_host="example.test")
    request = urllib.request.Request("https://example.test/x")
    with pytest.raises(ValueError):
        opener.open(request, timeout=5)


# ---- public_payload push 接线(全量 GET 回读必须脱敏) ----


def test_app_settings_store_public_payload_masks_push(tmp_path) -> None:
    import json

    from ab_monitor.configuration.service import AppSettingsStore

    store = AppSettingsStore(tmp_path / "settings.json")
    store.data["push"] = {"xiaomi": {"app_secret": "raw-secret-value"}}
    payload = store.public_payload()
    assert payload["push"]["xiaomi"] == {"app_secret": True}
    assert "raw-secret-value" not in json.dumps(payload, ensure_ascii=False)
    # worker 发送推送仍读私有视图, 不受脱敏影响。
    assert store.private_payload()["push"]["xiaomi"]["app_secret"] == "raw-secret-value"
