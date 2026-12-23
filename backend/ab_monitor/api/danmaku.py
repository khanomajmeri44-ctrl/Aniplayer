"""Danmaku selection, manual matching, administration and font listing."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ..capabilities.web import WebRuntime
from ..danmaku_timing import danmaku_trace
from ..domain.schemas import DanmakuMatchRequest, DanmakuRefreshRequest
from ..services.danmaku import DanmakuService
from ..services.rate_limit import SlidingWindowLimiter


def build_danmaku_router(
    runtime: Callable[..., WebRuntime], danmaku_service: Callable[..., DanmakuService],
    watch_access: Callable[..., Any], manage_settings: Callable[..., Any], limiter: SlidingWindowLimiter,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/danmaku")
    async def danmaku(
        request: Request,
        bangumi_id: int,
        episode: float,
        file: int = 0,
        kind: Literal["tv", "sp"] = "tv",
        service: DanmakuService = Depends(danmaku_service),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        rate_key = request.client.host if user.get("role") == "guest" and request.client else str(user.get("id") or "")
        allowed, retry_after = limiter.check(f"danmaku:{rate_key}", 60, 60)
        if not allowed:
            raise HTTPException(status_code=429, detail=f"请求过于频繁，请在 {retry_after} 秒后重试")
        background = request.query_params.get("background") == "1"
        try:
            with danmaku_trace(
                getattr(request.state, "request_id", ""), trusted=not bool(request.headers.get("X-Request-ID"))
            ):
                return await service.get(str(user.get("id") or ""), bangumi_id, episode, file,
                                         episode_kind=kind, background=background)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="视频文件不存在") from exc

    @router.get("/api/v1/danmaku/fonts")
    async def danmaku_fonts(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(watch_access),
    ) -> JSONResponse:
        del user
        fonts: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in rt.web_playback.fonts():
            font_id = str(raw.get("id") or "").strip().lower()
            family = "".join(
                character for character in str(raw.get("family") or raw.get("name") or "")
                if character >= " " and character not in {";", "{", "}"}
            ).strip()[:120]
            url = str(raw.get("url") or "").strip()
            source = str(raw.get("source") or "")
            if (
                not family
                or font_id in seen
                or not re.fullmatch(r"[a-f0-9]{16,24}", font_id)
                or source not in {"uploaded", "system"}
                or not (
                    url.startswith("/static/fonts/")
                    or url.startswith("/api/subtitle-fonts/system?id=")
                )
            ):
                continue
            seen.add(font_id)
            fonts.append(
                {
                    "id": font_id,
                    "family": family,
                    "name": str(raw.get("name") or family)[:160],
                    "format": str(raw.get("format") or "")[:12],
                    "source": source,
                    "url": url,
                }
            )
        return JSONResponse(
            {"ok": True, "fonts": fonts[:600]},
            headers={"Cache-Control": "private, max-age=300, stale-while-revalidate=3600"},
        )

    @router.post("/api/v1/danmaku/match")
    async def choose_danmaku_match(
        body: DanmakuMatchRequest,
        service: DanmakuService = Depends(danmaku_service),
        user: dict[str, Any] = Depends(watch_access),
    ) -> dict[str, Any]:
        try:
            return await service.choose_match(
                str(user.get("id") or ""), body.bangumi_id, body.episode, body.file, body.episode_id,
                episode_kind=body.episode_kind,
            )
        except FileNotFoundError as exc:
            # Fixed copy: the raw message can embed absolute server paths when
            # the media file disappears between the check and the read.
            raise HTTPException(status_code=404, detail="视频文件不存在") from exc

    @router.post("/api/v1/danmaku/refresh")
    async def refresh_danmaku(
        body: DanmakuRefreshRequest,
        service: DanmakuService = Depends(danmaku_service),
        user: dict[str, Any] = Depends(manage_settings),
    ) -> dict[str, Any]:
        try:
            return await service.get(
                str(user.get("id") or ""), body.bangumi_id, body.episode, body.file, episode_kind=body.episode_kind, force=True
            )
        except FileNotFoundError as exc:
            # Fixed copy: the raw message can embed absolute server paths when
            # the media file disappears between the check and the read.
            raise HTTPException(status_code=404, detail="视频文件不存在") from exc

    @router.post("/api/settings/test-danmaku")
    async def test_danmaku(
        service: DanmakuService = Depends(danmaku_service),
        user: dict[str, Any] = Depends(manage_settings),
    ) -> dict[str, Any]:
        del user
        return await service.test()

    return router
