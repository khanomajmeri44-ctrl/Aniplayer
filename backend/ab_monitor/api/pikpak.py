"""PikPak account and rescue status routes."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..domain.pikpak_failures import reason_code
from ..domain.schemas import PikPakBind
from ..i18n import t
from ..services.agent import AgentService
from ..services.pikpak import PikPakError
from ..services.pikpak_retry import RetryRejected


class RescueRetry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retry_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class PikPakRequestError(ValueError):
    def __init__(self, error: PikPakError):
        self.code = "pikpak.reason." + reason_code(error)
        super().__init__(t(self.code))


def build_pikpak_router(
    agent_service: Callable[..., AgentService], permission: Callable[[str], Any],
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/pikpak/bind")
    # Sync endpoint on purpose: bind performs blocking proxied HTTP calls.
    def pikpak_bind(
        body: PikPakBind,
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        try:
            result = service.pikpak.bind(body.username, body.password, refresh_token=body.refresh_token)
        except PikPakError as exc:
            raise PikPakRequestError(exc) from None
        return result

    @router.post("/api/v1/pikpak/unbind")
    def pikpak_unbind(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        return service.pikpak.unbind()

    @router.post("/api/v1/pikpak/test")
    # Sync endpoint: test performs a blocking authenticated about call.
    def pikpak_test(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        try:
            return service.pikpak.test()
        except PikPakError as exc:
            raise PikPakRequestError(exc) from None

    @router.get("/api/v1/pikpak/status")
    def pikpak_status(
        service: AgentService = Depends(agent_service),
        user: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, Any]:
        return service.pikpak.status_summary()

    @router.get("/api/v1/pikpak/rescue-tasks")
    def pikpak_rescue_tasks(
        service: AgentService = Depends(agent_service),
        _user: dict[str, Any] = Depends(permission("monitor.view")),
    ) -> dict[str, Any]:
        """任务页 PikPak 救种进度; 只返回安全字段, 不含磁力/路径/原始错误。"""
        return service.pikpak.rescue_tasks()

    @router.post("/api/v1/pikpak/rescue-tasks/retry", status_code=202)
    def pikpak_retry(
        body: RescueRetry,
        service: AgentService = Depends(agent_service),
        _viewer: dict[str, Any] = Depends(permission("monitor.view")),
        _manager: dict[str, Any] = Depends(permission("settings.manage")),
    ) -> dict[str, bool]:
        try:
            service.pikpak.request_retry(body.retry_id)
        except RetryRejected as exc:
            code = str(exc)
            raise HTTPException(409, detail={"code": code, "message": t(code)}) from None
        return {"ok": True, "queued": True}

    return router
