"""Egress resolution for core-adjacent outbound fetches.

Installer downloads and subscription metadata fetches must respect the same
purpose-routed egress as the rest of the application, and must ride the
managed core loopback once the core takes over application egress. Invalid
persisted configuration surfaces instead of silently going direct.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ..outbound_proxy import configured_proxy_config, effective_config_from_services, proxy_for


def effective_egress_endpoint(
    configuration: Any, purpose: str, url: str, *, use_core: bool = True,
) -> str | None:
    services = configuration.private_payload().get("services") or {}
    if not isinstance(services, dict):
        services = {}
    cfg = effective_config_from_services(services) if use_core else configured_proxy_config(services)
    return proxy_for(SimpleNamespace(proxy_config=cfg), purpose, url)
