"""Proxy-core settings validation, config generation and masked views."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.proxy_core.config_builder import GROUP_NAME, build_config
from ab_monitor.proxy_core.settings import (
    default_settings,
    public_view,
    read_settings,
    validate_patch,
)


def _store(services: dict | None = None) -> SimpleNamespace:
    holder = SimpleNamespace(services=dict(services or {}))
    holder.private_payload = lambda: {"services": dict(holder.services)}
    holder.patch_services = lambda values: setattr(holder, "services", {**holder.services, **values})
    return holder


def test_validate_patch_rejects_unknown_and_bad_types() -> None:
    with pytest.raises(ValueError, match="未知字段"):
        validate_patch({"nope": 1}, None)
    with pytest.raises(ValueError, match="布尔值"):
        validate_patch({"enabled": "yes"}, None)
    with pytest.raises(ValueError, match="整数"):
        validate_patch({"port": "7896"}, None)
    with pytest.raises(ValueError, match="1024"):
        validate_patch({"port": 80}, None)
    with pytest.raises(ValueError, match="不同"):
        cfg = validate_patch({"port": 7896}, None)
        validate_patch({"controller_port": 7896}, cfg)
    with pytest.raises(ValueError, match="rule/global/direct"):
        validate_patch({"mode": "wildcard"}, None)


def test_subscription_url_validation() -> None:
    cfg = validate_patch({"subscription_url": " https://panel.example/sub?token=a "}, None)
    assert cfg["subscription_url"] == "https://panel.example/sub?token=a"
    with pytest.raises(ValueError, match="http"):
        validate_patch({"subscription_url": "ftp://panel.example/sub"}, None)
    with pytest.raises(ValueError, match="用户名密码"):
        validate_patch({"subscription_url": "https://user:pass@panel.example/sub"}, None)
    with pytest.raises(ValueError, match="过长"):
        validate_patch({"subscription_url": "https://panel.example/" + "a" * 2100}, None)
    cleared = validate_patch({"clear_subscription_url": True}, cfg)
    assert cleared["subscription_url"] == ""


def test_direct_domains_normalize_and_reject_urls() -> None:
    cfg = validate_patch({"direct_domains": ["BGM.tv.", "bgm.tv", "a-b.example"]}, None)
    assert cfg["direct_domains"] == ["bgm.tv", "a-b.example"]
    with pytest.raises(ValueError, match="完整域名"):
        validate_patch({"direct_domains": ["https://bgm.tv"]}, None)
    with pytest.raises(ValueError, match="通配符"):
        validate_patch({"direct_domains": ["*.example"]}, None)


def test_read_settings_tolerates_corrupted_values() -> None:
    store = _store({
        "proxy_core_enabled": True, "proxy_core_port": "broken", "proxy_core_mode": "weird",
        "proxy_core_use_for_app": "false",
        "proxy_core_direct_domains": ["bgm.tv", "bad\nMATCH,REJECT"],
    })
    cfg = read_settings(store)
    assert cfg["enabled"] is True
    assert cfg["use_for_app"] is False
    assert cfg["port"] == 7896
    assert cfg["mode"] == "rule"
    assert cfg["direct_domains"] == []


def test_public_view_masks_secrets() -> None:
    cfg = {**default_settings(),
           "subscription_url": "https://panel.example/sub?token=sekret",
           "controller_secret": "s3cret-token"}
    view = public_view(cfg)
    assert view["subscription_url"] == ""
    assert view["subscription_url_set"] is True
    assert view["subscription_host"] == "panel.example"
    assert view["controller_secret_set"] is True
    assert "s3cret" not in repr(view)


def test_build_config_with_subscription() -> None:
    cfg = {**default_settings(), "subscription_url": 'https://panel.example/s?x="q"',
           "controller_secret": 'ab"cd', "direct_domains": ["bgm.tv"], "mode": "rule"}
    text = build_config(cfg)
    assert "mixed-port: 7896" in text
    assert "allow-lan: false" in text
    assert "bind-address: 127.0.0.1" in text
    assert 'url: "https://panel.example/s?x=\\"q\\""' in text
    assert 'secret: "ab\\"cd"' in text
    assert f"  - name: {GROUP_NAME}" in text
    assert "DOMAIN-SUFFIX,bgm.tv,DIRECT" in text
    assert "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve" in text
    assert "IP-CIDR,100.64.0.0/10,DIRECT,no-resolve" in text
    assert "IP-CIDR,198.18.0.0/15,DIRECT,no-resolve" in text
    assert f"MATCH,{GROUP_NAME}" in text
    assert "interval: 86400" in text


def test_build_config_rejects_invalid_direct_domains() -> None:
    cfg = {**default_settings(), "direct_domains": ["bgm.tv\n  - MATCH,REJECT"]}
    with pytest.raises(ValueError, match="完整域名"):
        build_config(cfg)


def test_build_config_without_subscription_forces_direct() -> None:
    text = build_config({**default_settings(), "mode": "rule"})
    assert "proxy-providers" not in text
    assert "proxy-groups" not in text
    assert "mode: direct" in text
    assert "MATCH,DIRECT" in text


def test_real_settings_store_roundtrip(tmp_path: Path) -> None:
    """merge-whitelist 回归: proxy_core_* 键必须声明在 default_data,
    否则 patch_services 落库后读取永远回默认(与 builtin_proxy 同款缺陷)。"""
    from ab_monitor.repositories.state import StateRepository
    from legacy_test_support import load_legacy_module, sqlite_settings_store

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    legacy = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    store = sqlite_settings_store(legacy, repository, tmp_path / "settings.json")
    runtime = SimpleNamespace(configuration=store, repository=None, refresh_proxy=lambda: None)
    from ab_monitor.proxy_core.manager import ProxyCoreManager

    manager = ProxyCoreManager(runtime, SimpleNamespace(root_dir=tmp_path))
    manager.save_settings({"enabled": True, "subscription_url": "https://panel.example/sub",
                           "direct_domains": ["bgm.tv"]})
    cfg = manager.settings()
    assert cfg["enabled"] is True
    assert cfg["subscription_url"] == "https://panel.example/sub"
    assert cfg["direct_domains"] == ["bgm.tv"]
    manager.save_settings({"port": 8123})
    # 第二次保存不能丢失第一次的字段。
    assert manager.settings()["subscription_url"] == "https://panel.example/sub"
    assert manager.settings()["port"] == 8123


def test_public_payload_masks_core_secrets(tmp_path: Path) -> None:
    from ab_monitor.configuration.service import AppSettingsStore

    store = AppSettingsStore(tmp_path / "settings.json")
    store.data["services"]["proxy_core_subscription_url"] = "https://panel.example/sub?token=sekret"
    store.data["services"]["proxy_core_controller_secret"] = "s3cret"
    services = store.public_payload()["services"]
    assert "proxy_core_subscription_url" not in services
    assert services["proxy_core_subscription_url_set"] is True
    assert services["proxy_core_subscription_host"] == "panel.example"
    assert "proxy_core_controller_secret" not in services
    assert services["proxy_core_controller_secret_set"] is True


MANUAL_PAYLOAD = "proxies:\n  - name: JP-1\n    type: vless\n    server: 192.0.2.10\n    port: 443\n"


def test_manual_config_validation_and_clear() -> None:
    cfg = validate_patch({"manual_config": "proxies:\r\n  - name: JP-1\r\n"})
    assert cfg["manual_config"] == "proxies:\n  - name: JP-1\n"
    cleared = validate_patch({"clear_manual_config": True}, cfg)
    assert cleared["manual_config"] == ""
    with pytest.raises(ValueError, match="proxies"):
        validate_patch({"manual_config": "没有节点列表的文本"})
    with pytest.raises(ValueError, match="未知字段"):
        validate_patch({"manual_config_object": {}})


def test_manual_config_size_and_control_caps() -> None:
    with pytest.raises(ValueError, match="过长"):
        validate_patch({"manual_config": "proxies:\n  - x" * (262_144 // 8 + 1)})
    with pytest.raises(ValueError, match="非法字符"):
        validate_patch({"manual_config": "proxies:\n\x00"})


def test_public_view_never_returns_manual_payload() -> None:
    cfg = {**default_settings(), "manual_config": MANUAL_PAYLOAD,
           "subscription_url": "https://panel.example/sub"}
    view = public_view(cfg)
    assert view["manual_config_set"] is True
    assert "manual_config" not in view
    assert "JP-1" not in repr(view)


def test_build_config_manual_overrides_subscription() -> None:
    cfg = {**default_settings(), "manual_config": MANUAL_PAYLOAD,
           "subscription_url": "https://panel.example/sub", "mode": "rule"}
    text = build_config(cfg)
    # 手动节点内联进主配置(provider 文件里的 dialer-proxy 会被 mihomo 忽略)。
    assert "proxy-providers:" not in text
    assert "type: file" not in text
    assert "proxies:" in text
    assert "- name: JP-1" in text
    assert '      - "JP-1"' in text
    assert "type: http" not in text
    assert "panel.example" not in text
    assert f"  - name: {GROUP_NAME}" in text
    assert f"MATCH,{GROUP_NAME}" in text
    assert "mode: rule" in text


def test_build_config_manual_keeps_dialer_proxy_chain() -> None:
    payload = (
        "proxies:\n"
        "  - name: Exit\n"
        "    type: vless\n"
        "    server: 127.0.0.1\n"
        "    port: 443\n"
        "    dialer-proxy: Relay\n"
        "  - name: Relay\n"
        "    type: ssh\n"
        "    server: 192.0.2.20\n"
        "    port: 22\n"
        "    dialer-proxy: JP-1\n"
        "  - name: JP-1\n"
        "    type: vless\n"
        "    server: 192.0.2.10\n"
        "    port: 443\n"
    )
    text = build_config({**default_settings(), "manual_config": payload, "mode": "rule"})
    assert "proxy-providers:" not in text
    assert "dialer-proxy: Relay" in text
    assert "dialer-proxy: JP-1" in text
    assert '      - "Exit"' in text
    assert '      - "Relay"' in text
    assert '      - "JP-1"' in text


def test_build_config_manual_falls_back_to_provider_on_unparseable() -> None:
    # validate_manual_config 只做结构校验, 无法解析的 YAML 仍可能到达 builder:
    # 此时回落旧 provider 布局, 让 mihomo 自己报错(行为与旧版一致)。
    bad = "proxies:\n  - [unclosed\n"
    assert "proxies:" in bad  # passes validate_manual_config's structural check
    text = build_config({**default_settings(), "manual_config": bad, "mode": "rule"})
    assert "type: file" in text
    assert "path: ./providers/manual.yaml" in text
    assert f"MATCH,{GROUP_NAME}" in text


def test_build_config_cleared_manual_returns_to_subscription() -> None:
    cfg = {**default_settings(), "manual_config": "",
           "subscription_url": "https://panel.example/sub"}
    text = build_config(cfg)
    assert "type: http" in text
    assert "type: file" not in text
