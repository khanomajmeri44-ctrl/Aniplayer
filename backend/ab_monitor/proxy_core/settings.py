"""Managed proxy-core settings: storage keys, validation and masked views.

Fields live in the services namespace of the configuration store. Secrets
(subscription URL, controller secret) never appear in public payloads; the
GET view exposes only *_set flags plus a display host.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any

from ..proxy_contract import (
    CORE_DEFAULT_MIXED_PORT,
    CORE_ENABLED_KEY,
    CORE_PORT_KEY,
    CORE_USE_FOR_APP_KEY,
)

ENABLED_KEY = CORE_ENABLED_KEY
USE_FOR_APP_KEY = CORE_USE_FOR_APP_KEY
PORT_KEY = CORE_PORT_KEY
DEFAULT_MIXED_PORT = CORE_DEFAULT_MIXED_PORT
CONTROLLER_PORT_KEY = "proxy_core_controller_port"
MODE_KEY = "proxy_core_mode"
SUBSCRIPTION_URL_KEY = "proxy_core_subscription_url"
SUBSCRIPTION_UPDATE_HOURS_KEY = "proxy_core_subscription_update_hours"
DIRECT_DOMAINS_KEY = "proxy_core_direct_domains"
CONTROLLER_SECRET_KEY = "proxy_core_controller_secret"
BINARY_VERSION_KEY = "proxy_core_binary_version"
BINARY_SHA_KEY = "proxy_core_binary_sha256"
MANUAL_CONFIG_KEY = "proxy_core_manual_config"
# 手动粘贴的节点配置上限: 机场整包通常 <100KB, 256KiB 已远超需要。
MAX_MANUAL_CONFIG_CHARS = 262_144

DEFAULT_CONTROLLER_PORT = 19090
MODES = ("rule", "global", "direct")

# patch_services 持久化键(不含 binary_*, 它们只由安装器写入)。
SETTINGS_KEYS = (
    ENABLED_KEY, USE_FOR_APP_KEY, PORT_KEY, CONTROLLER_PORT_KEY, MODE_KEY,
    SUBSCRIPTION_URL_KEY, SUBSCRIPTION_UPDATE_HOURS_KEY, DIRECT_DOMAINS_KEY,
    CONTROLLER_SECRET_KEY, BINARY_VERSION_KEY, BINARY_SHA_KEY,
    MANUAL_CONFIG_KEY,
)

_FIELD_TO_KEY = {
    "enabled": ENABLED_KEY,
    "use_for_app": USE_FOR_APP_KEY,
    "port": PORT_KEY,
    "controller_port": CONTROLLER_PORT_KEY,
    "mode": MODE_KEY,
    "subscription_url": SUBSCRIPTION_URL_KEY,
    "subscription_update_hours": SUBSCRIPTION_UPDATE_HOURS_KEY,
    "direct_domains": DIRECT_DOMAINS_KEY,
    "controller_secret": CONTROLLER_SECRET_KEY,
    "binary_version": BINARY_VERSION_KEY,
    "binary_sha256": BINARY_SHA_KEY,
    "manual_config": MANUAL_CONFIG_KEY,
}

# 由管理端保存写回的字段; binary_* 与 controller_secret 由管理器/安装器维护。
EDITABLE_FIELDS = frozenset({
    "enabled", "use_for_app", "port", "controller_port", "mode",
    "subscription_url", "subscription_update_hours", "direct_domains",
    "clear_subscription_url", "manual_config", "clear_manual_config",
})


def default_settings() -> dict[str, Any]:
    return {
        "enabled": False,
        "use_for_app": False,
        "port": DEFAULT_MIXED_PORT,
        "controller_port": DEFAULT_CONTROLLER_PORT,
        "mode": "rule",
        "subscription_url": "",
        "subscription_update_hours": 24,
        "direct_domains": [],
        "controller_secret": "",
        "binary_version": "",
        "binary_sha256": "",
        "manual_config": "",
    }


def _int_field(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if minimum <= value <= maximum else default


def read_settings(configuration: Any) -> dict[str, Any]:
    """Tolerant read: corrupted persisted values fall back to defaults."""
    services = configuration.private_payload().get("services") or {}
    if not isinstance(services, dict):
        services = {}
    cfg = default_settings()
    for field, key in _FIELD_TO_KEY.items():
        if key not in services:
            continue
        raw = services[key]
        if field in {"enabled", "use_for_app"}:
            cfg[field] = raw is True
        elif field == "port":
            cfg[field] = _int_field(raw, DEFAULT_MIXED_PORT, 1024, 65535)
        elif field == "controller_port":
            cfg[field] = _int_field(raw, DEFAULT_CONTROLLER_PORT, 1024, 65535)
        elif field == "subscription_update_hours":
            cfg[field] = _int_field(raw, 24, 1, 168)
        elif field == "mode":
            cfg[field] = raw if raw in MODES else "rule"
        elif field == "direct_domains":
            try:
                cfg[field] = normalize_direct_domains(raw) if isinstance(raw, list) else []
            except ValueError:
                cfg[field] = []
        else:
            cfg[field] = str(raw or "")
    return cfg


def validate_subscription_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("订阅链接必须为字符串")
    url = value.strip()
    if not url:
        return ""
    if len(url) > 2048 or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("订阅链接过长或包含非法字符")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("订阅链接必须是 http(s) 完整地址")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("订阅链接不能内嵌用户名密码, 请使用面板 token 链接")
    return url


def validate_manual_config(value: Any) -> str:
    """Validate a pasted Clash/mihomo node-provider payload.

    The payload is consumed by mihomo's proxy-provider, which reads the
    ``proxies:`` list out of an otherwise arbitrary config document, so
    validation stays structural: size cap, no NUL/control garbage, and a
    top-level ``proxies:`` key. Full YAML parsing stays with mihomo.
    """
    if not isinstance(value, str):
        raise ValueError("手动配置必须为文本")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        return ""
    if len(text) > MAX_MANUAL_CONFIG_CHARS:
        raise ValueError("手动配置过长")
    if "\x00" in text:
        raise ValueError("手动配置包含非法字符")
    if not re.search(r"(?m)^\s*proxies:\s*$", text):
        raise ValueError("手动配置必须包含顶层 proxies: 节点列表")
    return text + "\n"


def normalize_direct_domains(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("直连域名必须为最多 64 项的列表")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("直连域名项必须为字符串")
        text = item.strip().rstrip(".").lower()
        if not text or any(ch in text for ch in "/:@[]\\\r\n\t *"):
            raise ValueError("直连域名只接受完整域名, 不接受 URL 或通配符")
        try:
            text = text.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("直连域名项无效") from exc
        if len(text) > 253 or any(
            not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
            or not all(ch.isalnum() or ch == "-" for ch in label)
            for label in text.split(".")
        ):
            raise ValueError("直连域名项无效")
        if text not in result:
            result.append(text)
    return result


def validate_patch(patch: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("代理核心配置必须为对象")
    merged = {**(current or default_settings())}
    if set(patch) - EDITABLE_FIELDS:
        raise ValueError("代理核心配置包含未知字段")
    for key in ("enabled", "use_for_app", "clear_subscription_url", "clear_manual_config"):
        if key in patch and type(patch[key]) is not bool:
            raise ValueError("代理核心开关必须为布尔值")
    for key in ("mode", "subscription_url", "manual_config"):
        if key in patch and not isinstance(patch[key], str):
            raise ValueError("代理核心文本配置必须为字符串")
    for key in ("port", "controller_port", "subscription_update_hours"):
        if key in patch and (isinstance(patch[key], bool) or not isinstance(patch[key], int)):
            raise ValueError("端口与更新周期必须为整数")
    if "direct_domains" in patch:
        merged["direct_domains"] = normalize_direct_domains(patch["direct_domains"])
    if "subscription_url" in patch:
        merged["subscription_url"] = validate_subscription_url(patch["subscription_url"])
    if patch.get("clear_subscription_url"):
        merged["subscription_url"] = ""
    if "manual_config" in patch:
        merged["manual_config"] = validate_manual_config(patch["manual_config"])
    if patch.get("clear_manual_config"):
        merged["manual_config"] = ""
    for key in ("enabled", "use_for_app", "mode", "port", "controller_port", "subscription_update_hours"):
        if key in patch:
            merged[key] = patch[key]
    if merged["mode"] not in MODES:
        raise ValueError("代理模式只支持 rule/global/direct")
    for key in ("port", "controller_port"):
        if not 1024 <= int(merged[key]) <= 65535:
            raise ValueError("代理核心端口必须为 1024-65535 的整数")
    if int(merged["port"]) == int(merged["controller_port"]):
        raise ValueError("控制器端口必须与代理端口不同")
    if merged["enabled"] and not merged["subscription_url"]:
        # 允许先启用后配订阅: 核心以直连模式运行, 状态面提示未配置订阅。
        pass
    return merged


def services_values(cfg: dict[str, Any]) -> dict[str, Any]:
    return {_FIELD_TO_KEY[field]: value for field, value in cfg.items() if field in _FIELD_TO_KEY}


def public_view(cfg: dict[str, Any]) -> dict[str, Any]:
    view = {key: value for key, value in cfg.items()
            if key not in ("controller_secret", "manual_config")}
    url = str(cfg.get("subscription_url") or "")
    view["subscription_url"] = ""
    view["subscription_url_set"] = bool(url)
    view["subscription_host"] = urllib.parse.urlsplit(url).hostname or "" if url else ""
    view["controller_secret_set"] = bool(cfg.get("controller_secret"))
    view["manual_config_set"] = bool(str(cfg.get("manual_config") or "").strip())
    view["modes"] = list(MODES)
    return view
