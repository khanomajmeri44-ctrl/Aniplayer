"""Public text projection without importing application or legacy services."""
from __future__ import annotations

import ipaddress
import re
from typing import Any

_PATH = re.compile(r"(?<![\w:/])/(?!/)[^\n\r\"'<>，。；、（）()]+")
_WINDOWS = re.compile(r"[A-Za-z]:\\[^\n\r\"'<>，。；、（）()]+")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")
_IPV6 = re.compile(r"\[[0-9A-Fa-f:]+(?:%[^\]]+)?\](?::\d+)?|(?<![\w:])[0-9A-Fa-f]*:[0-9A-Fa-f:]+(?:%[\w.-]+)?(?![\w:])")
_CREDENTIAL = re.compile(r"(?i)(\b(?:password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|authorization|cookie)[\"']?\s*[:=]\s*[\"']?)(?:Bearer\s+)?[^\s\"'&,;]+")
_URL_AUTH = re.compile(r"(?i)(https?://)[^\s/@]+:[^\s/@]+@")


def public_text(value: Any, *, diagnostic: bool = False) -> Any:
    if not isinstance(value, str):
        return value
    value = _URL_AUTH.sub(r"\1[凭据]@", value)
    value = _CREDENTIAL.sub(r"\1[凭据]", value)
    if diagnostic:
        return value
    value = _PATH.sub("[本地路径]", value)
    value = _WINDOWS.sub("[本地路径]", value)

    def mask_address(match: re.Match[str]) -> str:
        raw = match.group(0)
        address = raw.split("]", 1)[0].lstrip("[") if raw.startswith("[") else raw
        if "." in address:
            address = address.split(":", 1)[0]
        try:
            parsed = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return raw
        return raw if parsed.is_global else "[内网地址]"

    value = _IPV4.sub(mask_address, value)
    return _IPV6.sub(mask_address, value)


def public_deep(value: Any, *, diagnostic: bool = False, depth: int = 0) -> Any:
    """Recursively sanitize structured job payloads (stage details etc.)."""
    if depth > 8:
        return None
    if isinstance(value, str):
        return public_text(value, diagnostic=diagnostic)
    if isinstance(value, dict):
        return {str(key): public_deep(item, diagnostic=diagnostic, depth=depth + 1)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [public_deep(item, diagnostic=diagnostic, depth=depth + 1) for item in value]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return None
