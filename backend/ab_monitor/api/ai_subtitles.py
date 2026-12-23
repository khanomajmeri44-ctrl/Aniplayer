"""AI 自动字幕原生路由(播放器状态/提交/重试 + 管理员测试/用量)。

- 生成入口: permission("subtitle.ai_generate") 独立权限节点, 管理员默认放行。
- 管理入口(测试连接/用量): settings.manage; ASR 配置本身仍走 /api/settings。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException

from ..aisubs.service import SubmissionRejected
from ..capabilities.web import WebRuntime
from ..jobs.contracts import JobActor


def _actor(rt: WebRuntime, user: dict[str, Any]) -> JobActor:
    return JobActor.from_user(user, auth=rt.web_auth)


def _service(rt: WebRuntime) -> Any:
    service = getattr(rt, "ai_subtitles", None)
    if service is None:
        raise HTTPException(status_code=503, detail="AI 字幕服务不可用")
    return service


def build_ai_subtitle_router(runtime: Callable[..., WebRuntime], generate: Callable[..., Any],
                             settings_manager: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/aisubs")

    @router.get("/status")
    def status(bangumi_id: int, episode: float = 0, file: int = 0, episode_kind: str = "tv",
               rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            if episode_kind not in {"tv", "sp"}:
                raise ValueError("episode_kind 只支持 tv 或 sp")
            return cast(dict[str, Any], _service(rt).status_payload(_actor(rt, user), bangumi_id, episode, file, episode_kind))
        except (ValueError, FileNotFoundError, OSError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

    @router.post("/submit")
    def submit(body: dict[str, Any], rt: WebRuntime = Depends(runtime),
               user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            return cast(dict[str, Any], _service(rt).submit_payload(_actor(rt, user), body or {}))
        except SubmissionRejected as exc:
            raise HTTPException(status_code=409, detail={"message": str(exc), "code": exc.code, "job": exc.job}) from None
        except (ValueError, FileNotFoundError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.post("/retry")
    def retry(body: dict[str, Any], rt: WebRuntime = Depends(runtime),
              user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            return cast(dict[str, Any], _service(rt).retry_payload(_actor(rt, user), str((body or {}).get("job_id") or "")))
        except SubmissionRejected as exc:
            raise HTTPException(status_code=409, detail={"message": str(exc), "code": exc.code, "job": exc.job}) from None
        except (ValueError, FileNotFoundError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.post("/test")
    def test(body: dict[str, Any] | None = None, rt: WebRuntime = Depends(runtime),
             _user: dict[str, Any] = Depends(settings_manager)) -> dict[str, Any]:
        return cast(dict[str, Any], _service(rt).test_connection(body or {}))

    @router.get("/usage")
    def usage(rt: WebRuntime = Depends(runtime), _user: dict[str, Any] = Depends(settings_manager)) -> dict[str, Any]:
        return cast(dict[str, Any], _service(rt).usage_payload())

    return router
