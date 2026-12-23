"""Agent 生成式 UI 的图片代理与 HTML 沙箱路由。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response

from ..agents.network import validate_public_url
from ..agents.ui_runtime import fetch_agent_ui_image, sandbox_headers, sandbox_html
from ..agents.ui_schema import find_html_node
from ..capabilities.web import WebRuntime
from ..services.agent import AgentService


def build_agent_ui_router(
    runtime: Callable[..., WebRuntime],
    agent_service: Callable[..., AgentService],
    agent_permission: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/agent/ui")

    @router.get("/image")
    async def get_agent_ui_image(
        url: str,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(agent_permission),
    ) -> Response:
        del _user
        try:
            safe_url = await asyncio.to_thread(validate_public_url, url)
            content, content_type = await asyncio.to_thread(
                fetch_agent_ui_image, safe_url, proxy=rt.research.public_proxy()
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail="图片获取失败") from exc
        return Response(
            content=content,
            media_type=content_type,
            headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/sandbox/{run_id}/{node_id}")
    async def get_agent_ui_sandbox(
        run_id: str,
        node_id: str,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> Response:
        run = service.get_run(run_id, str(user.get("id") or ""))
        if not run:
            raise HTTPException(status_code=404, detail="Agent 任务不存在")
        raw_result = run.get("result")
        result = raw_result if isinstance(raw_result, dict) else {}
        for document in result.get("ui") or []:
            if not isinstance(document, dict):
                continue
            html = find_html_node(document, node_id)
            if html is not None:
                return Response(
                    content=sandbox_html(html, run_id=run_id, node_id=node_id),
                    media_type="text/html; charset=utf-8",
                    headers=sandbox_headers(),
                )
        raise HTTPException(status_code=404, detail="交互式应用不存在")

    return router
