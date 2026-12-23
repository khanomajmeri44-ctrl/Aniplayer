"""Per-user progress routes and synchronization of accepted regular episodes."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request

from ..capabilities.web import WebRuntime
from ..domain.schemas import WatchProgressUpdate
from ..domain.watch_progress import watch_progress_completed
from ..services.bgm_progress_sync import BgmProgressSync

LOG = logging.getLogger("uvicorn.error.watch_progress")


def _media_key(bangumi_id: int, episode: float, file: int, kind: str) -> str:
    return f"{bangumi_id}:{episode:g}:{file}" + ("::sp" if kind == "sp" else "")


def _with_kind(key: str, item: Any) -> Any:
    # Previous versions only persisted the SP discriminator in the map key.
    if key.endswith("::sp") and isinstance(item, dict):
        return {**item, "episode_kind": "sp"}
    return item


def build_watch_progress_router(
    runtime: Callable[..., WebRuntime], current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/watch-progress")
    async def watch_progress(
        rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)
    ) -> dict[str, Any]:
        preferences = rt.repository.get_preferences(str(user.get("id") or ""))
        items = preferences.get("watch_progress") or {}
        return {"ok": True, "items": {key: _with_kind(key, value) for key, value in items.items()}}

    @router.get("/api/v1/watch-progress/item")
    async def watch_progress_item(
        bangumi_id: int,
        episode: float,
        file: int = 0,
        kind: Literal["tv", "sp"] = "tv",
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        """Single-episode progress lookup for the first-play critical path."""
        preferences = rt.repository.get_preferences(str(user.get("id") or ""))
        key = _media_key(bangumi_id, episode, file, kind)
        item = (preferences.get("watch_progress") or {}).get(key)
        return {"ok": True, "key": key, "item": _with_kind(key, item)}

    @router.put("/api/v1/watch-progress")
    async def save_watch_progress(
        body: WatchProgressUpdate,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        # SP 与正片共用集号: kind 后缀隔离进度, 避免看特典覆盖同号正片的续播点。
        key = _media_key(body.bangumi_id, body.episode, body.file, body.episode_kind)
        completed = watch_progress_completed(body.position, body.duration)
        item = {
            "bangumi_id": body.bangumi_id,
            "episode": body.episode,
            "file": body.file,
            "position": min(body.position, body.duration) if body.duration else body.position,
            "duration": body.duration,
            "completed": completed,
            "updated_at": time.time(),
        }
        revision = min(float(body.revision), item["updated_at"] * 1000) if body.revision is not None else None
        saved, conflict = rt.repository.update_watch_progress(user_id, key, item, revision_ms=revision)
        # 访客没有 Bangumi 绑定, 其余用户≥85%时后台同步到 bangumi。
        if not conflict and body.episode_kind == "tv" and user.get("role") != "guest":
            try:
                sync = getattr(request.app.state, "bgm_progress_sync", None)
                if sync is None:
                    sync = request.app.state.bgm_progress_sync = BgmProgressSync(rt)
                sync.maybe_sync(user_id, body.bangumi_id, body.episode, saved["position"], saved["duration"])
            except Exception:
                LOG.debug("bgm progress sync trigger failed", exc_info=True)
        return {"ok": True, "item": _with_kind(key, saved), "conflict": "stale-revision" if conflict else None}

    return router
