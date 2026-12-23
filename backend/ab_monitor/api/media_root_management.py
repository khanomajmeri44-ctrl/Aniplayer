"""Configuration and lifecycle of local and managed SMB media roots."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ..capabilities.web import WebRuntime
from ..domain.schemas import (
    MediaRootCreate,
    MediaRootPatch,
    MediaRootSmbCreate,
    SmbCredentialsUpdate,
    SmbShareListRequest,
)
from ..persistence.locks import ProcessFileRLock
from ..rules.smb_locations import SmbShareConflict
from ..services.smb_mounts import SmbMountManager, list_shares


@contextmanager
def _root_change(runtime: WebRuntime) -> Iterator[None]:
    # Keep root IDs and credentials stable across web processes. The SQLite
    # write transaction stays short while the mount helper executes.
    with ExitStack() as stack:
        try:
            stack.enter_context(ProcessFileRLock(runtime.repository.path.parent / ".media-root-management.lock", blocking=False))
        except TimeoutError as exc:
            raise HTTPException(status_code=409, detail="另一个媒体目录配置操作正在进行，请稍后重试") from exc
        yield


def build_media_root_management_router(runtime: Callable[..., WebRuntime], media_manager: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/media-roots/{root_id:int}/validate")
    def validate_media_root(
        root_id: int,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, bool]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        try:
            return rt.media_library.validate_root(root_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="媒体目录不存在") from exc

    @router.get("/api/v1/media-roots")
    def media_roots(
        request: Request,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        if rt.media_library is None:
            raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
        smb: SmbMountManager = request.app.state.smb
        items = rt.media_library.repository.list_roots(include_paths=True)
        statuses = smb.statuses([row for row in items if row.get("mount_type") == "smb"])
        for row in items:
            if row["id"] in statuses:
                row["smb_status"] = statuses[row["id"]]
        return {"ok": True, "items": items}

    @router.post("/api/v1/media-roots")
    def create_media_root(
        body: MediaRootCreate,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            if rt.media_library is None:
                raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
            values = rt.media_library.validate_root_values(body.model_dump())
            try:
                root = rt.media_library.repository.create_root(values)
            except Exception as exc:
                if "UNIQUE constraint" in str(exc):
                    raise HTTPException(status_code=409, detail="该媒体目录已经存在") from exc
                raise
            if root["is_primary"]:
                rt.media_library.apply_primary_to_runtime()
            job = rt.media_library.enqueue_scan([int(root["id"])], full=False, owner=user) if root["enabled"] else None
            return {"ok": True, "item": root, "job": job}

    def smb_manager(request: Request) -> SmbMountManager:
        manager: SmbMountManager = request.app.state.smb
        return manager

    @router.post("/api/v1/media-roots/smb/shares")
    async def list_smb_shares(
        body: SmbShareListRequest,
        _user: dict[str, Any] = Depends(media_manager),
    ) -> dict[str, Any]:
        del _user
        shares = await asyncio.to_thread(
            list_shares, body.server, body.username, body.password, body.domain
        )
        return {"ok": True, "shares": shares}

    @router.post("/api/v1/media-roots/smb")
    def create_media_root_smb(
        body: MediaRootSmbCreate,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            if rt.media_library is None:
                raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
            values = rt.media_library.validate_root_values({
                "name": body.name,
                "mount_type": "smb",
                "host_path": "",
                "downloader_path": body.downloader_path,
                "smb_server": body.server,
                "smb_share": body.share,
                "smb_vers": body.vers,
                "enabled": body.enabled,
                "layout_mode": body.layout_mode,
                "scan_interval_seconds": body.scan_interval_seconds,
                "recursive_depth": body.recursive_depth,
                "metadata_language": body.metadata_language,
                "llm_assist": body.llm_assist,
                "scrape_sidecar": body.scrape_sidecar,
                "auto_scan_on_change": body.auto_scan_on_change,
                "source_priority": body.source_priority or ["bangumi", "tmdb"],
                "ignore_patterns": body.ignore_patterns,
                "is_primary": body.make_primary,
            })
            # host_path is derived from the row id; a unique placeholder survives
            # the insert and is replaced with the managed endpoint right after.
            values["host_path"] = f"/mnt/aniplayer-smb/pending-{secrets.token_hex(6)}"
            make_primary = values["is_primary"]
            values["is_primary"] = False  # Promote only after the managed mount succeeds.
            try:
                root = rt.media_library.repository.create_root(values)
            except SmbShareConflict as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            root_id = int(root["id"])
            repo = rt.media_library.repository
            root = repo.patch_root(root_id, {"host_path": smb.endpoint(root_id)})
            try:
                smb.save_credentials(root_id, body.username, body.password, body.domain)
                status = smb.mount(root, persist=True)
                if make_primary:
                    if not status["writable"]:
                        raise ValueError("主媒体目录不可写入")
                    rt.media_library.validate_root_values({**root, "is_primary": True}, exclude_id=root_id)
                    root = repo.patch_root(root_id, {"is_primary": True})
            except Exception:
                # Remove the record only after cleaning up any partial mount.
                # If cleanup fails, the same managed root can be fixed or removed.
                with suppress(Exception):
                    smb.detach_managed_root(root)
                    repo.delete_root(root_id)
                raise
            if make_primary:
                rt.media_library.apply_primary_to_runtime()
            job = rt.media_library.enqueue_scan([root_id], full=False, owner=user) if root["enabled"] else None
            return {"ok": True, "item": root, "smb": status, "job": job}

    @router.get("/api/v1/media-roots/{root_id:int}/smb/status")
    def media_root_smb_status(
        root_id: int,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        root = rt.media_library.repository.get_root(root_id) if rt.media_library else None
        if not root:
            raise HTTPException(status_code=404, detail="媒体目录不存在")
        return {"ok": True, "status": smb.status(root)}

    @router.post("/api/v1/media-roots/{root_id:int}/smb/credentials")
    def media_root_smb_credentials(
        root_id: int,
        body: SmbCredentialsUpdate,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            root = rt.media_library.repository.get_root(root_id) if rt.media_library else None
            if not root or root.get("mount_type") != "smb":
                raise HTTPException(status_code=404, detail="SMB 媒体目录不存在")
            smb.save_credentials(root_id, body.username, body.password, body.domain)
            return {"ok": True}

    @router.post("/api/v1/media-roots/{root_id:int}/smb/mount")
    def media_root_smb_mount(
        root_id: int,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            root = rt.media_library.repository.get_root(root_id) if rt.media_library else None
            if not root or root.get("mount_type") != "smb":
                raise HTTPException(status_code=404, detail="SMB 媒体目录不存在")
            return {"ok": True, "status": smb.mount(root, persist=True)}

    @router.post("/api/v1/media-roots/{root_id:int}/smb/unmount")
    def media_root_smb_unmount(
        root_id: int,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            root = rt.media_library.repository.get_root(root_id) if rt.media_library else None
            if not root or root.get("mount_type") != "smb":
                raise HTTPException(status_code=404, detail="SMB 媒体目录不存在")
            smb.unmount(root, remove_units=False)
            return {"ok": True, "status": smb.status(root)}

    @router.patch("/api/v1/media-roots/{root_id:int}")
    def patch_media_root(
        root_id: int,
        body: MediaRootPatch,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            if rt.media_library is None:
                raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
            current = rt.media_library.repository.get_root(root_id)
            if not current:
                raise HTTPException(status_code=404, detail="媒体目录不存在")
            patch = body.model_dump(exclude_none=True)
            if current["mount_type"] == "smb" and patch.get("host_path", current["host_path"]) != current["host_path"]:
                raise HTTPException(status_code=409, detail="不能修改受管 SMB 的挂载路径")
            checked = rt.media_library.validate_root_values(
                {**current, **patch}, exclude_id=root_id,
                smb_writable=lambda row: bool(smb.status(row, probe_writable=True)["writable"]),
            )
            checked = {key: value for key, value in checked.items() if key in patch or key in {"host_path", "downloader_path", "source_priority", "ignore_patterns"}}
            root = rt.media_library.repository.patch_root(root_id, checked)
            if root["is_primary"]:
                rt.media_library.apply_primary_to_runtime()
            return {"ok": True, "item": root}

    @router.delete("/api/v1/media-roots/{root_id:int}")
    def delete_media_root(
        root_id: int,
        replacement_primary_id: int | None = None,
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(media_manager),
        smb: SmbMountManager = Depends(smb_manager),
    ) -> dict[str, Any]:
        with _root_change(rt):
            if rt.media_library is None:
                raise HTTPException(status_code=503, detail="媒体目录服务未初始化")
            repo = rt.media_library.repository
            try:
                root = repo.root_for_deletion(root_id, replacement_primary_id)
                if root["is_primary"] and replacement_primary_id is not None:
                    replacement = repo.get_root(replacement_primary_id)
                    if replacement is None:
                        raise KeyError(replacement_primary_id)
                    rt.media_library.validate_root_values(
                        {**replacement, "is_primary": True}, exclude_id=replacement_primary_id, retiring_id=root_id,
                        smb_writable=lambda row: bool(smb.status(row, probe_writable=True)["writable"]),
                    )
                if root["mount_type"] == "smb":
                    # If detach or credential removal fails, the row remains
                    # visible and the same request can finish on retry.
                    smb.detach_managed_root(root)
                removed = repo.delete_root(root_id, replacement_primary_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="媒体目录不存在") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if removed.get("is_primary"):
                rt.media_library.apply_primary_to_runtime()
            return {"ok": True, "removed": removed, "message": "目录已从扫描列表移除，NAS 文件未被修改。"}

    return router
