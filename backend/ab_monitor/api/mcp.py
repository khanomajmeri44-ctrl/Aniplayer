"""管理员专属 MCP 服务器配置与连通性测试路由。"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from ..capabilities.web import WebRuntime
from ..mcp.manager import McpManager
from .request_audit import write_audit


def _get_manager(request: Request, rt: WebRuntime) -> McpManager:
    manager = getattr(request.app.state, "mcp_manager", None)
    if isinstance(manager, McpManager):
        return manager
    agent_svc = getattr(request.app.state, "agent", None) or getattr(request.app.state, "agent_service", None)
    if agent_svc is not None:
        svc_mcp = getattr(agent_svc, "mcp", None)
        if isinstance(svc_mcp, McpManager):
            return svc_mcp
    created = McpManager(rt)
    request.app.state.mcp_manager = created
    return created


def build_mcp_router(
    runtime: Callable[..., WebRuntime],
    administrator: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/admin/mcp")

    @router.get("/servers")
    async def list_mcp_servers(
        request: Request,
        rt: WebRuntime = Depends(runtime),
        _admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        del _admin
        manager = _get_manager(request, rt)
        return await asyncio.to_thread(manager.list_public_servers)

    @router.put("/builtin/glm-web-search")
    async def update_glm_web_search(
        request: Request,
        payload: dict[str, Any] = Body(...),
        rt: WebRuntime = Depends(runtime),
        admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        manager = _get_manager(request, rt)
        try:
            result = await asyncio.to_thread(manager.save_glm_web_search, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await write_audit(
            request, rt,
            f"mcp:{time.time_ns()}",
            str(admin.get("id") or "") or None,
            "mcp.glm_web_search.update",
            "mcp",
            {"enabled": bool((result.get("builtin") or {}).get("enabled"))},
        )
        return result

    @router.post("/servers")
    async def create_mcp_server(
        request: Request,
        payload: dict[str, Any] = Body(...),
        rt: WebRuntime = Depends(runtime),
        admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        manager = _get_manager(request, rt)
        try:
            result = await asyncio.to_thread(manager.upsert_custom_server, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await write_audit(
            request, rt,
            f"mcp:{time.time_ns()}",
            str(admin.get("id") or "") or None,
            "mcp.server.upsert",
            "mcp",
            {"count": len(result.get("servers") or [])},
        )
        return result

    @router.put("/servers/{server_id}")
    async def update_mcp_server(
        server_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
        rt: WebRuntime = Depends(runtime),
        admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        manager = _get_manager(request, rt)
        try:
            result = await asyncio.to_thread(manager.upsert_custom_server, payload, server_id_override=server_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await write_audit(
            request, rt,
            f"mcp:{time.time_ns()}",
            str(admin.get("id") or "") or None,
            "mcp.server.update",
            server_id,
            {"count": len(result.get("servers") or [])},
        )
        return result

    @router.delete("/servers/{server_id}")
    async def delete_mcp_server(
        server_id: str,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        manager = _get_manager(request, rt)
        try:
            result = await asyncio.to_thread(manager.delete_custom_server, server_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
        await write_audit(
            request, rt,
            f"mcp:{time.time_ns()}",
            str(admin.get("id") or "") or None,
            "mcp.server.delete",
            server_id,
            {},
        )
        return result

    @router.post("/servers/{server_id}/test")
    async def test_mcp_server(
        server_id: str,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        _admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        del _admin
        manager = _get_manager(request, rt)
        try:
            return await asyncio.to_thread(manager.test_server, server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc

    @router.post("/import-json")
    async def import_mcp_servers_json(
        request: Request,
        payload: dict[str, Any] = Body(...),
        rt: WebRuntime = Depends(runtime),
        admin: dict[str, Any] = Depends(administrator),
    ) -> dict[str, Any]:
        manager = _get_manager(request, rt)
        raw_json = str(payload.get("json") or "")
        try:
            result = await asyncio.to_thread(manager.import_json_servers, raw_json)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await write_audit(
            request, rt,
            f"mcp:{time.time_ns()}",
            str(admin.get("id") or "") or None,
            "mcp.server.import",
            "mcp",
            result.get("imported") or {},
        )
        return result

    return router
