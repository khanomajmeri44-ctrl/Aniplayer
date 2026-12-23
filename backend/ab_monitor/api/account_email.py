"""Account email verification, login, invitation management and registration."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ..capabilities.web import WebRuntime
from ..domain.schemas import (
    EmailCodeRequest,
    EmailPushToggle,
    EmailVerifyRequest,
    InviteCreate,
    InviteRegisterCodeRequest,
    InviteRegisterRequest,
)
from ..services.emailer import (
    ADDRESS_HOURLY_LIMIT,
    CODE_MAX_ATTEMPTS,
    CODE_TTL_SECONDS,
    SEND_COOLDOWN_SECONDS,
    EmailerError,
    email_config_from,
    generate_code,
    hash_code,
    normalize_email,
    send_email,
    verification_email_body,
)
from ..services.rate_limit import SlidingWindowLimiter
from .request_audit import write_audit

EMAIL_VERIFY_NAMESPACE = "email_verify"
EMAIL_LOGIN_NAMESPACE = "email_login"
REGISTER_NAMESPACE = "email_register"
INVITE_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def build_account_email_router(
    runtime: Callable[..., WebRuntime], current_user: Callable[..., Any],
    permission: Callable[[str], Any], limiter: SlidingWindowLimiter,
    secure_cookie: Callable[[Request], bool],
) -> APIRouter:
    router = APIRouter()

    def check_limit(request: Request, scope: str, limit: int, detail: str) -> None:
        host = request.client.host if request.client else "unknown"
        allowed, retry_after = limiter.check(f"{scope}:{host}", limit, 3600)
        if not allowed:
            raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(retry_after)})

    # ---- Account email binding: 服务端邮箱(SMTP) + 验证码绑定 ----

    def _smtp_config(rt: WebRuntime) -> Any:
        services = rt.configuration.private_payload().get("services") or {}
        return email_config_from(services)

    def _email_user_key(user: dict[str, Any]) -> str:
        return f"user:{user.get('id')}"

    def _email_addr_key(email: str) -> str:
        return "addr:" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:24]

    @router.get("/api/v1/account/email")
    def get_account_email(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        record = rt.web_auth.user_by_id(str(user.get("id") or "")) or {}
        return {
            "ok": True,
            "email": str(record.get("email") or ""),
            "push_enabled": bool(record.get("email_push_enabled")),
        }

    @router.post("/api/v1/account/email/code")
    def send_account_email_code(
        body: EmailCodeRequest,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            email = normalize_email(body.email)
        except EmailerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if rt.web_auth.user_email_taken(email, str(user.get("id") or "")):
            raise HTTPException(status_code=400, detail="该邮箱已被其他账户绑定")
        config = _smtp_config(rt)
        if not config.configured:
            raise HTTPException(status_code=400, detail="服务端尚未配置发件邮箱，请联系管理员先完成 SMTP 配置")
        now = time.time()
        user_key = _email_user_key(user)
        last = rt.repository.get_cache_entry(EMAIL_VERIFY_NAMESPACE, user_key)
        if last and isinstance(last.get("value"), dict):
            sent_at = float(last["value"].get("sent_at") or 0)
            if now - sent_at < SEND_COOLDOWN_SECONDS:
                wait = int(SEND_COOLDOWN_SECONDS - (now - sent_at)) + 1
                raise HTTPException(status_code=429, detail=f"发送太频繁，请 {wait} 秒后再试")
        addr_key = _email_addr_key(email)
        window = rt.repository.get_cache_entry(EMAIL_VERIFY_NAMESPACE, addr_key)
        raw_window = window.get("value") if window is not None else None
        window_value = raw_window if isinstance(raw_window, dict) else {}
        if now - float(window_value.get("window_start") or 0) < 3600 and int(window_value.get("count") or 0) >= ADDRESS_HOURLY_LIMIT:
            raise HTTPException(status_code=429, detail="该邮箱的验证码请求已达每小时上限，请稍后再试")
        code = generate_code()
        try:
            subject_line, body_text, html_body = verification_email_body(code, CODE_TTL_SECONDS // 60, seed=email)
            send_email(config, email, subject_line, body_text, html_body)
        except EmailerError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        # 冷却缓存在发送成功后才落: 发送失败不锁冷却(生产实锤: 端口配错+
        # SSL 握手失败→缓存已落→用户被 60s 冷却锁死但永远收不到邮件)。
        rt.repository.set_cache(
            EMAIL_VERIFY_NAMESPACE, user_key,
            {"email": email, "code_hash": hash_code(email, code), "attempts": 0, "sent_at": now},
            expires_at=now + CODE_TTL_SECONDS,
        )
        count = int(window_value.get("count") or 0) + 1 if now - float(window_value.get("window_start") or 0) < 3600 else 1
        rt.repository.set_cache(
            EMAIL_VERIFY_NAMESPACE, addr_key,
            {"window_start": now, "count": count},
            expires_at=now + 3600,
        )
        return {"ok": True, "email": email, "cooldown": SEND_COOLDOWN_SECONDS, "ttl_minutes": CODE_TTL_SECONDS // 60}

    @router.post("/api/v1/account/email/verify")
    def verify_account_email(
        body: EmailVerifyRequest,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            email = normalize_email(body.email)
        except EmailerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        code = str(body.code or "").strip()
        user_key = _email_user_key(user)
        entry = rt.repository.get_cache_entry(EMAIL_VERIFY_NAMESPACE, user_key)
        raw_value = entry.get("value") if entry is not None else None
        value = raw_value if isinstance(raw_value, dict) else {}
        if entry is None or not value or str(value.get("email") or "") != email:
            raise HTTPException(status_code=400, detail="请先获取验证码")
        if int(value.get("attempts") or 0) >= CODE_MAX_ATTEMPTS:
            rt.repository.delete_cache_entry(EMAIL_VERIFY_NAMESPACE, user_key)
            raise HTTPException(status_code=400, detail="验证码尝试次数过多，请重新获取")
        if hash_code(email, code) != str(value.get("code_hash") or ""):
            value["attempts"] = int(value.get("attempts") or 0) + 1
            rt.repository.set_cache(
                EMAIL_VERIFY_NAMESPACE, user_key, value,
                expires_at=float(entry.get("expires_at") or time.time() + CODE_TTL_SECONDS),
            )
            raise HTTPException(status_code=400, detail="验证码不正确")
        try:
            bound = rt.web_auth.set_user_email(str(user.get("id") or ""), email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        rt.repository.delete_cache_entry(EMAIL_VERIFY_NAMESPACE, user_key)
        return {"ok": True, "email": bound}

    @router.delete("/api/v1/account/email")
    def unbind_account_email(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        rt.web_auth.clear_user_email(str(user.get("id") or ""))
        return {"ok": True}

    @router.post("/api/v1/account/email/push")
    def set_account_email_push(
        body: EmailPushToggle,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            enabled = rt.web_auth.set_user_email_push(str(user.get("id") or ""), bool(body.enabled))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "enabled": enabled}

    # ---- 邮箱验证码登录(未认证; 仅已绑定邮箱的账户可用) ----

    @router.post("/api/v1/auth/email/code")
    def auth_email_code(
        request: Request,
        body: EmailCodeRequest,
        rt: WebRuntime = Depends(runtime),
    ) -> dict[str, Any]:
        check_limit(request, "email-code", 10, "该地址请求过于频繁，请一小时后再试")
        try:
            email = normalize_email(body.email)
        except EmailerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        target = rt.web_auth.user_by_email(email)
        if not target or not bool(target.get("enabled", True)):
            raise HTTPException(status_code=400, detail="该邮箱未绑定任何账户，请先用密码登录后在账户页绑定")
        config = _smtp_config(rt)
        if not config.configured:
            raise HTTPException(status_code=400, detail="服务端尚未配置发件邮箱，请联系管理员先完成 SMTP 配置")
        now = time.time()
        addr_key = "login:" + _email_addr_key(email)
        last = rt.repository.get_cache_entry(EMAIL_LOGIN_NAMESPACE, addr_key)
        if last and isinstance(last.get("value"), dict):
            sent_at = float(last["value"].get("sent_at") or 0)
            if now - sent_at < SEND_COOLDOWN_SECONDS:
                wait = int(SEND_COOLDOWN_SECONDS - (now - sent_at)) + 1
                raise HTTPException(status_code=429, detail=f"发送太频繁，请 {wait} 秒后再试")
        code = generate_code()
        try:
            subject_line, body_text, html_body = verification_email_body(code, CODE_TTL_SECONDS // 60, seed=email)
            send_email(config, email, subject_line, body_text, html_body)
        except EmailerError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        rt.repository.set_cache(
            EMAIL_LOGIN_NAMESPACE, addr_key,
            {"email": email, "code_hash": hash_code(email, code), "attempts": 0, "sent_at": now},
            expires_at=now + CODE_TTL_SECONDS,
        )
        return {"ok": True, "email": email, "cooldown": SEND_COOLDOWN_SECONDS}

    @router.post("/api/v1/auth/email/login")
    def auth_email_login(
        request: Request,
        body: EmailVerifyRequest,
        rt: WebRuntime = Depends(runtime),
    ) -> Response:
        check_limit(request, "email-login", 20, "尝试过于频繁，请一小时后再试")
        try:
            email = normalize_email(body.email)
        except EmailerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        code = str(body.code or "").strip()
        addr_key = "login:" + _email_addr_key(email)
        entry = rt.repository.get_cache_entry(EMAIL_LOGIN_NAMESPACE, addr_key)
        raw_value = entry.get("value") if entry is not None else None
        value = raw_value if isinstance(raw_value, dict) else {}
        if entry is None or not value or str(value.get("email") or "") != email:
            raise HTTPException(status_code=400, detail="请先获取验证码")
        if int(value.get("attempts") or 0) >= CODE_MAX_ATTEMPTS:
            rt.repository.delete_cache_entry(EMAIL_LOGIN_NAMESPACE, addr_key)
            raise HTTPException(status_code=400, detail="验证码尝试次数过多，请重新获取")
        if hash_code(email, code) != str(value.get("code_hash") or ""):
            value["attempts"] = int(value.get("attempts") or 0) + 1
            rt.repository.set_cache(
                EMAIL_LOGIN_NAMESPACE, addr_key, value,
                expires_at=float(entry.get("expires_at") or time.time() + CODE_TTL_SECONDS),
            )
            raise HTTPException(status_code=400, detail="验证码不正确")
        user = rt.web_auth.user_by_email(email)
        if not user or not bool(user.get("enabled", True)):
            raise HTTPException(status_code=400, detail="该邮箱未绑定任何账户")
        rt.repository.delete_cache_entry(EMAIL_LOGIN_NAMESPACE, addr_key)
        token = rt.web_auth.make_session(user)
        payload = rt.web_auth.public_state(user)
        response = JSONResponse(payload)
        response.set_cookie(
            key=rt.web_auth.COOKIE_NAME,
            value=token,
            max_age=rt.web_auth.SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=secure_cookie(request),
            path="/",
        )
        return response

    # ---- 邀请码注册: 管理员发码(携带默认权限) + 邮箱验证码完成注册 ----

    def _invite_code_generate() -> str:
        import secrets as _secrets
        groups = ("".join(_secrets.choice(INVITE_CODE_ALPHABET) for _ in range(4)) for _ in range(3))
        return "-".join(groups)

    def _invite_normalize(value: str) -> str:
        return re.sub(r"\s+", "", str(value or "")).upper()

    def _invite_valid_row(row: dict[str, Any] | None) -> bool:
        return isinstance(row, dict)

    @router.get("/api/v1/invites")
    async def list_invites(
        rt: WebRuntime = Depends(runtime),
        _actor: dict[str, Any] = Depends(permission("users.manage")),
    ) -> dict[str, Any]:
        return {"ok": True, "invites": rt.repository.list_invites()}

    @router.post("/api/v1/invites")
    async def create_invite(
        request: Request,
        body: InviteCreate,
        rt: WebRuntime = Depends(runtime),
        actor: dict[str, Any] = Depends(permission("users.manage")),
    ) -> dict[str, Any]:
        import secrets as _secrets
        # 自定义号码: 规范化大写后查重, 冲突返回 409; 留空由服务端随机生成。
        code = str(body.code or "").strip().upper()
        if code:
            if rt.repository.invite_code_exists(code):
                raise HTTPException(status_code=409, detail="邀请码已被使用，请换一个号码")
        else:
            code = "-".join(
                "".join(_secrets.choice(INVITE_CODE_ALPHABET) for _ in range(4)) for _ in range(3)
            )
        name = str(body.name or "").strip()
        created = rt.repository.create_invite({
            "code": code,
            "name": name,
            "created_by": str(actor.get("id") or ""),
            "permissions": [str(item) for item in body.permissions if str(item).strip()],
            "daily_traffic_limit_gb": float(body.daily_traffic_limit_gb),
            "max_uses": int(body.max_uses),
            "expires_at": time.time() + body.expires_days * 86400 if body.expires_days > 0 else None,
        })
        await write_audit(
            request, rt, getattr(request.state, "request_id", ""), str(actor.get("id") or ""), "invite.create", "invite",
            {"invite_id": created["id"], "max_uses": int(body.max_uses), "expires_days": int(body.expires_days)},
        )
        return {"ok": True, "invite": {**created, "permissions": body.permissions, "daily_traffic_limit_gb": body.daily_traffic_limit_gb}}

    @router.delete("/api/v1/invites/{invite_id}")
    async def delete_invite(
        invite_id: int,
        rt: WebRuntime = Depends(runtime),
        _actor: dict[str, Any] = Depends(permission("users.manage")),
    ) -> dict[str, Any]:
        if not rt.repository.delete_invite(invite_id):
            raise HTTPException(status_code=404, detail="邀请码不存在")
        return {"ok": True}

    @router.post("/api/v1/register/email-code")
    def register_email_code(
        request: Request,
        body: InviteRegisterCodeRequest,
        rt: WebRuntime = Depends(runtime),
    ) -> dict[str, Any]:
        check_limit(request, "register-code", 10, "该地址请求过于频繁，请一小时后再试")
        invite_code = _invite_normalize(body.invite_code)
        if not _invite_valid_row(rt.repository.probe_invite(invite_code)):
            raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        try:
            email = normalize_email(body.email)
        except EmailerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if rt.web_auth.user_email_taken(email, ""):
            raise HTTPException(status_code=400, detail="该邮箱已注册，请直接登录")
        config = _smtp_config(rt)
        if not config.configured:
            raise HTTPException(status_code=400, detail="服务端尚未配置发件邮箱，请联系管理员先完成 SMTP 配置")
        now = time.time()
        addr_key = "register:" + _email_addr_key(email)
        last = rt.repository.get_cache_entry(REGISTER_NAMESPACE, addr_key)
        if last and isinstance(last.get("value"), dict):
            sent_at = float(last["value"].get("sent_at") or 0)
            if now - sent_at < SEND_COOLDOWN_SECONDS:
                wait = int(SEND_COOLDOWN_SECONDS - (now - sent_at)) + 1
                raise HTTPException(status_code=429, detail=f"发送太频繁，请 {wait} 秒后再试")
        code = generate_code()
        try:
            subject_line, body_text, html_body = verification_email_body(code, CODE_TTL_SECONDS // 60, seed=email)
            send_email(config, email, subject_line, body_text, html_body)
        except EmailerError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        rt.repository.set_cache(
            REGISTER_NAMESPACE, addr_key,
            {"email": email, "invite_code": invite_code, "code_hash": hash_code(email, code), "attempts": 0, "sent_at": now},
            expires_at=now + CODE_TTL_SECONDS,
        )
        return {"ok": True, "email": email, "cooldown": SEND_COOLDOWN_SECONDS}

    @router.post("/api/v1/register")
    async def invite_register(
        request: Request,
        body: InviteRegisterRequest,
        rt: WebRuntime = Depends(runtime),
    ) -> Response:
        check_limit(request, "register", 20, "尝试过于频繁，请一小时后再试")
        invite_code = _invite_normalize(body.invite_code)
        consumed = rt.repository.consume_invite(invite_code)
        if not consumed:
            raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        try:
            try:
                email = normalize_email(body.email)
            except EmailerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            code = str(body.code or "").strip()
            addr_key = "register:" + _email_addr_key(email)
            entry = rt.repository.get_cache_entry(REGISTER_NAMESPACE, addr_key)
            raw_value = entry.get("value") if entry is not None else None
            value = raw_value if isinstance(raw_value, dict) else {}
            if entry is None or not value or str(value.get("email") or "") != email or str(value.get("invite_code") or "") != invite_code:
                raise HTTPException(status_code=400, detail="请先获取验证码")
            if int(value.get("attempts") or 0) >= CODE_MAX_ATTEMPTS:
                rt.repository.delete_cache_entry(REGISTER_NAMESPACE, addr_key)
                raise HTTPException(status_code=400, detail="验证码尝试次数过多，请重新获取")
            if hash_code(email, code) != str(value.get("code_hash") or ""):
                value["attempts"] = int(value.get("attempts") or 0) + 1
                rt.repository.set_cache(
                    REGISTER_NAMESPACE, addr_key, value,
                    expires_at=float(entry.get("expires_at") or time.time() + CODE_TTL_SECONDS),
                )
                raise HTTPException(status_code=400, detail="验证码不正确")
            if rt.web_auth.user_email_taken(email, ""):
                raise HTTPException(status_code=400, detail="该邮箱已被其他账户绑定")
            try:
                user = await asyncio.to_thread(
                    rt.web_auth.create_user, body.username.strip(), body.password,
                    consumed.get("permissions") or [], consumed.get("daily_traffic_limit_gb") or 0,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        except HTTPException:
            # 预检/建号失败归还邀请名额: 验证码输错/邮箱被占/用户名冲突不再烧掉
            # 邀请次数(audit 2026-10-11 BE-SEC-04); 并发抢注仍由 consume 原子事务兜底。
            rt.repository.release_invite(invite_code)
            raise
        with contextlib.suppress(Exception):
            rt.web_auth.set_user_email(str(user.get("id") or ""), email)  # 落库失败不阻断注册, 登录后可补绑。
        rt.repository.delete_cache_entry(REGISTER_NAMESPACE, addr_key)
        await write_audit(
            request, rt, getattr(request.state, "request_id", ""), str(user.get("id") or ""), "auth.invite_register",
            "invite", {"invite_id": consumed["id"]},
        )
        token = rt.web_auth.make_session(user)
        payload = rt.web_auth.public_state(user)
        response = JSONResponse(payload)
        response.set_cookie(
            key=rt.web_auth.COOKIE_NAME,
            value=token,
            max_age=rt.web_auth.SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=secure_cookie(request),
            path="/",
        )
        return response

    return router
