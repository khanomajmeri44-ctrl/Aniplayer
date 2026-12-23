"""Passwordless guest access: login entry, status and administrator switch."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..capabilities.web import WebRuntime
from ..domain.schemas import GuestAccessUpdate


def build_guest_access_router(
    runtime: Callable[..., WebRuntime],
    users_manager: Callable[..., dict[str, Any]],
    auth_response: Callable[[Request, WebRuntime, dict[str, Any]], JSONResponse],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/auth/guest")
    async def guest_status(rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        return {
            "ok": True,
            "initialized": rt.web_auth.has_users(),
            "enabled": rt.web_auth.guest_access_enabled(),
        }

    @router.post("/api/v1/auth/guest")
    async def guest_login(request: Request, rt: WebRuntime = Depends(runtime)) -> JSONResponse:
        if not rt.web_auth.has_users():
            return JSONResponse({"ok": False, "error": "请先创建第一个账户"}, status_code=400)
        if not rt.web_auth.guest_access_enabled():
            return JSONResponse({"ok": False, "error": "管理员未开启访客访问"}, status_code=403)
        device_id = rt.web_auth.resolve_guest_device(request.cookies.get(rt.web_auth.GUEST_DEVICE_COOKIE))
        return auth_response(request, rt, rt.web_auth.guest_user(device_id))

    @router.get("/api/v1/users/guest-access")
    async def read_guest_access(
        rt: WebRuntime = Depends(runtime),
        _actor: dict[str, Any] = Depends(users_manager),
    ) -> dict[str, Any]:
        return {"ok": True, "guest_access": rt.web_auth.guest_access_enabled()}

    @router.post("/api/v1/users/guest-access")
    async def update_guest_access(
        body: GuestAccessUpdate,
        rt: WebRuntime = Depends(runtime),
        _actor: dict[str, Any] = Depends(users_manager),
    ) -> dict[str, Any]:
        enabled = await asyncio.to_thread(rt.web_auth.set_guest_access, body.enabled)
        return {"ok": True, "guest_access": enabled}

    return router
