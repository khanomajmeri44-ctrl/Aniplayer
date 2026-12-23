"""声优关系图路由(只读投影, 片库角色缓存的图形态)。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..capabilities.web import WebRuntime
from ..voice_graph.service import VoiceGraphService


def build_voice_graph_router(
    runtime: Callable[..., WebRuntime],
    watch_access: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/voice-graph")

    @router.get("")
    async def voice_graph(
        request: Request,
        limit: int = 0,
        _rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(watch_access),
    ) -> JSONResponse:
        del _rt, _user
        service: VoiceGraphService = request.app.state.voice_graph
        payload = await asyncio.to_thread(service.build, limit=limit)
        return JSONResponse(
            payload,
            headers={"Cache-Control": "private, max-age=300, stale-while-revalidate=86400"},
        )

    return router
