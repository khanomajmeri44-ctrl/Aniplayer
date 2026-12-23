from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from ..capabilities.web import WebRuntime
from ..domain.schemas import DanmuPlayMatchRequest, DanmuPlaySendRequest
from ..integrations.dandanplay import DandanplayError
from ..services.danmaku import DanmakuService


def build_danmu_account_router(
    runtime: Callable[..., WebRuntime],
    danmaku_service: Callable[..., DanmakuService],
    watch_access: Callable[..., dict[str, Any]],
    personal_access: Callable[..., dict[str, Any]],
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/danmaku/danmu/match")
    async def danmu_play_match(
        body: DanmuPlayMatchRequest,
        service: DanmakuService = Depends(danmaku_service),
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        """Prefer the actual file and viewer selection. Older callers only provide a TV title."""
        missing = "无法唯一确认该集，请先在播放器选择匹配的弹幕"
        if body.bangumi_id is not None:
            if body.file is None:
                raise HTTPException(status_code=422, detail="请提供当前播放文件")
            try:
                target = await service.send_episode_id(
                    str(user["id"]), body.bangumi_id, body.episode, body.file, body.episode_kind,
                )
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail="视频文件不存在") from exc
            except DandanplayError as exc:
                raise HTTPException(status_code=502, detail="弹弹play匹配服务暂时不可用") from exc
            if not target:
                raise HTTPException(status_code=404, detail=missing)
            return {"ok": True, "episodeId": target, "cached": False}
        if not body.title or not body.title.strip() or body.episode_kind != "tv" or body.file is not None:
            raise HTTPException(status_code=422, detail="请提供完整剧集信息")
        # A different namespace leaves old rounded and first-result mappings unused.
        number = str(body.episode).removesuffix(".0")
        cache_key = f"exact-tv-v1:{body.title}:{number}"
        cached = rt.repository.get_cache_entry("danmu_play", cache_key)
        if cached and float(cached.get("expires_at") or 0) > time.time():
            cached_value = cached.get("value")
            if isinstance(cached_value, dict) and cached_value.get("episodeId"):
                return {"ok": True, "episodeId": int(cached_value["episodeId"]), "cached": True}
        try:
            payload = await service.client().search_episodes(body.title, number)
        except DandanplayError as exc:
            raise HTTPException(status_code=502, detail="弹弹play匹配服务暂时不可用") from exc
        candidate = DanmakuService.exact_episode(DanmakuService.search_rows(payload), [body.title], body.episode)
        if not candidate:
            raise HTTPException(status_code=404, detail=missing)
        episode_id = int(candidate["episode_id"])
        rt.repository.set_cache(
            "danmu_play", cache_key, {"episodeId": episode_id},
            expires_at=time.time() + 30 * 24 * 3600,
        )
        return {"ok": True, "episodeId": episode_id, "cached": False}

    @router.get("/api/v1/danmaku/danmu/status")
    def status(
        rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        return {"ok": True, "logged_in": user.get("role") != "guest" and bool(rt.repository.get_danmu_token(user["id"]))}

    @router.put("/api/v1/danmaku/danmu/account")
    async def bind(
        request: Request, rt: WebRuntime = Depends(runtime),
        service: DanmakuService = Depends(danmaku_service), user: dict[str, Any] = Depends(personal_access),
    ) -> dict[str, Any]:
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(status_code=422, detail="请提供有效的个人 API Token") from None
        value = payload.get("token") if isinstance(payload, dict) else None
        token = value.strip() if isinstance(value, str) else ""
        if not token or len(token) > 4096 or not token.isascii() or not token.isprintable() or " " in token:
            raise HTTPException(status_code=422, detail="请提供有效的个人 API Token")
        try:
            renewed = await service.client().renew_user_token(token)
        except DandanplayError as exc:
            if exc.auth_error:
                raise HTTPException(status_code=422, detail="个人 API Token 无效或已过期，请从弹弹play重新获取") from None
            raise HTTPException(status_code=502, detail="弹弹play暂时无法验证账号，请稍后重试") from None
        try:
            saved = rt.repository.set_danmu_token(user["id"], renewed)
        except SQLAlchemyError:
            raise HTTPException(status_code=503, detail="暂时无法保存弹弹play账号，请稍后重试") from None
        if not saved:
            raise HTTPException(status_code=403, detail="当前账户不可用")
        return {"ok": True, "logged_in": True}

    @router.delete("/api/v1/danmaku/danmu/account")
    def unbind(
        rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(personal_access),
    ) -> dict[str, Any]:
        rt.repository.clear_danmu_token(user["id"])
        return {"ok": True, "logged_in": False}

    @router.post("/api/v1/danmaku/danmu/send")
    async def send(
        body: DanmuPlaySendRequest, rt: WebRuntime = Depends(runtime),
        service: DanmakuService = Depends(danmaku_service), user: dict[str, Any] = Depends(personal_access),
    ) -> dict[str, Any]:
        token = rt.repository.get_danmu_token(user["id"])
        if not token:
            raise HTTPException(status_code=409, detail="请先登录个人弹弹play账号")
        try:
            await service.client().post_comment(
                body.episode_id, token, {"p": body.position, "v": body.mode, "c": body.color, "m": body.text},
            )
        except DandanplayError as exc:
            if exc.auth_error:
                try:
                    rt.repository.clear_danmu_token(user["id"], expected=token)
                except SQLAlchemyError:
                    raise HTTPException(status_code=503, detail="暂时无法更新弹弹play登录状态") from None
                raise HTTPException(status_code=409, detail="弹弹play登录已失效，请重新连接账号") from None
            raise HTTPException(status_code=502, detail="弹弹play暂时无法发送弹幕，请稍后重试") from None
        return {"ok": True, "sent": True}

    return router
