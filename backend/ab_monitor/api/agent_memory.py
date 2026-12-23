"""Per-user isolated Agent cross-session memory self-service API router."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from ..agents.memory import CATEGORY_LABELS, MAX_USER_MEMORIES, MAX_USER_MEMORY_CONTENT_CHARS
from ..services.agent import AgentService


def _require_owner_id(user: dict[str, Any]) -> str:
    uid = str(user.get("id") or "").strip()
    if not uid:
        raise HTTPException(status_code=401, detail="需要登录后才能管理个人跨会话记忆")
    return uid


def build_agent_memory_router(
    agent_service: Callable[..., AgentService],
    agent_permission: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/agent/user-memory")

    @router.get("")
    async def list_user_memories(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> dict[str, Any]:
        uid = _require_owner_id(user)
        entries = await asyncio.to_thread(service.user_memory.list_memories, uid)
        return {
            "ok": True,
            "entries": entries,
            "limit": MAX_USER_MEMORIES,
            "max_content_chars": MAX_USER_MEMORY_CONTENT_CHARS,
            "categories": CATEGORY_LABELS,
        }

    @router.post("")
    async def create_user_memory(
        payload: dict[str, Any] = Body(...),
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> dict[str, Any]:
        uid = _require_owner_id(user)
        content = str(payload.get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="记忆内容不能为空")
        category = str(payload.get("category") or "preference")
        pinned = bool(payload.get("pinned", False))
        saved = await asyncio.to_thread(
            service.user_memory.save_memory,
            uid,
            content,
            category=category,
            pinned=pinned,
        )
        if not saved:
            raise HTTPException(status_code=400, detail="记忆未保存，请检查内容是否有效或置顶数量是否已达上限")
        entries = await asyncio.to_thread(service.user_memory.list_memories, uid)
        return {
            "ok": True,
            "entry": saved,
            "entries": entries,
            "limit": MAX_USER_MEMORIES,
            "max_content_chars": MAX_USER_MEMORY_CONTENT_CHARS,
            "categories": CATEGORY_LABELS,
        }

    @router.delete("/{memory_id}")
    async def delete_user_memory(
        memory_id: str,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> dict[str, Any]:
        uid = _require_owner_id(user)
        removed = await asyncio.to_thread(service.user_memory.delete_memory, uid, memory_id=memory_id)
        if not removed:
            raise HTTPException(status_code=404, detail="记忆条目不存在")
        entries = await asyncio.to_thread(service.user_memory.list_memories, uid)
        return {
            "ok": True,
            "removed": removed,
            "entries": entries,
            "limit": MAX_USER_MEMORIES,
            "max_content_chars": MAX_USER_MEMORY_CONTENT_CHARS,
            "categories": CATEGORY_LABELS,
        }

    @router.delete("")
    async def clear_user_memories(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(agent_permission),
    ) -> dict[str, Any]:
        uid = _require_owner_id(user)
        await asyncio.to_thread(service.user_memory.clear_memories, uid)
        return {
            "ok": True,
            "entries": [],
            "limit": MAX_USER_MEMORIES,
            "max_content_chars": MAX_USER_MEMORY_CONTENT_CHARS,
            "categories": CATEGORY_LABELS,
        }

    return router
