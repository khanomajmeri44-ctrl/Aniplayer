"""安全扫描 2026-10-26 修复批回归测试。

覆盖: NAT64 内嵌 IPv4 三门禁 / RSS 出网前公网门 / DNS 暂时失败不误杀 /
SMB root 值校验 / SMB root 助手参数白名单 / chunked 请求体 413 /
邮件发件地址头注入 / WebDAV 落盘文件名上跳 / legacy 孤儿已删 / XML DTD 拒绝。
"""

from __future__ import annotations

import ipaddress
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.agents import network as agent_network
from ab_monitor.outbound_proxy import _is_public_host
from ab_monitor.proxy_guard import (
    _public_address,
    confirmed_non_public_target,
    is_private_target,
)

ROOT = Path(__file__).resolve().parents[1]


# ---- SEC-02: NAT64 内嵌 IPv4 不再被 is_global 放行 ---------------------------


def test_nat64_embedded_private_rejected_by_all_three_gates() -> None:
    for addr in ("64:ff9b::127.0.0.1", "64:ff9b::169.254.169.254", "64:ff9b::10.220.1.1"):
        assert ipaddress.ip_address(addr).is_global, "前提: 外层 is_global 确实为 True(绕过面真实存在)"
        with pytest.raises(ValueError):
            agent_network._reject_non_global([addr])
        assert not _public_address(addr)
        assert not _is_public_host(addr)


def test_nat64_public_embedded_and_tunnel_semantics_preserved() -> None:
    # 内嵌公网地址放行; Teredo 豁免与 6to4 拒绝的既有语义不回退。
    agent_network._reject_non_global(["64:ff9b::8.8.8.8"])
    assert _public_address("64:ff9b::8.8.8.8")
    assert _is_public_host("64:ff9b::8.8.8.8")
    assert agent_network._is_tunnel_noise(ipaddress.ip_address("2001:0:1234::1"))
    with pytest.raises(ValueError):
        agent_network._reject_non_global(["2002:0adc:101::"])  # 6to4 内嵌 10.220.1.1


# ---- SEC-01: RSS 出网前公网门(feed 与种子 URL) -------------------------------


