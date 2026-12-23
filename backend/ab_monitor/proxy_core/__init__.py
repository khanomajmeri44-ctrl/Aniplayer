"""Managed proxy-core domain: mihomo child supervision, verified install,
loopback controller access and WebUI-facing settings.

The core replaces standalone proxy software: subscriptions, node selection
and routing live entirely in the AniPlayer web UI, while application egress
keeps the purpose-routed fail-closed semantics of outbound_proxy.
"""
from .config_builder import GROUP_NAME, PROVIDER_NAME, build_config
from .controller import CoreController, CoreControllerError
from .installer import DEFAULT_CORE_VERSION, ProxyCoreInstallError
from .manager import ProxyCoreManager
from .settings import (
    CONTROLLER_SECRET_KEY,
    DEFAULT_CONTROLLER_PORT,
    DEFAULT_MIXED_PORT,
    MODES,
    public_view,
    read_settings,
    validate_patch,
)

__all__ = [
    "CONTROLLER_SECRET_KEY",
    "DEFAULT_CONTROLLER_PORT",
    "DEFAULT_CORE_VERSION",
    "DEFAULT_MIXED_PORT",
    "GROUP_NAME",
    "MODES",
    "PROVIDER_NAME",
    "CoreController",
    "CoreControllerError",
    "ProxyCoreInstallError",
    "ProxyCoreManager",
    "build_config",
    "public_view",
    "read_settings",
    "validate_patch",
]
