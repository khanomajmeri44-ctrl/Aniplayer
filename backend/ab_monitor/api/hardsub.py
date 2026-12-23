"""画面文字翻译路由(播放器状态/提交/重试)。

- 入口: permission("subtitle.hardsub_generate") 独立权限节点, 管理员默认放行;
  链式派生(AI 字幕完成后自动)不走路由, 由 worker 侧提交。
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
    service = getattr(rt, "hardsub", None)
    if service is None:
        raise HTTPException(status_code=503, detail="画面文字翻译服务不可用")
    return service


def build_hardsub_router(runtime: Callable[..., WebRuntime], generate: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/hardsub")

    @router.get("/status")
    def status(bangumi_id: int, episode: float = 0, file: int = 0, episode_kind: str = "tv",
               rt: WebRuntime = Depends(runtime), user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            if episode_kind not in {"tv", "sp"}:
                raise ValueError("episode_kind 只支持 tv 或 sp")
            return cast(dict[str, Any], _service(rt).status_payload(_actor(rt, user), bangumi_id, episode, file, episode_kind))
        except (TypeError, ValueError, OSError, OverflowError):
            raise HTTPException(status_code=404, detail="无法读取画面翻译状态") from None

    @router.post("/submit")
    def submit(body: dict[str, Any], rt: WebRuntime = Depends(runtime),
               user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            return cast(dict[str, Any], _service(rt).submit_payload(_actor(rt, user), body or {}))
        except SubmissionRejected as exc:
            raise HTTPException(status_code=409, detail={"message": str(exc), "code": exc.code, "job": exc.job}) from None
        except (TypeError, ValueError, OSError, OverflowError):
            raise HTTPException(status_code=422, detail="请求参数无效或原片不可用") from None

    @router.post("/retry")
    def retry(body: dict[str, Any], rt: WebRuntime = Depends(runtime),
              user: dict[str, Any] = Depends(generate)) -> dict[str, Any]:
        try:
            return cast(dict[str, Any], _service(rt).retry_payload(_actor(rt, user), str((body or {}).get("job_id") or "")))
        except SubmissionRejected as exc:
            raise HTTPException(status_code=409, detail={"message": str(exc), "code": exc.code, "job": exc.job}) from None
        except (TypeError, ValueError, OSError, OverflowError):
            raise HTTPException(status_code=422, detail="请求参数无效或原片不可用") from None

    return router
