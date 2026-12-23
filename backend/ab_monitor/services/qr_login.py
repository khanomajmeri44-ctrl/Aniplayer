from __future__ import annotations

import hashlib
import re
import secrets
import time
from typing import Any

from ..capabilities.qr_login import QrLoginRuntime


class QrLoginError(ValueError):
    pass


class QrLoginService:
    LIFETIME_SECONDS = 2 * 60

    def __init__(self, runtime: QrLoginRuntime):
        self.runtime = runtime
        self.capabilities = runtime.qr_login

    @staticmethod
    def secret_hash(secret: str) -> str:
        return hashlib.sha256(secret.encode("ascii")).hexdigest()

    @staticmethod
    def device_label(user_agent: str) -> str:
        value = (user_agent or "")[:512]
        if re.search(r"iPhone|iPod", value, re.I):
            platform = "iPhone"
        elif re.search(r"iPad", value, re.I):
            platform = "iPad"
        elif re.search(r"Android", value, re.I):
            platform = "Android 设备"
        elif re.search(r"Windows", value, re.I):
            platform = "Windows 设备"
        elif re.search(r"Macintosh|Mac OS", value, re.I):
            platform = "Mac 设备"
        elif re.search(r"Linux", value, re.I):
            platform = "Linux 设备"
        else:
            platform = "新设备"
        if re.search(r"Edg/", value):
            browser = "Edge"
        elif re.search(r"Firefox/", value):
            browser = "Firefox"
        elif re.search(r"Chrome/|CriOS/", value):
            browser = "Chrome"
        elif re.search(r"Safari/", value):
            browser = "Safari"
        else:
            browser = "浏览器"
        return f"{platform} · {browser}"

    def start(self, user_agent: str) -> dict[str, Any]:
        ticket = secrets.token_urlsafe(18)
        secret = secrets.token_urlsafe(32)
        expires_at = time.time() + self.LIFETIME_SECONDS
        row = self.runtime.repository.create_qr_login_ticket(
            ticket,
            self.secret_hash(secret),
            self.device_label(user_agent),
            expires_at,
        )
        return {
            "ok": True,
            "ticket": ticket,
            "secret": secret,
            "device": row["requester_device"],
            "expires_at": expires_at,
        }

    def inspect(self, ticket: str, secret: str) -> dict[str, Any]:
        row = self.runtime.repository.inspect_qr_login_ticket(ticket, self.secret_hash(secret))
        if not row:
            raise QrLoginError("二维码无效")
        if row["state"] not in {"pending", "approved"}:
            raise QrLoginError(self.state_message(str(row["state"])))
        return {
            "ok": True,
            "state": row["state"],
            "device": row["requester_device"],
            "expires_at": row["expires_at"],
        }

    def approve(self, ticket: str, secret: str, user_id: str) -> dict[str, Any]:
        row = self.runtime.repository.approve_qr_login_ticket(
            ticket,
            self.secret_hash(secret),
            user_id,
        )
        if not row:
            raise QrLoginError("二维码无效")
        if row["state"] != "approved" or not row.get("approved_now"):
            raise QrLoginError(self.state_message(str(row["state"])))
        return {"ok": True, "state": "approved", "device": row["requester_device"]}

    def exchange(self, ticket: str, secret: str) -> dict[str, Any]:
        row = self.runtime.repository.consume_qr_login_ticket(ticket, self.secret_hash(secret))
        if not row:
            raise QrLoginError("二维码无效")
        state = str(row["state"])
        if state == "pending":
            return {"ok": True, "state": "pending", "expires_at": row["expires_at"]}
        if state != "consumed" or not row.get("consumed_now") or not row.get("approved_user_id"):
            raise QrLoginError(self.state_message(state))
        user = self.capabilities.user_lookup(str(row["approved_user_id"]))
        if not user or not bool(user.get("enabled", True)):
            raise QrLoginError("授权账户已停用")
        return {"ok": True, "state": "authenticated", "user": user}

    def cancel(self, ticket: str, secret: str) -> dict[str, Any]:
        row = self.runtime.repository.cancel_qr_login_ticket(ticket, self.secret_hash(secret))
        return {"ok": True, "state": str(row["state"]) if row else "unknown"}

    @staticmethod
    def state_message(state: str) -> str:
        return {
            "expired": "二维码已过期，请在登录设备上刷新",
            "canceled": "二维码已取消",
            "consumed": "二维码已经使用，不能重复登录",
            "approved": "登录授权正在完成，请勿重复确认",
        }.get(state, "二维码状态无效")
