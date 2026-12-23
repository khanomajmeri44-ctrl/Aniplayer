"""Administrator-owned managed proxy-core routes.

Every route is admin-gated. Errors carry our own messages only: proxy URLs,
subscription links, controller secrets and exception text never appear in
responses or logs.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ..capabilities.web import WebRuntime
from ..proxy_core.installer import ProxyCoreInstallError
from ..proxy_core.manager import ProxyCoreError


def build_proxy_core_router(
    runtime: Callable[..., WebRuntime],
    administrator: Callable[..., dict[str, Any]],
    core: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/settings/proxy-core")

    async def core_body(request: Request) -> dict[str, Any]:
        try:
            value = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="请求体必须为有效 JSON") from exc
        if not isinstance(value, dict):
            raise HTTPException(status_code=422, detail="请求体必须为对象")
        return value

    def _conflict(exc: ProxyCoreError) -> HTTPException:
        return HTTPException(status_code=409, detail=str(exc))

    @router.get("")
    def proxy_core_state(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                         manager: Any = Depends(core)) -> Any:
        return manager.public_state()

    @router.put("")
    async def proxy_core_apply(request: Request, _rt: WebRuntime = Depends(runtime),
                               _user: dict[str, Any] = Depends(administrator),
                               manager: Any = Depends(core)) -> Any:
        body = await core_body(request)

        try:
            return await asyncio.to_thread(manager.apply, body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/install")
    async def proxy_core_install(request: Request, _rt: WebRuntime = Depends(runtime),
                                 _user: dict[str, Any] = Depends(administrator),
                                 manager: Any = Depends(core)) -> Any:
        body = await core_body(request)
        version = body.get("version")
        if version is not None and not isinstance(version, str):
            raise HTTPException(status_code=422, detail="version 必须为字符串")

        try:
            return await asyncio.to_thread(manager.install, version)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProxyCoreInstallError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @router.post("/start")
    async def proxy_core_start(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                               manager: Any = Depends(core)) -> Any:

        try:
            return await asyncio.to_thread(manager.start)
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/stop")
    async def proxy_core_stop(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                              manager: Any = Depends(core)) -> Any:

        return await asyncio.to_thread(manager.stop)

    @router.post("/restart")
    async def proxy_core_restart(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                                 manager: Any = Depends(core)) -> Any:

        try:
            return await asyncio.to_thread(manager.restart)
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/test")
    async def proxy_core_test(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                              manager: Any = Depends(core)) -> Any:

        try:
            return await asyncio.to_thread(manager.test_egress)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/nodes")
    def proxy_core_nodes(_rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator),
                         manager: Any = Depends(core)) -> Any:
        try:
            return manager.nodes()
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/nodes/select")
    async def proxy_core_select(request: Request, _rt: WebRuntime = Depends(runtime),
                                _user: dict[str, Any] = Depends(administrator),
                                manager: Any = Depends(core)) -> Any:
        body = await core_body(request)

        try:
            return await asyncio.to_thread(manager.select_node, body.get("name"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/nodes/delay")
    async def proxy_core_delay(request: Request, _rt: WebRuntime = Depends(runtime),
                               _user: dict[str, Any] = Depends(administrator),
                               manager: Any = Depends(core)) -> Any:
        body = await core_body(request)
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise HTTPException(status_code=422, detail="name 必须为字符串")

        try:
            return await asyncio.to_thread(manager.delay_test, name)
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/mode")
    async def proxy_core_mode(request: Request, _rt: WebRuntime = Depends(runtime),
                              _user: dict[str, Any] = Depends(administrator),
                              manager: Any = Depends(core)) -> Any:
        body = await core_body(request)
        mode = body.get("mode")
        if not isinstance(mode, str):
            raise HTTPException(status_code=422, detail="mode 必须为字符串")

        try:
            return await asyncio.to_thread(manager.set_mode, mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    @router.post("/subscription/refresh")
    async def proxy_core_subscription_refresh(_rt: WebRuntime = Depends(runtime),
                                              _user: dict[str, Any] = Depends(administrator),
                                              manager: Any = Depends(core)) -> Any:

        try:
            return await asyncio.to_thread(manager.refresh_subscription)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProxyCoreError as exc:
            raise _conflict(exc) from None

    return router
