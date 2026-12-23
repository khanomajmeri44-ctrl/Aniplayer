"""Project the client contract explicitly from the wider per-account storage record."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from ..capabilities.web import WebRuntime
from ..domain.schemas import PreferencePatch
from ..i18n import t as ui_t
from ..identity.policy import CLIENT_TRANSCODE_PERMISSION

# The repository also stores third-party sessions and other private state.
# Only declared client settings and existing read-only fields may leave here.
_PUBLIC_FIELDS = (frozenset(PreferencePatch.model_fields) - {"expected_user_id"}) | {
    "watch_progress", "danmaku_matches", "daily_traffic_limit_gb", "daily_traffic_date", "daily_traffic_used_bytes",
}


def public_preferences(value: dict[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key in _PUBLIC_FIELDS}


def build_preferences_router(
    runtime: Callable[..., WebRuntime], current_user: Callable[..., Any], permission: Callable[[str], Any],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/preferences")
    async def get_preferences(
        rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(current_user)
    ) -> dict[str, Any]:
        if user.get("role") == "guest":
            return {"ok": True, "preferences": {}}
        return {"ok": True, "preferences": public_preferences(rt.repository.get_preferences(str(user.get("id") or "")))}

    @router.patch("/api/v1/preferences")
    async def patch_preferences(
        patch: PreferencePatch,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(current_user),
    ) -> Response:
        payload = patch.model_dump(exclude_none=True)
        # B1 跨标签页换号防线:请求携带 expected_user_id,写入前与已认证账号
        # 比对;不匹配拒绝写入(浏览器 Cookie 已是另一个账号时,旧标签页
        # 排队的语言偏好不得写进新账号)。同账号跨标签页沿用最后到达生效。
        expected_user_id = str(payload.pop("expected_user_id", "") or "")
        if expected_user_id and expected_user_id != str(user.get("id") or ""):
            message = ui_t("preferences.account_mismatch")
            return JSONResponse(
                {
                    "ok": False,
                    "error": "invalid_request",
                    "message": message,
                    "detail": message,
                    "code": "preferences.account_mismatch",
                    "params": {},
                    "request_id": getattr(request.state, "request_id", ""),
                },
                status_code=409,
            )
        if "player_client_transcode" in payload:
            permission(CLIENT_TRANSCODE_PERMISSION)(rt=rt, user=user)
        value = rt.repository.patch_preferences(str(user.get("id") or ""), payload)
        return JSONResponse({"ok": True, "preferences": public_preferences(value)})

    return router
