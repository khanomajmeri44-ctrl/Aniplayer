"""Native manual RSS subscription route (separate `subscription.rss` gate)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException

from ..capabilities.web import WebRuntime
from ..domain.schemas import ManualRssRequest, ManualRssUpdateRequest
from ..services.rate_limit import SlidingWindowLimiter
from ..subscriptions.manual_rss import (
    delete_manual_rss,
    manual_rss_subscriptions,
    update_manual_rss,
)
from .preferences import public_preferences

LOG = logging.getLogger("uvicorn.error.manual_rss")


def build_manual_rss_router(
    runtime: Callable[..., WebRuntime],
    subscription_rss: Callable[..., Any],
    limiter: SlidingWindowLimiter,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/subscriptions")

    def store(rt: WebRuntime) -> Any:
        value = getattr(rt, "subscription_store", None)
        if value is None:
            raise HTTPException(status_code=503, detail="订阅存储不可用")
        return value

    def refresh_catalog(rt: WebRuntime) -> None:
        service = getattr(rt, "subscription_service", None)
        refresh = getattr(service, "refresh", None)
        if not callable(refresh):
            return
        try:
            refresh(force_refresh=False)
        except Exception as exc:
            LOG.warning("manual rss catalog refresh failed: %s", type(exc).__name__)

    def check_rate(user: dict[str, Any], scope: str, limit: int) -> None:
        allowed, retry_after = limiter.check(f"{scope}:{user.get('id')}", limit, 60)
        if not allowed:
            raise HTTPException(status_code=429, detail=f"请求过于频繁，请在 {retry_after} 秒后重试")

    @router.get("/manual-rss")
    def list_manual_rss(
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(subscription_rss),
    ) -> dict[str, Any]:
        items = manual_rss_subscriptions(store(rt))
        return {"ok": True, "items": items, "count": len(items)}

    @router.patch("/manual-rss/{rss_id}")
    def update_manual_rss_route(
        rss_id: int,
        body: ManualRssUpdateRequest,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(subscription_rss),
    ) -> dict[str, Any]:
        check_rate(user, "manual-rss-manage", 30)
        try:
            item = update_manual_rss(store(rt), rss_id, body.model_dump(exclude_unset=True))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            LOG.warning("manual rss update failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="更新手动 RSS 订阅失败") from None
        refresh_catalog(rt)
        return {"ok": True, "item": item}

    @router.delete("/manual-rss/{rss_id}")
    def delete_manual_rss_route(
        rss_id: int,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(subscription_rss),
    ) -> dict[str, Any]:
        check_rate(user, "manual-rss-manage", 30)
        try:
            payload = delete_manual_rss(store(rt), rss_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            LOG.warning("manual rss delete failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="取消手动 RSS 订阅失败") from None
        refresh_catalog(rt)
        return payload

    @router.post("/manual-rss")
    def manual_rss(
        body: ManualRssRequest,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(subscription_rss),
    ) -> dict[str, Any]:
        check_rate(user, "manual-rss", 10)
        service = getattr(rt, "subscription_service", None)
        if service is None:
            raise HTTPException(status_code=503, detail="订阅服务不可用")
        try:
            payload = cast(dict[str, Any], service.subscribe_manual_rss_payload(body.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except Exception as exc:
            # Never log the user-supplied URL (it may carry a private token).
            LOG.warning("manual rss failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=502, detail="RSS 读取或订阅失败，请检查地址、网络或代理设置"
            ) from None
        habit = payload.get("manual_rss")
        if payload.get("ok") and isinstance(habit, dict):
            try:
                stored = rt.repository.patch_preferences(
                    str(user.get("id") or ""), {"manual_rss": habit}
                )
                payload["preferences"] = public_preferences(stored)
            except Exception as exc:
                LOG.warning("manual rss preference save failed: %s", type(exc).__name__)
        return payload

    return router