class _RejectTransport:
    """open_public 语义桩: 先过公网校验(与生产 open_public 相同顺序),
    校验通过才记录/拒绝——锁定「非公网目标不到传输层」。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def open_public(self, request: Any, *, timeout: float = 0, pin_target: Any = None) -> Any:
        url = str(getattr(request, "full_url", request))
        pin_target(url)  # 真实门禁(经 monkeypatch 的 DNS)
        self.calls.append(url)
        raise AssertionError("非公网目标不应到达传输层")


def _fake_getaddrinfo(host: str, port: Any = None, **_kw: Any) -> list[tuple[Any, ...]]:
    resolved = "127.0.0.1" if str(host).strip("[]").lower() in {"localhost", "host.docker.internal"} else "93.184.216.34"
    return [(0, 0, 0, "", (resolved, port or 0))]


def _rss_client(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _RejectTransport]:
    from ab_monitor.capabilities.cache import MetadataCacheView
    from ab_monitor.integrations.rss import RssClient

    class Settings:
        bgm_retries = 1
        bgm_timeout_seconds = 1
        bgm_retry_delay_seconds = 0
        cache_ttl_seconds = 60

    transport = _RejectTransport()
    cache = MetadataCacheView(lambda *_: None, lambda *_: None, lambda *_: None)
    monkeypatch.setattr("ab_monitor.agents.network.socket.getaddrinfo", _fake_getaddrinfo)
    client = RssClient(configuration=Settings(), cache=cache, transport=transport,
                       purpose_transport=lambda _: transport)
    return client, transport


def test_rss_fetch_bytes_rejects_private_torrent_host(monkeypatch: pytest.MonkeyPatch) -> None:
    client, transport = _rss_client(monkeypatch)
    for url in ("http://10.220.1.1/x.torrent", "http://169.254.169.254/latest/meta-data",
                "http://[64:ff9b::10.220.1.1]/x.torrent", "http://localhost:8080/x.torrent"):
        # 字面量类目标由 pinned_public_target 的字面量短路拒绝(内网文案);
        # 域名类目标经解析判定(公网文案)。
        with pytest.raises(ValueError, match=r"内网|公网"):
            client.fetch_bytes(url)
    assert transport.calls == []


def test_rss_feed_items_revalidates_feed_host_each_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    client, transport = _rss_client(monkeypatch)
    with pytest.raises(ValueError, match=r"内网|公网"):
        client.feed_items("http://10.0.0.5/feed.xml", force_refresh=True)
    assert transport.calls == []


def test_confirmed_non_public_target_distinguishes_dns_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: Any, **_kw: Any) -> Any:
        raise OSError("temporary DNS failure")

    monkeypatch.setattr("ab_monitor.proxy_guard.socket.getaddrinfo", boom)
    assert confirmed_non_public_target("feeds.example.test") is False
    monkeypatch.setattr("ab_monitor.proxy_guard.socket.getaddrinfo", _fake_getaddrinfo)
    # 字面量私网/回环: 立即判 True, 不需要 DNS。
    assert confirmed_non_public_target("10.220.1.1") is True
    assert confirmed_non_public_target("127.0.0.1") is True
    assert confirmed_non_public_target("::1") is True
    assert confirmed_non_public_target("localhost") is True
    # 形态非法主机名同样拒绝; 公网域名放行。
    assert confirmed_non_public_target("bad host name") is True
    assert confirmed_non_public_target("mikanani.me") is False
    # 既有 is_private_target 语义保持不变(兼容分类器)。
    assert is_private_target("10.220.1.1") == (True, "private-or-unresolvable")


def test_rss_fetch_bytes_allows_public_torrent_host(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _transport = _rss_client(monkeypatch)

    class OkTransport:
        def open(self, request: Any, *, timeout: float = 0) -> Any:
            class Resp:
                def read(self, n: int = -1) -> bytes:
                    return b"d4:info6:abcdefe"

                def __enter__(self) -> Resp:
                    return self

                def __exit__(self, *_a: Any) -> None:
                    return None

            return Resp()

        def open_public(self, request: Any, *, timeout: float = 0, pin_target: Any = None) -> Any:
            pin_target(str(getattr(request, "full_url", request)))
            return self.open(request, timeout=timeout)

    client.opener = OkTransport()
    client.purpose_transport = lambda _: OkTransport()
    assert client.fetch_bytes("https://mikanani.me/download/x.torrent") == b"d4:info6:abcdefe"


# ---- SEC-06: SMB root 值校验 -------------------------------------------------


def _media_library_validator() -> Any:
    from ab_monitor.services.media_library import MediaLibraryService

    service = MediaLibraryService.__new__(MediaLibraryService)
    service.repository = type("Repo", (), {"list_roots": staticmethod(lambda: [])})()
    return service


def test_smb_vers_whitelist_rejects_option_injection() -> None:
    service = _media_library_validator()
    base = {"mount_type": "smb", "smb_server": "nas.local", "smb_share": "media",
            "downloader_path": "/downloads", "is_primary": False}
    for vers in ("3,x-systemd.run=/bin/sh", "3.11", "2;id", "9", "vers=3.0"):
        with pytest.raises(ValueError, match="SMB"):
            service.validate_root_values({**base, "smb_vers": vers})
    # 合法 vers 通过(白名单: auto / 1 / 2 / 3 / 3.0 / 3.1 / 2.1)。
    for vers in ("auto", "", "1", "2", "2.1", "3", "3.0", "3.1"):
        checked = service.validate_root_values({**base, "smb_vers": vers})
        assert checked["smb_vers"] == vers


def test_smb_server_share_reject_control_chars() -> None:
    service = _media_library_validator()
    base = {"mount_type": "smb", "downloader_path": "/downloads", "is_primary": False, "smb_vers": "auto"}
    with pytest.raises(ValueError, match="SMB"):
        service.validate_root_values({**base, "smb_server": "nas\nAfter=shutdown.target", "smb_share": "media"})
    with pytest.raises(ValueError, match="SMB"):
        service.validate_root_values({**base, "smb_server": "nas.local", "smb_share": "med\bia"})


# ---- SEC-07: SMB root 助手参数白名单 -----------------------------------------

_HELPER_CASES = [
    ["write-cred", "/tmp/evil-cred"],
    ["write-cred", "/etc/aniplayer/aniplayer-smb-../../etc/shadow"],
    ["rm-cred", "/etc/passwd"],
    ["umount", "/etc"],
    ["mount", "/mnt/aniplayer-smb/1", "//srv/share", "/etc/aniplayer/aniplayer-smb-1.cred", "3,x-systemd.run=/bin/sh"],
    ["disable-unit", "etc-passwd"],
]


def _write_helper() -> str:
    from ab_monitor.services.smb_mounts import HELPER_SCRIPT

    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as handle:
        handle.write(HELPER_SCRIPT)
        return handle.name


def test_smb_helper_script_rejects_out_of_scope_arguments() -> None:
    script = _write_helper()
    try:
        assert subprocess.run(["bash", "-n", script], check=True).returncode == 0
        for case in _HELPER_CASES:
            completed = subprocess.run(["bash", script, *case], capture_output=True, text=True,
                                       stdin=subprocess.DEVNULL)
            assert completed.returncode == 2, case
            assert "refusing" in completed.stderr, case
    finally:
        Path(script).unlink(missing_ok=True)


def test_smb_helper_unit_guard_accepts_current_and_legacy_names() -> None:
    from ab_monitor.services.smb_mounts import systemd_path_unit

    script = _write_helper()
    try:
        current = systemd_path_unit("/mnt/aniplayer-smb/7")
        assert current == "mnt-aniplayer\\x2dsmb-7"
        # disable-unit 对合法名会继续执行 systemctl(本机不可用, 只需证明
        # 守卫放行: stderr 不含 refusing)。
        for unit in (current, "mnt-aniplayer-smb-7"):
            completed = subprocess.run(["bash", script, "disable-unit", unit], capture_output=True, text=True)
            assert "refusing unit name" not in completed.stderr, unit
        bad = subprocess.run(["bash", script, "disable-unit", "etc-passwd"], capture_output=True, text=True)
        assert "refusing unit name" in bad.stderr
    finally:
        Path(script).unlink(missing_ok=True)


# ---- SEC-09: chunked 请求体不再绕过 413 ---------------------------------------


def test_chunked_transfer_encoding_rejected_for_writes(tmp_path: Path) -> None:
    from ab_monitor.config import AppConfig
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    config = AppConfig(
        root_dir=tmp_path,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        app_releases_dir=tmp_path / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
        max_body_bytes=1024,
    )
    with TestClient(create_app(config), base_url="http://testserver") as client:
        client.post("/api/auth/setup", headers={"Origin": "http://testserver"},
                    json={"username": "owner", "password": "correct-password-1"})
        token = client.cookies.get("ab_monitor_session")
        client.cookies.clear()
        headers = {"Cookie": f"ab_monitor_session={token}", "Origin": "http://testserver"}

        def body() -> Any:
            yield b'{"preferences":{"note":"' + b"x" * 8192 + b'"}}'

        # 修复前: 无 Content-Length 时体积检查被整段跳过, 请求体直通解析。
        response = client.patch("/api/v1/preferences", headers={**headers, "Transfer-Encoding": "chunked"}, content=body())
        assert response.status_code == 413, response.text


# ---- SEC-10: 邮件发件地址头注入 ----------------------------------------------


def test_email_from_address_rejects_control_chars(tmp_path: Path) -> None:
    from ab_monitor.configuration.service import AppSettingsStore

    store = AppSettingsStore(tmp_path / "settings.json")
    with pytest.raises(ValueError, match="发件地址"):
        store.update_from_payload({"services": {"email_from_address": "a@b.test\r\nBcc: victim@x.test"}})
    store.update_from_payload({"services": {"email_from_address": " AniPlayer@aniplayer.example "}})
    services = store.data.get("services")
    assert isinstance(services, dict)
    assert services.get("email_from_address") == "aniplayer@aniplayer.example"


# ---- SEC-11: WebDAV 落盘文件名 -----------------------------------------------


def test_webdav_download_rejects_traversal_names() -> None:
    from ab_monitor.services import quark as quark_module
    from ab_monitor.services.quark import QuarkCliError

    service = object.__new__(quark_module.QuarkCliService)
    with tempfile.TemporaryDirectory() as tmp:
        for remote in ("a/..", "..", ".", "/"):
            with pytest.raises(QuarkCliError, match="文件名无效"):
                service._webdav_download(remote, tmp)


# ---- SEC-08: legacy 孤儿已删 --------------------------------------------------


def test_legacy_orphan_unique_subtitle_target_removed() -> None:
    from legacy_test_support import load_legacy_module

    legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")
    assert not hasattr(legacy, "unique_subtitle_target"), "弱化孤儿(无 files= 符号链接防护)必须保持删除态"
    # 真实 owner 仍在且带 files= 防护参数。
    import inspect

    from ab_monitor.uploads import rules as upload_rules

    assert "files" in inspect.signature(upload_rules.ensure_under_download_root).parameters


# ---- SEC-03: XML 加固解析器拒绝 DTD ------------------------------------------

def test_parse_untrusted_xml_rejects_dtd_entities() -> None:
    from ab_monitor.rules.xml import parse_untrusted_xml

    bomb = "<?xml version='1.0'?><!DOCTYPE r [<!ENTITY a 'aaaaaaaaaaaaaaaaaaaaaaaaaa'>]><r>&a;</r>"
    with pytest.raises(ValueError, match="DTD"):
        parse_untrusted_xml(bomb)
    root = parse_untrusted_xml("<rss><channel><item><title>t</title></item></channel></rss>")
    assert root.tag == "rss"
