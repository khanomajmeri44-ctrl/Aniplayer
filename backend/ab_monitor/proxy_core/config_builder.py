"""Deterministic mihomo YAML generation from validated proxy-core settings.

Only values that passed settings validation reach this builder; every
interpolated string is escaped (``_q``) or emitted via ``yaml.safe_dump``.
PyYAML is used read-only (``safe_load`` on the pasted payload,
``safe_dump`` for emission); no unsafe tags can round-trip.
"""
from __future__ import annotations

from typing import Any

import yaml

from .settings import normalize_direct_domains

GROUP_NAME = "AniPlayer"
PROVIDER_NAME = "subscription"
HEALTH_CHECK_URL = "https://www.gstatic.com/generate_204"

# 私网/回环永远直连: 核心绝不把内网流量交给远端节点。
PRIVATE_CIDRS = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
    "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)


def _q(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    escaped = "".join(ch for ch in escaped if ord(ch) >= 32 and ord(ch) != 127)
    return f'"{escaped}"'


def _manual_proxies(payload: str) -> list[dict[str, Any]] | None:
    """Extract the pasted document's top-level ``proxies`` list.

    mihomo (v1.19.x) ignores ``dialer-proxy`` on proxies loaded from a
    proxy-provider file — chains silently degrade to direct dialing. Inlining
    the nodes into the main config keeps chained nodes working, so manual
    payloads are emitted under the top-level ``proxies:`` key instead of the
    provider file. Returns None when the payload cannot be parsed as a usable
    node list; the builder then falls back to the legacy provider layout and
    lets mihomo surface the problem itself.
    """
    try:
        doc = yaml.safe_load(payload)
    except yaml.YAMLError:
        return None
    if not isinstance(doc, dict):
        return None
    proxies = doc.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        return None
    if not all(isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("name")
               for item in proxies):
        return None
    return proxies


def _inline_proxies_lines(proxies: list[dict[str, Any]]) -> list[str]:
    payload = yaml.safe_dump({"proxies": proxies}, allow_unicode=True,
                             sort_keys=False, default_flow_style=False)
    body = payload.strip("\n").split("\n")
    return ["proxies:"] + [f"  {line}" if line.strip() else line for line in body[1:]]


def build_config(cfg: dict[str, Any]) -> str:
    # 手动粘贴的节点配置优先于订阅链接: 同一 provider 槽位二选一, 避免
    # 两个来源互相覆盖对方的健康检查结果。
    manual = bool(str(cfg.get("manual_config") or "").strip())
    subscription = "" if manual else str(cfg.get("subscription_url") or "")
    # 未配置订阅时核心没有可用节点: 固定 direct 模式, 保证监听语义诚实。
    mode = str(cfg.get("mode") or "rule") if (manual or subscription) else "direct"
    manual_proxies = _manual_proxies(str(cfg.get("manual_config") or "")) if manual else None
    lines = [
        f"mixed-port: {int(cfg['port'])}",
        "allow-lan: false",
        "bind-address: 127.0.0.1",
        f"mode: {mode}",
        "log-level: warning",
        "ipv6: true",
        f"external-controller: 127.0.0.1:{int(cfg['controller_port'])}",
        f"secret: {_q(str(cfg.get('controller_secret') or ''))}",
        "profile:",
        "  store-selected: true",
    ]
    if manual_proxies is not None:
        # 手动节点内联进主配置(见 _manual_proxies): provider 文件里的
        # dialer-proxy 会被 mihomo 忽略, 链式节点会静默退化为直连。
        lines += _inline_proxies_lines(manual_proxies)
        lines += [
            "proxy-groups:",
            f"  - name: {GROUP_NAME}",
            "    type: select",
            "    proxies:",
        ]
        lines += [f"      - {_q(item['name'])}" for item in manual_proxies]
    elif manual:
        lines += [
            "proxy-providers:",
            f"  {PROVIDER_NAME}:",
            "    type: file",
            "    path: ./providers/manual.yaml",
            "    health-check:",
            "      enable: true",
            f"      url: {HEALTH_CHECK_URL}",
            "      interval: 600",
            "proxy-groups:",
            f"  - name: {GROUP_NAME}",
            "    type: select",
            "    use:",
            f"      - {PROVIDER_NAME}",
        ]
    elif subscription:
        hours = int(cfg.get("subscription_update_hours") or 24)
        lines += [
            "proxy-providers:",
            f"  {PROVIDER_NAME}:",
            "    type: http",
            f"    url: {_q(subscription)}",
            f"    interval: {max(1, hours) * 3600}",
            "    path: ./providers/subscription.yaml",
            "    health-check:",
            "      enable: true",
            f"      url: {HEALTH_CHECK_URL}",
            "      interval: 600",
            "proxy-groups:",
            f"  - name: {GROUP_NAME}",
            "    type: select",
            "    use:",
            f"      - {PROVIDER_NAME}",
        ]
    rules: list[str] = []
    for domain in normalize_direct_domains(cfg.get("direct_domains") or []):
        rules.append(f"DOMAIN-SUFFIX,{domain},DIRECT")
    for cidr in PRIVATE_CIDRS:
        rules.append(f"IP-CIDR,{cidr},DIRECT,no-resolve")
    rules.append(f"MATCH,{GROUP_NAME if (manual or subscription) else 'DIRECT'}")
    lines.append("rules:")
    lines.extend(f"  - {rule}" for rule in rules)
    return "\n".join(lines) + "\n"
