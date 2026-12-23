"""Plain text, safe error details and redaction for agent output."""

from __future__ import annotations

import ipaddress
import re
from typing import Any


def _clean_text(value: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


# 普通用户可见文本的服务器侧敏感模式: 本地文件系统路径与内网地址。
_REDACT_POSIX_PATH = re.compile(
    r"(?<![\w])/(?:opt|srv|media|mnt|home|root|var|etc|tmp|usr|data|volumes?|config|app)/[A-Za-z0-9._/\- ]+"
)
_REDACT_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\(?:[A-Za-z0-9._\- ]+[\\/])+[A-Za-z0-9._\- ]*")
_REDACT_INTERNAL_ADDRESS = re.compile(
    r"\b(?:(?:10|127)\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?::\d+)?\b"
)


def _redact_sensitive_text(value: Any) -> str:
    """Mask server-local paths and internal addresses for non-admin readers."""
    text = str(value or "")
    text = _REDACT_POSIX_PATH.sub(lambda match: "[本地路径]", text)
    text = _REDACT_WINDOWS_PATH.sub(lambda match: "[本地路径]", text)
    text = _REDACT_INTERNAL_ADDRESS.sub(lambda match: "[内网地址]", text)

    def _mask_non_global_ip(match: re.Match[str]) -> str:
        token = match.group(0)
        try:
            address = ipaddress.ip_address(token.strip("[]"))
        except ValueError:
            return token
        return "[内网地址]" if not address.is_global else token

    # IPv6: 先处理 [v6]:port 的方括号形式, 再处理裸地址; 合法但非全局
    # (回环/链路本地/ULA)才替换, 形似的时间 "10:07:22" 由 ip_address 校验挡回。
    text = re.sub(r"\[[0-9A-Fa-f:]+\](?::\d+)?", _mask_non_global_ip, text)
    text = re.sub(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:.])", _mask_non_global_ip, text)
    return text


def _clean_markdown(value: Any, limit: int = 3_000) -> str:
    """Like _clean_text but keeps line structure so markdown tables/lists survive."""
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in str(value or "").splitlines()]
    out: list[str] = []
    pending_blank = False
    for line in lines:
        if not line:
            pending_blank = bool(out)
            continue
        if pending_blank:
            out.append("")
            pending_blank = False
        out.append(line)
    return "\n".join(out)[:limit]


def _safe_error(exc: BaseException) -> str:
    """Sanitize exceptions before persisting them in user-visible run state.

    ValueError messages are business copy written for users; keep them (bounded).
    Any other exception may embed upstream response bodies, paths or keys, so
    only its type is kept and the detail is replaced with a generic notice.
    """
    if isinstance(exc, ValueError):
        return str(exc)[:200]
    return f"{type(exc).__name__}: 内部服务暂时不可用，请稍后重试"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_dict_list(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _public_ai_warning(exc: BaseException) -> str:
    message = str(exc).lower()
    if (
        "arrearage" in message
        or "overdue" in message
        or "402" in message
        or "insufficient balance" in message
        or "余额" in message
    ):
        return "AI 模型账户余额不足（欠费），本次请求未执行；请管理员为模型账户充值。"
    if "401" in message or "403" in message or "unauthorized" in message or "api key" in message:
        return "AI 模型鉴权失败，本次请求未执行；请管理员检查模型配置。"
    if "429" in message or "rate limit" in message:
        return "AI 模型当前请求繁忙，本次请求未执行。"
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)) or "timed out" in message:
        return "AI 模型网络连接暂时不可用，本次请求未执行。"
    return "AI 条件解析暂时不可用，本次请求未执行。"


def _redact_trace_text(value: Any, limit: int = 1_000) -> str:
    """Keep the audit trail useful without exposing host details or credentials."""
    text = _clean_text(value, limit)
    text = re.sub(r"(?i)\b(?:sk|key|token|bearer)[-_A-Za-z0-9.]{8,}\b", "████", text)
    text = re.sub(r"(?i)(api[_ -]?key|authorization|token|password|密码)\s*[:=]\s*\S+", r"\1: ████", text)
    text = re.sub(r"(?i)\b[A-Z]:\\[^\s,，;；]+", "████", text)
    text = re.sub(r"(?<!\w)/(?:mnt|opt|home|root|var|tmp|srv)(?:/[^\s,，;；]+)+", "████", text)

    def redact_ip(match: re.Match[str]) -> str:
        try:
            address = ipaddress.ip_address(match.group(0))
        except ValueError:
            return match.group(0)
        return "████" if not address.is_global else match.group(0)

    return re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", redact_ip, text)


def _urls_from_text(value: str) -> list[str]:
    matches = re.findall(r"https?://[^\s<>\[\]{}\"']+", value or "", flags=re.IGNORECASE)
    return list(dict.fromkeys(item.rstrip(".,，。!！?？;；:：)）") for item in matches))[:3]
