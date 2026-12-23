"""Administrator-only full-state backup export/import routes.

Everything is admin-gated: an export contains every credential and account
hash, so responses never echo secret values — only file names and row counts.
Blocking crypto/SQLite work runs in a worker thread.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile

from ..capabilities.web import WebRuntime
from .service import BackupService, BackupServiceError
from .vault import MAX_BUNDLE_BYTES, BackupVaultError


def build_backup_router(
    runtime: Callable[..., WebRuntime],
    administrator: Callable[..., dict[str, Any]],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/backup")

    def _service(rt: WebRuntime) -> BackupService:
        return BackupService(
            state_db=rt.config.state_db,
            secrets_dir=rt.config.root_dir / "secrets",
            backups_dir=rt.config.state_db.parent / "backups",
        )

    def _bad_request(exc: Exception) -> HTTPException:
        return HTTPException(status_code=400, detail=str(exc))

    @router.post("/export")
    async def export_backup(request: Request, rt: WebRuntime = Depends(runtime),
                            _user: dict[str, Any] = Depends(administrator)) -> Any:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="请求体必须为有效 JSON") from exc
        if not isinstance(body, dict) or not isinstance(body.get("password"), str):
            raise HTTPException(status_code=422, detail="password 必须为字符串")
        try:
            filename, blob = await asyncio.to_thread(_service(rt).export_bundle, body["password"])
        except BackupServiceError as exc:
            raise _bad_request(exc) from None
        except BackupVaultError as exc:
            raise _bad_request(exc) from None
        return Response(
            content=blob,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def _read_upload(file: UploadFile) -> bytes:
        if file.size is not None and file.size > MAX_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="备份文件过大")
        payload = await file.read(MAX_BUNDLE_BYTES + 1)
        if not payload:
            raise HTTPException(status_code=422, detail="请选择备份文件")
        if len(payload) > MAX_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="备份文件过大")
        return payload

    @router.post("/inspect")
    async def inspect_backup(file: UploadFile = File(...), password: str = Form(...),
                             rt: WebRuntime = Depends(runtime),
                             _user: dict[str, Any] = Depends(administrator)) -> Any:
        blob = await _read_upload(file)
        try:
            summary = await asyncio.to_thread(_service(rt).inspect_bundle, blob, password)
        except BackupVaultError as exc:
            raise _bad_request(exc) from None
        except BackupServiceError as exc:
            raise _bad_request(exc) from None
        return summary

    @router.post("/import")
    async def import_backup(file: UploadFile = File(...), password: str = Form(...),
                            rt: WebRuntime = Depends(runtime),
                            _user: dict[str, Any] = Depends(administrator)) -> Any:
        blob = await _read_upload(file)
        try:
            result = await asyncio.to_thread(_service(rt).import_bundle, blob, password)
        except BackupVaultError as exc:
            raise _bad_request(exc) from None
        except BackupServiceError as exc:
            raise _bad_request(exc) from None
        return result

    return router
