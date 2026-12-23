from __future__ import annotations

import contextlib
import hashlib
import os
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, BinaryIO

from ..persistence.execution import check_background_write, completed_external_operation
from ..persistence.locks import ProcessFileRLock
from ..repositories.state import StateRepository
from ..uploads.session_part import PART_IDENTITY, UploadSessionPart

# 上传资源边界 (VULN-029): .part 文件按声明的 total_size 稀疏分配, 若无
# 每用户聚合配额与陈旧回收, 单账户可无限占盘。
MAX_ACTIVE_UPLOADS_PER_USER = 8
MAX_ACTIVE_BYTES_PER_USER = 256 * 1024 * 1024 * 1024
# 断点续传窗口 (2026-11-03 用户需求「不完整文件缓存5小时」): 上传中断后,
# 同一用户重新上传同一文件可在 5 小时内从已收偏移续传; 超过窗口的半成品
# 连同 .part 一起回收 (旧行为是 7 天, 稀疏文件占盘过久)。
RESUME_WINDOW_SECONDS = 5 * 60 * 60
_RESUME_KEY_PATTERN = re.compile(r"v1-[0-9a-f]{16}")
STALE_UPLOAD_AFTER_SECONDS = RESUME_WINDOW_SECONDS
PREPARED_PUBLICATION = "_prepared_publication"
INSTALLED_RESULT = "_installed_result"
COMPLETED_RESULT = "_completed_result"


