"""Await durable HTTP audit records without occupying the ASGI event loop."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from anyio import CancelScope, CapacityLimiter, to_thread
from fastapi import APIRouter, Depends, Request

from ..capabilities.web import WebRuntime

LOG = logging.getLogger("uvicorn.error.aniplayer.audit")


async def _offload(request: Request, write: Callable[[], None]) -> None:
    # SQLite permits only one writer. Keep pending audit requests off the
    # general dependency pool while waiting for that writer, even on disconnect.
    state = request.app.state
    limiter = getattr(state, "audit_writes", None)
    if limiter is None:
        limiter = state.audit_writes = CapacityLimiter(1)
    with CancelScope(shield=True):
        await to_thread.run_sync(write, limiter=limiter)


async def write_audit(
    request: Request,
    rt: WebRuntime,
    request_id: str,
    actor_id: str | None,
    action: str,
    resource: str,
    details: dict[str, Any],
) -> None:
    """Explicit domain events keep each caller's own failure policy."""
    await _offload(request, lambda: rt.repository.record_audit(request_id, actor_id, action, resource, details))


async def audit_http_request(
    request: Request,
    request_id: str,
    status: int,
    actor_for: Callable[[WebRuntime, Request], dict[str, Any] | None],
) -> None:
    method = request.method
    path = request.url.path
    if method in {"GET", "HEAD", "OPTIONS"} or path.endswith("/chunks"):
        return
    rt = getattr(request.app.state, "runtime", None)
    if rt is None:
        return

    def write() -> None:
        actor = actor_for(rt, request)
        rt.repository.record_audit(
            request_id, str(actor.get("id") or "") if actor else None,
            f"http.{method.lower()}", path, {"status": status},
        )

    try:
        await _offload(request, write)
    except Exception as exc:
        # SQL errors can include the bound parameters. Keep the original
        # response intact and log only the correlation ID and exception type.
        LOG.error("audit write failed request_id=%s type=%s", request_id, type(exc).__name__)


def build_audit_router(runtime: Callable[..., WebRuntime], diagnostics_viewer: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/audit")
    def audit_events(
        limit: int = 100,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(diagnostics_viewer),
    ) -> dict[str, Any]:
        del user
        return {"ok": True, "events": rt.repository.audit_events(limit)}

    return router
