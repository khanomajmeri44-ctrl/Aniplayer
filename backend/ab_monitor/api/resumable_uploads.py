"""Resumable media upload HTTP entry points."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, suppress
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictInt

from ..capabilities.web import WebRuntime
from ..domain.schemas import UploadComplete, UploadCreate
from ..jobs.legacy_bridge import submit_upload_finalize_job
from ..services.uploads import COMPLETED_RESULT, INSTALLED_RESULT, PREPARED_PUBLICATION, ResumableUploadService
from ..uploads.planning import target_version
from ..uploads.rules import UploadSizeMismatchError
from ..uploads.session_part import PART_IDENTITY

_NATIVE_INTENT = "_native_upload_intent"
_EXPECTED_TARGET_IDENTITY = "_expected_target_identity"
_INTERNAL_METADATA = {
    _NATIVE_INTENT,
    _EXPECTED_TARGET_IDENTITY,
    PREPARED_PUBLICATION,
    INSTALLED_RESULT,
    COMPLETED_RESULT,
    PART_IDENTITY,
}


_SERVER_FIELDS = {"expected_target_identity", "expected_target_path", "require_target_snapshot"}


def _policy(intent: dict[str, Any]) -> dict[str, Any]:
    return {
        "overwrite": intent.get("overwrite", True),
        "conflict_policy": intent.get("conflict_policy", "replace"),
        "confirm_combined_replace": intent.get("confirm_combined_replace", False),
        "confirm_combined_span": intent.get("confirm_combined_span"),
    }


def _public_upload(upload: dict[str, Any]) -> dict[str, Any]:
    upload.pop("temp_path", None)
    for key in _INTERNAL_METADATA:
        upload["metadata"].pop(key, None)
    return upload


class _NativeUploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=256 * 1024 * 1024 * 1024)
    bangumi_id: int = Field(gt=0)
    episode: float = Field(gt=0, le=9999)
    episode_kind: Literal["tv", "sp"] | None = None
    conflict_policy: Literal["replace", "keep_both"] = "replace"
    overwrite: StrictBool | None = None
    confirm_combined_replace: StrictBool = False
    confirm_combined_span: list[StrictInt] | None = None
    target_version: str | None = None
    expected_target_identity: list[int] | None = None


def build_resumable_upload_router(require_upload: Callable[..., Any]) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/uploads")
    def create_upload(
        body: UploadCreate | _NativeUploadCreate,
        request: Request,
        user: dict[str, Any] = Depends(require_upload),
    ) -> dict[str, Any]:
        service: ResumableUploadService = request.app.state.uploads
        rt: WebRuntime | None = getattr(request.app.state, "runtime", None)
        owner_id = str(user.get("id") or "")
        try:
            if isinstance(body, _NativeUploadCreate):
                native_intent: dict[str, Any] = {
                    "mode": "episode",
                    "bangumi_id": body.bangumi_id,
                    "episode": body.episode,
                    "episode_kind": body.episode_kind or "tv",
                    "episode_kind_explicit": body.episode_kind is not None,
                    "conflict_policy": body.conflict_policy,
                }
                if body.overwrite is not None:
                    native_intent["overwrite"] = body.overwrite
                if body.confirm_combined_replace:
                    native_intent["confirm_combined_replace"] = True
                if body.confirm_combined_span is not None:
                    native_intent["confirm_combined_span"] = body.confirm_combined_span
                if body.expected_target_identity is not None:
                    raise ValueError("请使用预检返回的目标版本")
                probe = native_intent
                metadata: dict[str, Any] = {_NATIVE_INTENT: native_intent}
                version = body.target_version
                size = body.size
            else:
                metadata = {key: value for key, value in body.metadata.items() if key not in _INTERNAL_METADATA}
                version = metadata.pop("target_version", None)
                probe = dict(metadata)
                if "mode" not in probe and probe.get("bangumi_id") and probe.get("episode"):
                    probe["mode"] = "episode"
                size = body.total_size
            for flag in ("overwrite", "confirm_combined_replace"):
                if flag in probe and type(probe[flag]) is not bool:
                    raise ValueError(f"{flag} 必须是布尔值")
            if _SERVER_FIELDS.intersection(probe):
                raise ValueError("上传快照由服务器管理，请重新预检")
            snap_fn = getattr(rt.upload_execution, "snapshot_target_identity", None) if rt else None
            snap = snap_fn(probe, body.filename) if callable(snap_fn) else None
            if isinstance(snap, dict):
                snap["policy"] = _policy(probe)
                if probe.get("conflict_policy") != "keep_both" and probe.get("overwrite", True):
                    current = target_version(snap.get("target") or "", snap.get("identity"))
                    if (version is not None or snap.get("identity")) and version != current:
                        raise ValueError("目标版本已变化或缺少预检，请重新预检并确认")
                metadata[_EXPECTED_TARGET_IDENTITY] = snap
            elif version is not None:
                raise ValueError("无法确认目标版本，请重新预检")
            upload = service.create(owner_id, body.filename, size, metadata)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=409, detail="upload creation is busy") from exc
        if isinstance(body, _NativeUploadCreate):
            return {"ok": True, "upload_id": upload["id"], "chunk_size": upload["chunk_size"], "received_chunks": []}
        return {"ok": True, "upload": _public_upload(upload)}

    @router.put("/api/v1/uploads/{upload_id}/chunks")
    async def upload_chunk(
        upload_id: str,
        request: Request,
        index: int = -1,
        user: dict[str, Any] = Depends(require_upload),
    ) -> dict[str, Any]:
        service: ResumableUploadService = request.app.state.uploads
        owner_id = str(user.get("id") or "")
        try:
            offset = int(request.headers.get("upload-offset") or "-1")
            length = int(request.headers.get("content-length") or "0")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid upload headers") from exc
        if offset < 0 and index >= 0:
            # 移动端契约 (2026-11-03 修复): Android/iOS 一直发 ?index= 分片序号,
            # 而本路由只认 Upload-Offset 头, 首片即 409——按行内 chunk_size
            # 把序号换算成偏移, 两种写法并存。
            upload_row = service.repository.get_upload(upload_id, owner_id)
            if upload_row:
                offset = index * int(upload_row["chunk_size"])
        if offset < 0:
            raise HTTPException(status_code=400, detail="missing upload offset or chunk index")
        try:
            upload = await service.append_stream(
                owner_id,
                upload_id,
                offset,
                request.stream(),
                length,
            )
        except TimeoutError as exc:
            raise HTTPException(status_code=409, detail="upload is busy") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409 if "offset mismatch" in str(exc) else 400, detail=str(exc)) from exc
        return {"ok": True, "upload": _public_upload(upload)}

    @router.post("/api/v1/uploads/{upload_id}/complete")
    def complete_upload(
        upload_id: str,
        body: UploadComplete,
        request: Request,
        user: dict[str, Any] = Depends(require_upload),
    ) -> Response:
        service: ResumableUploadService = request.app.state.uploads
        rt: WebRuntime = request.app.state.runtime
        owner_id = str(user.get("id") or "")
        if not service.repository.get_upload(upload_id, owner_id):
            raise HTTPException(status_code=404, detail="upload not found")
        with ExitStack() as stack:
            try:
                stack.enter_context(service.session_lock(upload_id))
            except TimeoutError as exc:
                raise HTTPException(status_code=409, detail="upload completion is in progress") from exc
            return _complete_upload(service, rt, upload_id, body, user)

    return router


def _complete_upload(
    service: ResumableUploadService,
    rt: WebRuntime,
    upload_id: str,
    body: UploadComplete,
    user: dict[str, Any],
) -> Response:
    owner_id = str(user.get("id") or "")
    upload_row = service.repository.get_upload(upload_id, owner_id)
    if not upload_row:
        raise HTTPException(status_code=404, detail="upload not found")
    metadata = upload_row["metadata"]
    if _SERVER_FIELDS.intersection(body.metadata):
        raise HTTPException(status_code=409, detail="不能更改会话快照，请重新预检")
    intent = metadata.get(_NATIVE_INTENT) or {
        key: value for key, value in body.metadata.items() if key not in _INTERNAL_METADATA and key != "target_version"
    }
    if _SERVER_FIELDS.intersection(intent):
        raise HTTPException(status_code=409, detail="旧会话缺少服务端快照，请重新预检")
    mode = str(intent.get("mode") or "")
    state = upload_row["state"]
    if state == "completed" and isinstance(metadata.get(COMPLETED_RESULT), dict):
        return _completed_response(upload_id, metadata[COMPLETED_RESULT])
    prepared = metadata.get(PREPARED_PUBLICATION)
    if prepared and (not isinstance(prepared, dict) or prepared.get("intent") != intent):
        raise HTTPException(status_code=409, detail="已有落盘记录，请使用原上传目标重试")
    if not mode and state == "uploaded":
        return JSONResponse({"ok": True, "upload": _public_upload(upload_row), "message": "上传完成，等待文件处理。"})
    if state not in {"uploading", "uploaded", "installed"}:
        raise HTTPException(status_code=409, detail="upload is not pending")
    if int(upload_row["received_size"]) != int(upload_row["total_size"]):
        raise HTTPException(status_code=400, detail="upload is incomplete")
    if not mode and state == "uploading":
        try:
            upload = service.complete(owner_id, upload_id, intent)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="无法确认上传暂存文件，请重新上传") from exc
        return JSONResponse({"ok": True, "upload": _public_upload(upload), "message": "上传完成，等待文件处理。"})
    if rt.jobs is None:
        raise HTTPException(status_code=503, detail="任务服务未初始化")
    filename = str(upload_row["filename"])
    if state == "installed":
        receipt = metadata.get(INSTALLED_RESULT)
        if not isinstance(receipt, dict) or receipt.get("intent") != intent:
            raise HTTPException(status_code=409, detail="文件已落盘，请使用原上传目标重试收尾")
        result = receipt["result"].copy()
    else:
        def prepare_publication(result: dict[str, Any], plan: dict[str, Any]) -> None:
            service.repository.update_upload_progress(
                upload_id, owner_id, int(upload_row["received_size"]), state,
                {PREPARED_PUBLICATION: {"intent": intent, "result": result, "plan": plan}},
            )

        try:
            result = (rt.upload_execution.resume_prepared_upload(prepared["plan"], prepared["result"])
                      if isinstance(prepared, dict) else None)
            if result is None:
                publication: dict[str, Any] = {}
                if mode == "source":
                    publication = {
                        "finalization_user": {"id": owner_id, "username": user.get("username")},
                        "finalization_id": upload_id,
                    }
                effective_intent = dict(intent)
                snap = metadata.get(_EXPECTED_TARGET_IDENTITY)
                if isinstance(snap, dict):
                    if (rt.upload_execution.target_binding_for_intent(intent) != snap.get("binding")
                            or _policy(intent) != snap.get("policy")):
                        raise HTTPException(status_code=409, detail="上传目标或覆盖决定已改变，请重新预检")
                    if snap.get("present"):
                        effective_intent["expected_target_identity"] = snap.get("identity")
                        if snap.get("target"):
                            effective_intent["expected_target_path"] = snap["target"]
                    else:
                        effective_intent["require_target_snapshot"] = True
                elif effective_intent.get("conflict_policy", "replace") != "keep_both":
                    effective_intent["require_target_snapshot"] = True
                result = rt.upload_execution.upload_staged_for_intent(
                    effective_intent, service.part_for(upload_row), filename, int(upload_row["total_size"]),
                    preserve_staged=True, prepare_publication=prepare_publication, **publication,
                )
        except UploadSizeMismatchError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "error": str(exc),
                    "size_mismatch": True,
                    "expected_size": exc.expected_size,
                    "upload_size": exc.upload_size,
                    "target_name": exc.target_name,
                },
                status_code=409,
            )
        except ValueError as exc:
            msg = str(exc)
            status = 409 if ("发生变化" in msg or "快照" in msg) else 400
            raise HTTPException(status_code=status, detail=msg) from exc
        if mode == "source":
            latest = service.repository.get_upload(upload_id, owner_id)
            if latest and latest["state"] == "completed" and isinstance(outcome := latest["metadata"].get(COMPLETED_RESULT), dict):
                return _completed_response(upload_id, outcome)
        service.repository.update_upload_progress(
            upload_id, owner_id, int(upload_row["received_size"]), "installed",
            {PREPARED_PUBLICATION: None, INSTALLED_RESULT: {"intent": intent, "result": result}},
        )
    with suppress(OSError):
        service.discard_part(upload_row)
    finalize = result.pop("_qb_finalize", {})
    if mode == "hash":
        job_title = str(result.get("torrent") or filename or "本地上传")
    elif mode == "source":
        job_title = str(result.get("title") or filename or "本地换源")
    else:
        job_title = f"第 {intent.get('episode')} 集 · {filename}"
    job_result = result.pop("_qb_finalize_job", None) or submit_upload_finalize_job(
        rt.jobs.web.submission,
        finalize.get("torrent_hashes") or [],
        user,
        job_title,
        save_path=str(finalize.get("save_path") or ""),
        reannounce=bool(finalize.get("reannounce")),
        upload_session_id=upload_id,
        expected_tasks=finalize.get("expected_tasks"),
    )
    if job_result.get("background"):
        if isinstance(tag := finalize.get("source_tag"), str):
            rt.upload_execution.clear_source_tag(tag)
        result["background"] = True
        result["job"] = job_result.get("job")
    else:
        start_background_refresh = getattr(rt, "catalog_snapshot", None)
        if start_background_refresh is not None:
            start_background_refresh.start_background_refresh(force_refresh=False)
    result.setdefault("message", "上传完成。")
    service.mark_completed(owner_id, upload_id, {INSTALLED_RESULT: None, COMPLETED_RESULT: result})
    return _completed_response(upload_id, result)


def _completed_response(upload_id: str, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"ok": True, "upload": {"id": upload_id, "state": "completed"}, "result": result})