class ResumableUploadService:
    def __init__(self, repository: StateRepository, upload_dir: Path):
        self.repository = repository
        self.upload_dir = upload_dir.resolve()
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    def create(self, owner_id: str, filename: str, total_size: int, metadata: dict[str, Any]) -> dict[str, Any]:
        safe_name = Path(filename).name.strip()
        if not safe_name or safe_name in {".", ".."}:
            raise ValueError("invalid filename")
        self.cleanup_stale_uploads()
        bucket = hashlib.sha256(owner_id.encode()).hexdigest()[:3]
        with ProcessFileRLock(self.upload_dir / ".creation-locks" / bucket):
            return self._resume_or_create(owner_id, safe_name, total_size, metadata)

    def _resume_or_create(
        self, owner_id: str, safe_name: str, total_size: int, metadata: dict[str, Any]
    ) -> dict[str, Any]:
        resume_key = metadata.get("resume_key")
        resumed = None
        if isinstance(resume_key, str) and _RESUME_KEY_PATTERN.fullmatch(resume_key):
            resumed = self.repository.find_resumable_upload(
                owner_id, safe_name, total_size, time.time() - RESUME_WINDOW_SECONDS, resume_key
            )
        if (resumed is not None and resumed["state"] != "installed"
                and not resumed["metadata"].get(PREPARED_PUBLICATION)
                and resumed["metadata"].get("_expected_target_identity") != metadata.get("_expected_target_identity")):
            # Never refresh an earlier authorization or discard its staged bytes.
            resumed = None
        if resumed is not None:
            if resumed["state"] == "installed":
                resumed["resumed"] = True
                resumed["metadata"] = metadata
                return resumed
            try:
                usable = self.part_for(resumed).stat().st_size >= int(resumed["received_size"])
            except (OSError, ValueError):
                usable = False
            if usable:
                # 跨会话续传: 浏览器刷新/网络中断后同用户重传同文件, 直接
                # 接续既有会话, 不再新开第二份稀疏文件挤占配额。
                resumed["resumed"] = True
                return resumed
            # .part 已丢失 (外部清理/盘故障): 行作废重开, 避免在空洞偏移上
            # 追加写出全零损坏文件。
            self.repository.expire_upload(str(resumed.get("id") or ""))
        active_count, active_bytes = self.repository.active_upload_stats(owner_id)
        if active_count >= MAX_ACTIVE_UPLOADS_PER_USER:
            raise ValueError(f"上传任务过多：单个账户最多同时进行 {MAX_ACTIVE_UPLOADS_PER_USER} 个上传，请等待完成后再试")
        if active_bytes + total_size > MAX_ACTIVE_BYTES_PER_USER:
            raise ValueError("上传总量超限：请等待进行中的上传完成后再试")
        return self.repository.create_upload(owner_id, safe_name, total_size, self.upload_dir, metadata)

    def cleanup_stale_uploads(self, max_age_seconds: int = STALE_UPLOAD_AFTER_SECONDS) -> int:
        """Expire long-idle uploads and delete their .part files.

        超过续传窗口 (5 小时) 没有任何分片写入的上传视为被放弃: .part 稀疏
        文件占用的磁盘必须回收; 行保留为 expired 状态供审计, 客户端需重新
        发起上传 (从 0 开始)。
        """
        cutoff = time.time() - max_age_seconds
        cleaned = 0
        for row in self.repository.stale_uploading_uploads(cutoff):
            upload_id = str(row["id"])
            with contextlib.ExitStack() as stack:
                try:
                    stack.enter_context(self.session_lock(upload_id))
                except TimeoutError:
                    continue
                check_background_write()
                current = self.repository.get_upload(upload_id, str(row["owner_id"]))
                check_background_write()
                if current is None or not self.repository.expire_upload(upload_id, before=cutoff):
                    continue
                with contextlib.suppress(OSError):
                    if self.discard_part(current):
                        completed_external_operation("upload_cleanup", "unlink_part", upload_id)
                cleaned += 1
        return cleaned

    def part_for(self, upload: dict[str, Any]) -> UploadSessionPart:
        upload_id = str(upload["id"])
        stored = Path(str(upload.get("temp_path")))
        identity = (upload.get("metadata") or {}).get(PART_IDENTITY)
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]+", upload_id)
            or stored.name != f"{upload_id}.part" or stored.parent.resolve() != self.upload_dir
            or not isinstance(identity, list) or len(identity) != 2
            or any(type(part) is not int for part in identity)
        ):
            raise ValueError("无法确认上传暂存文件，请重新上传")
        return UploadSessionPart(self.upload_dir / stored.name, (identity[0], identity[1]))

    def discard_part(self, upload: dict[str, Any]) -> bool:
        try:
            return self.part_for(upload).discard()
        except ValueError:
            return False

    def session_lock(self, upload_id: str) -> ProcessFileRLock:
        bucket = hashlib.sha256(upload_id.encode()).hexdigest()[:3]
        return ProcessFileRLock(self.upload_dir / ".completion-locks" / bucket, blocking=False)

    def append(self, owner_id: str, upload_id: str, offset: int, stream: BinaryIO, content_length: int) -> dict[str, Any]:
        with self.session_lock(upload_id):
            upload = self.repository.get_upload(upload_id, owner_id)
            if not upload:
                raise ValueError("upload not found")
            if upload["state"] != "uploading":
                raise ValueError("upload is not writable")
            if offset != int(upload["received_size"]):
                raise ValueError(f"offset mismatch: expected {upload['received_size']}")
            if content_length <= 0 or content_length > int(upload["chunk_size"]):
                raise ValueError("invalid chunk size")
            if offset + content_length > int(upload["total_size"]):
                raise ValueError("chunk exceeds declared size")
            part = self.part_for(upload)
            with part.open("r+b") as handle:
                handle.seek(offset)
                remaining = content_length
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("request body ended before Content-Length")
                    handle.write(chunk)
                    remaining -= len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            part.stat()
            return self.repository.update_upload_progress(upload_id, owner_id, offset + content_length)

    async def append_stream(
        self,
        owner_id: str,
        upload_id: str,
        offset: int,
        chunks: AsyncIterator[bytes],
        content_length: int,
    ) -> dict[str, Any]:
        with self.session_lock(upload_id):
            upload = self.repository.get_upload(upload_id, owner_id)
            if not upload:
                raise ValueError("upload not found")
            if upload["state"] != "uploading":
                raise ValueError("upload is not writable")
            if offset != int(upload["received_size"]):
                raise ValueError(f"offset mismatch: expected {upload['received_size']}")
            if content_length <= 0 or content_length > int(upload["chunk_size"]):
                raise ValueError("invalid chunk size")
            if offset + content_length > int(upload["total_size"]):
                raise ValueError("chunk exceeds declared size")

            part = self.part_for(upload)
            written = 0
            with part.open("r+b") as handle:
                handle.seek(offset)
                try:
                    async for chunk in chunks:
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > content_length:
                            raise ValueError("request body exceeds Content-Length")
                        handle.write(chunk)
                    if written != content_length:
                        raise ValueError("request body ended before Content-Length")
                    handle.flush()
                    os.fsync(handle.fileno())
                    part.stat()
                except BaseException:
                    with contextlib.suppress(OSError):
                        handle.truncate(offset)
                    raise
            return self.repository.update_upload_progress(upload_id, owner_id, offset + written)

    def complete(self, owner_id: str, upload_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
        upload = self.repository.get_upload(upload_id, owner_id)
        if not upload:
            raise ValueError("upload not found")
        if int(upload["received_size"]) != int(upload["total_size"]):
            raise ValueError("upload is incomplete")
        self.part_for(upload).stat()
        result = self.repository.update_upload_progress(
            upload_id,
            owner_id,
            int(upload["received_size"]),
            "uploaded",
            metadata,
        )
        return result

    def complete_recovered_publication(
        self, upload_id: str, owner_id: str, target: Path, identity: tuple[int, int, int, int],
        job: dict[str, Any],
    ) -> None:
        row = self.repository.get_upload(upload_id, owner_id)
        if row is None or not re.fullmatch(r"[A-Za-z0-9_-]+", upload_id):
            raise ValueError("上传恢复会话不存在")
        metadata = row["metadata"]
        if row["state"] == "completed":
            prior = metadata.get(COMPLETED_RESULT)
            if not isinstance(prior, dict) or (prior.get("job") or {}).get("id") != job.get("id"):
                raise ValueError("上传恢复会话已有不同的完成记录")
        else:
            prepared = metadata.get(PREPARED_PUBLICATION)
            plan = prepared.get("plan") if isinstance(prepared, dict) else None
            if not isinstance(plan, dict) or plan.get("target") != str(target) or plan.get("temporary_identity") != list(identity):
                raise ValueError("上传恢复会话的目标文件身份不一致")
            result = dict(prepared["result"])
            result.pop("_qb_finalize", None)
            result.pop("_source_registration", None)
            result["background"] = True
            result["job"] = job
            completed = {**metadata, PREPARED_PUBLICATION: None, INSTALLED_RESULT: None, COMPLETED_RESULT: result}
            if not self.repository.complete_upload_if_unchanged(upload_id, owner_id, metadata, completed):
                raise RuntimeError("上传恢复会话已变化，等待重新同步")
        # Persist completion first. The media journal retries cleanup after a crash.
        check_background_write()
        self.discard_part(row)

    def mark_completed(
        self, owner_id: str, upload_id: str, metadata: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """终结一个已走完落盘编排的上传会话 (2026-11-03 分片直传换源链)。

        与 complete 的差别: complete 表示「字节收齐, 待处理」; mark_completed
        表示「落盘/安装已真实完成」, 会话不再参与续传配额。失败路径不得调用
        本方法——会话保持 uploading, 客户端修正意图后可直接重试 complete。
        """
        upload = self.repository.get_upload(upload_id, owner_id)
        if not upload:
            raise ValueError("upload not found")
        result = self.repository.update_upload_progress(
            upload_id, owner_id, int(upload["received_size"]), "completed", metadata
        )
        result.pop("temp_path", None)
        return result
