"""Authenticated REST and WebSocket endpoints for the shared watch-room service."""
from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from ..capabilities.web import WebRuntime
from ..domain.schemas import WatchRoomCreate, WatchRoomMove
from ..services.rate_limit import SlidingWindowLimiter
from ..services.watch_rooms import WatchRoomError, WatchRoomService
from .http_rules import origin_matches_host


def build_watch_room_router(monitor_view: Callable[..., Any], limiter: SlidingWindowLimiter) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/watch-rooms")
    async def watch_rooms(
        request: Request,
        user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        del user
        service: WatchRoomService = request.app.state.watch_rooms
        return {"ok": True, "rooms": await service.list_rooms()}

    @router.post("/api/v1/watch-rooms")
    async def create_watch_room(
        body: WatchRoomCreate,
        request: Request,
        user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        allowed, retry_after = limiter.check(f"watch-room-create:{user.get('id')}", 6, 60)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"\u521b\u5efa\u623f\u95f4\u8fc7\u4e8e\u9891\u7e41\uff0c\u8bf7\u5728 {retry_after} \u79d2\u540e\u91cd\u8bd5",
            )
        service: WatchRoomService = request.app.state.watch_rooms
        room = await service.create(user, **body.model_dump())
        return {"ok": True, "room": room}

    @router.get("/api/v1/watch-rooms/{room_id}")
    async def watch_room(
        room_id: str,
        request: Request,
        user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        del user
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", room_id):
            raise HTTPException(status_code=404, detail="\u623f\u95f4\u4e0d\u5b58\u5728")
        service: WatchRoomService = request.app.state.watch_rooms
        return {"ok": True, "room": await service.room(room_id)}

    @router.delete("/api/v1/watch-rooms/{room_id}")
    async def close_watch_room(
        room_id: str,
        request: Request,
        user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", room_id):
            raise HTTPException(status_code=404, detail="\u623f\u95f4\u4e0d\u5b58\u5728")
        service: WatchRoomService = request.app.state.watch_rooms
        try:
            await service.close(room_id, str(user.get("id") or ""))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return {"ok": True}

    @router.post("/api/v1/watch-rooms/{room_id}/move")
    async def move_watch_room(
        room_id: str,
        body: WatchRoomMove,
        request: Request,
        user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", room_id):
            raise HTTPException(status_code=404, detail="房间不存在")
        service: WatchRoomService = request.app.state.watch_rooms
        try:
            return await service.move(room_id, str(user.get("id") or ""), **body.model_dump())
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except WatchRoomError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.websocket("/api/v1/watch-rooms/{room_id}/ws")
    async def watch_room_socket(websocket: WebSocket, room_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", room_id):
            await websocket.close(code=1008, reason="invalid room")
            return
        origin = websocket.headers.get("origin")
        if origin and not origin_matches_host(origin, websocket.headers.get("host", "")):
            await websocket.close(code=1008, reason="cross origin")
            return
        rt: WebRuntime = websocket.app.state.runtime
        user = await run_in_threadpool(rt.web_auth.verify_session, websocket.cookies.get(rt.web_auth.COOKIE_NAME))
        if not user or not rt.web_auth.has_permission(user, "monitor.view"):
            await websocket.close(code=1008, reason="authentication required")
            return
        service: WatchRoomService = websocket.app.state.watch_rooms
        await websocket.accept()
        try:
            await service.room(room_id)
        except WatchRoomError as exc:
            with suppress(Exception):
                await websocket.send_json({"type": "room_closed", "reason": str(exc)})
            with suppress(Exception):
                await websocket.close(code=1008)
            return
        try:
            await service.connect(room_id, user, websocket)
        except WebSocketDisconnect:
            return
        except WatchRoomError as exc:
            with suppress(Exception):
                await websocket.send_json({"type": "error", "message": str(exc)})
            with suppress(Exception):
                await websocket.close(code=1008)

    return router
