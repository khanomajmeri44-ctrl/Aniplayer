"""Strict administrator-only hardware decoding controls and cached status."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..capabilities.web import WebRuntime
from ..playback.hardware_runtime import HardwareRuntime


def build_hardware_router(runtime: Callable[..., WebRuntime], administrator: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix='/api/v1/settings/hardware')

    def service(rt: WebRuntime) -> HardwareRuntime:
        if rt.hardware is None:
            raise HTTPException(status_code=503, detail='硬件解码管理尚未就绪')
        return rt.hardware

    @router.get('')
    def read(rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator)) -> dict[str, Any]:
        return service(rt).public()

    @router.put('')
    def update(patch: dict[str, Any], rt: WebRuntime = Depends(runtime),
               _user: dict[str, Any] = Depends(administrator)) -> dict[str, Any]:
        try:
            return service(rt).update(patch)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None

    @router.post('/refresh')
    def refresh(rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(administrator)) -> dict[str, Any]:
        # Same cached/single-flight/cooldown path as normal reads. An explicit
        # refresh never bypasses failure backoff or waits for native execution.
        return service(rt).public()

    return router
