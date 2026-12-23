"""Administrator-authorized native qB queue policy routes."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..capabilities.web import WebRuntime
from ..services.qb_queue_policy import QbQueuePolicyInvalid, QbQueuePolicyUnavailable


def build_qb_queue_policy_router(runtime: Callable[..., WebRuntime], settings_manager: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix='/api/v1/settings/qb')

    @router.get('/queue-policy')
    def read_queue_policy(rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(settings_manager)) -> dict[str, Any]:
        try:
            return rt.qb_queue_policy.read()
        except QbQueuePolicyUnavailable as exc:
            raise HTTPException(status_code=502, detail=exc.detail) from None

    @router.put('/queue-policy')
    def update_queue_policy(patch: dict[str, Any], rt: WebRuntime = Depends(runtime),
                            _user: dict[str, Any] = Depends(settings_manager)) -> dict[str, Any]:
        try:
            return rt.qb_queue_policy.update(patch)
        except QbQueuePolicyInvalid as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except QbQueuePolicyUnavailable as exc:
            raise HTTPException(status_code=502, detail=exc.detail) from None

    return router
