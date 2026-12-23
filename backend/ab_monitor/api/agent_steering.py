"""Mid-run user steering (interjection) API router for active Agent runs."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field

from ..agents.steering import submit_run_interjection
from ..agents.token_meter import balance, set_limit
from ..capabilities.web import WebRuntime


class TokenBudget(BaseModel):
    daily_limit: int | None = Field(..., strict=True, ge=0, le=9_007_199_254_740_991)


def build_agent_steering_router(
    runtime: Callable[..., WebRuntime],
    agent_permission: Callable[..., Any],
    manage_permission: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/agent")

    @router.get("/tokens")
    def my_budget(rt: WebRuntime = Depends(runtime),
                  user: dict[str, Any] = Depends(agent_permission)) -> dict[str, Any]:
        return balance(rt.repository, str(user["id"]))

    @router.get("/tokens/{owner}", dependencies=[Depends(manage_permission)])
    def user_budget(owner: str, rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        return balance(rt.repository, owner)

    @router.put("/tokens/{owner}", dependencies=[Depends(manage_permission)])
    def edit_budget(owner: str, body: TokenBudget, rt: WebRuntime = Depends(runtime)) -> dict[str, Any]:
        set_limit(rt.repository, owner, body.daily_limit)
        return balance(rt.repository, owner)

    @router.post("/runs/{run_id}/interject")
    async def interject_agent_run(
        run_id: str,
        payload: dict[str, Any] = Body(...),
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> dict[str, Any]:
        owner_id = str(user.get("id") or "")
        content = str(payload.get("content") or "")
        outcome = await asyncio.to_thread(
            submit_run_interjection,
            rt.repository,
            run_id=run_id,
            owner_id=owner_id,
            content=content,
        )
        if not outcome.get("ok"):
            raise HTTPException(
                status_code=int(outcome.get("status_code") or 400),
                detail=str(outcome.get("error") or "插话失败"),
            )
        return {"ok": True, "message": outcome["message"], "run": outcome["run"]}

    return router
