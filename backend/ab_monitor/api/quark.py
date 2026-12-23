"""Quark account and OpenList management routes."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..capabilities.web import WebRuntime
from ..domain.schemas import QuarkAgentLogin, QuarkCookieLogin, QuarkPageCodeLogin, QuarkTvPoll
from ..services.agent import AgentService
from ..services.quark import QuarkCliError


def build_quark_router(
    runtime: Callable[..., WebRuntime], agent_service: Callable[..., AgentService],
    quark_manager: Callable[..., Any],
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/quark/login/tv/qr")
    def quark_login_tv_qr(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.tv_login_qr()
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/login/tv/poll")
    def quark_login_tv_poll(
        body: QuarkTvPoll = QuarkTvPoll(),
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.tv_login_poll(session_id=body.session_id)
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return result

    @router.post("/api/v1/quark/login/agent")
    # Sync endpoint on purpose: login_with_agent_code shells out to the quark
    # CLI (up to 180s) and must run in the threadpool, not on the event loop.
    def quark_login_agent(
        body: QuarkAgentLogin,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.login_with_agent_code(body.code)
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/login/cookie")
    # Sync endpoint: validate_web_cookie performs a blocking urlopen.
    def quark_login_cookie(
        body: QuarkCookieLogin,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
        rt: WebRuntime = Depends(runtime),
    ) -> dict[str, Any]:
        try:
            result = service.quark.validate_web_cookie(body.cookie)
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        rt.configuration.patch_services({"quark_web_cookie": body.cookie})
        return {"ok": True, **result}

    @router.post("/api/v1/quark/openlist/sync")
    # Sync endpoint: sync_openlist_storage chains blocking urlopen calls.
    def quark_openlist_sync(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.sync_openlist_storage()
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/openlist/test")
    # Sync endpoint: test_openlist_connection performs a blocking urlopen login.
    def quark_openlist_test(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.test_openlist_connection()
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/openlist/repair")
    # Sync endpoint: repair_webdav_mount chains blocking OpenList/WebDAV calls.
    def quark_openlist_repair(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.repair_webdav_mount(force_refresh=True)
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/login/start")
    # Sync endpoint: login_start retries blocking signed requests with sleeps.
    def quark_login_start(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
    ) -> dict[str, Any]:
        try:
            result = service.quark.login_start()
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, **result}

    @router.post("/api/v1/quark/login/pagecode")
    # Sync endpoint: login_page_code performs a blocking urlopen.
    def quark_login_pagecode(
        body: QuarkPageCodeLogin,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(quark_manager),
        rt: WebRuntime = Depends(runtime),
    ) -> dict[str, Any]:
        try:
            result = service.quark.login_page_code(body.page_code, body.authorize_url)
        except QuarkCliError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        rt.configuration.patch_services({
            "quark_agent_access_token": result.get("access_token") or "",
            "quark_agent_refresh_token": result.get("refresh_token") or "",
            "quark_agent_device_id": result.get("device_id") or "",
        })
        return {"ok": True, "message": result.get("message")}

    return router
