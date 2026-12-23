"""FastAPI routes for acoustic OP/ED/insert-song scanning and on-demand NCM-AFP recognition."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException

from ..capabilities.web import WebRuntime


def _service(rt: WebRuntime) -> Any:
    service = getattr(rt, "acoustic", None)
    if service is None:
        raise HTTPException(status_code=503, detail="声学识别服务不可用")
    return service


def build_acoustic_router(
    runtime: Callable[..., WebRuntime],
    watch_access: Callable[..., Any],
    manage_settings: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/acoustic")

    @router.get("/capabilities")
    def acoustic_capabilities(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        """向所有有观看权限的账号只读返回管理员是否开启声学/识曲功能(用于控制个性化设置显示)。"""
        del user
        settings = _service(rt).get_settings()
        return {
            "ok": True,
            "enabled": bool(settings.get("enabled", False)),
            "song_recognize_enabled": bool(settings.get("song_recognize_enabled", False)),
            "effective_song_recognize": bool(settings.get("effective_song_recognize", False)),
        }

    @router.get("/status")
    def acoustic_status(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(manage_settings),
    ) -> dict[str, Any]:
        del user
        return cast(dict[str, Any], _service(rt).status_payload())

    @router.patch("/settings")
    def update_acoustic_settings(
        body: dict[str, Any],
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(manage_settings),
    ) -> dict[str, Any]:
        del user
        payload = body if isinstance(body, dict) else {}
        enabled = payload.get("enabled")
        song_enabled = payload.get("song_recognize_enabled")
        return cast(
            dict[str, Any],
            _service(rt).update_settings(
                enabled=None if enabled is None else bool(enabled),
                song_recognize_enabled=None if song_enabled is None else bool(song_enabled),
            ),
        )

    @router.post("/scan")
    def trigger_acoustic_scan(
        body: dict[str, Any] | None = None,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(manage_settings),
    ) -> dict[str, Any]:
        del user
        raw_bid = (body or {}).get("bangumi_id") if isinstance(body, dict) else None
        bid: int | None = None
        if raw_bid is not None:
            try:
                bid = int(raw_bid)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="bangumi_id 无效") from exc
        try:
            return cast(dict[str, Any], _service(rt).request_scan(bangumi_id=bid))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/episode")
    def acoustic_episode(
        bangumi_id: int,
        episode: float = 0,
        file: int = 0,
        episode_kind: str = "tv",
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        del user
        if episode_kind not in {"tv", "sp"}:
            raise HTTPException(status_code=422, detail="episode_kind 只支持 tv 或 sp")
        try:
            return cast(
                dict[str, Any],
                _service(rt).episode_payload(bangumi_id, episode, file, episode_kind, trigger_if_needed=False),
            )
        except (TypeError, ValueError, OSError, OverflowError):
            raise HTTPException(status_code=404, detail="无法读取声学识曲状态") from None

    @router.post("/recognize")
    def trigger_episode_recognize(
        body: dict[str, Any],
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        if str(user.get("role") or "") == "guest":
            raise HTTPException(status_code=403, detail="访客仅可查看已识别结果")
        payload = body if isinstance(body, dict) else {}
        try:
            bangumi_id = int(payload.get("bangumi_id") or 0)
            episode = float(payload.get("episode") or 0.0)
            file_index = int(payload.get("file") or 0)
            episode_kind = str(payload.get("episode_kind") or "tv")
            if bangumi_id <= 0 or episode_kind not in {"tv", "sp"}:
                raise ValueError("invalid episode coordinates")
            return cast(
                dict[str, Any],
                _service(rt).episode_payload(
                    bangumi_id, episode, file_index, episode_kind, trigger_if_needed=True
                ),
            )
        except (TypeError, ValueError, OSError, OverflowError):
            raise HTTPException(status_code=422, detail="请求参数无效") from None

    return router
