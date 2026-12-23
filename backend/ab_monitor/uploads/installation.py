"""Media installation, durable recovery and upload record ownership."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import logging
import os
import secrets
import stat
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.clock import now_iso
from ..rules.paths import safe_basename
from .files import LocalUploadFiles, UploadStageReceipt, UploadTargetBusy, file_identity
from .mount_writes import UploadStorageUnavailable
from .ownership import UploadBinding, verified_upload_binding
from .ports import ManualUploadCache, UploadFiles

_T = TypeVar("_T")
_UNSET_IDENTITY: Any = object()


def manual_upload_key(path: Path | str) -> str:
    return str(Path(path))


class UploadInstallationService:
    def __init__(
        self,
        *,
        cache: ManualUploadCache,
        root: Callable[[], Path],
        files: UploadFiles | None = None,
        timestamp: Callable[[], str] = now_iso,
        clock: Callable[[], float] = time.time,
        token: Callable[[], str] = lambda: secrets.token_hex(5),
        execution: ExecutionControl | None = None,
        verify_publication_tasks: Callable[[Mapping[str, dict[str, Any] | None]], None] | None = None,
        submit_finalization: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        register_source: Callable[[Path, dict[str, Any], tuple[int, int, int, int], bytes | None], dict[str, Any]] | None = None,
        finish_upload_session: Callable[[str, str, Path, tuple[int, int, int, int], dict[str, Any]], None] | None = None,
    ) -> None:
        self.cache, self.root = cache, root
        self.files = files if files is not None else LocalUploadFiles()
        self.timestamp, self.clock, self.token = timestamp, clock, token
        self._verify_publication_tasks = verify_publication_tasks
        self._submit_finalization = submit_finalization
        self._register_source = register_source
        self._finish_upload_session = finish_upload_session
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def _root(self) -> Path:
        return self._observe(self.root).resolve()

    def _constrain(self, target: Path) -> Path:
        root = self._root()
        if target.is_symlink():
            raise ValueError("目标文件是符号链接，拒绝写入")
        resolved = target.parent.resolve() / target.name
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError("目标路径不在下载目录内") from exc
        return resolved

    @staticmethod
    def media_file_identity(path: Path) -> tuple[int, int, int, int]:
        return file_identity(path)

    def media_target_lock(self, target: Path, *, blocking: bool = True) -> AbstractContextManager[None]:
        target = self._constrain(target)
        return self.files.target_lock(self._root(), target, self.execution, blocking=blocking)

    def ensure_media_directory(self, directory: Path) -> None:
        self._observe(lambda: self.execution.commit(lambda: self.files.ensure_directory(directory)))

    def manual_uploads(self) -> dict[str, Any]:
        value = self._observe(lambda: self.cache.get_any("manual_uploads", "files")) or {}
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def record_manual_upload(
        self,
        target: Path,
        size: int,
        filename: str,
        torrent_hash: str | None = None,
        validation: dict[str, Any] | None = None,
        *,
        binding: UploadBinding | None = None,
        binding_identity: tuple[int, int, int, int] | None = None,
    ) -> None:
        self.execution.checkpoint()
        provenance = binding.record(binding_identity) if binding and binding_identity is not None else None

        def mutation(current: Any) -> dict[str, Any]:
            self.execution.checkpoint()
            uploads = copy.deepcopy(current) if isinstance(current, dict) else {}
            uploads[manual_upload_key(target)] = {
                "path": manual_upload_key(target),
                "size": int(size),
                "filename": safe_basename(filename),
                "torrent_hash": (torrent_hash or "").lower().strip(),
                "validation": copy.deepcopy(validation) if isinstance(validation, dict) else {},
                "updated_at": self._observe(self.timestamp),
                **({"binding": provenance} if provenance is not None else {}),
            }
            self.execution.checkpoint()
            return uploads

        self._observe(lambda: self.execution.commit(lambda: self.cache.update("manual_uploads", "files", mutation)))

    @property
    def media_upload_journal_dir(self) -> Path:
        return self._root() / ".ab-upload-journals"

    @staticmethod
    def media_journal_identity(raw: Any) -> tuple[int, int, int, int] | None:
        if not isinstance(raw, list) or len(raw) != 4:
            return None
        try:
            values = tuple(int(value) for value in raw)
        except (TypeError, ValueError):
            return None
        return values[0], values[1], values[2], values[3]

    def safe_media_journal_path(self, raw: Any) -> Path:
        if not isinstance(raw, str) or not Path(raw).is_absolute():
            raise ValueError("media upload recovery journal contains an unsafe path")
        try:
            return self._constrain(Path(raw))
        except ValueError as exc:
            raise ValueError("media upload recovery journal contains an unsafe path") from exc

    def write_media_upload_journal(self, path: Path, value: dict[str, Any]) -> None:
        self._observe(lambda: self.files.write_journal(path, value))

    def replay_media_upload_record(self, journal: dict[str, Any], target: Path) -> None:
        record = journal.get("record")
        if not isinstance(record, dict):
            raise ValueError("media upload recovery journal has no upload record")
        self.record_manual_upload(
            target,
            int(record.get("size") or target.stat().st_size),
            str(record.get("filename") or target.name),
            torrent_hash=str(record.get("torrent_hash") or "") or None,
            validation=record.get("validation") if isinstance(record.get("validation"), dict) else None,
            binding=UploadBinding.from_record(record.get("binding")),
            binding_identity=self.media_journal_identity(journal.get("temporary_identity")),
        )

    def _verify_qb_publication(self, journal: dict[str, Any]) -> None:
        if "publication_tasks" not in journal:
            # Older journals have no task snapshot proving an overwrite is safe.
            record = journal.get("record")
            if journal.get("had_target") or (isinstance(record, dict) and record.get("torrent_hash")):
                raise ValueError("旧上传恢复记录缺少 qB 任务身份，已保留文件")
            return
        tasks = journal["publication_tasks"]
        if not isinstance(tasks, dict) or any(row is not None and not isinstance(row, dict) for row in tasks.values()):
            raise ValueError("上传恢复记录的 qB 任务身份无效，已保留文件")
        if tasks:
            verify = self._verify_publication_tasks
            if verify is None:
                raise ValueError("暂时无法核对 qB 任务，已保留文件")
            self._observe(lambda: verify(tasks))

    def _queue_publication_finalization(
        self, journal_path: Path, journal: dict[str, Any], target: Path, source_data: bytes | None = None,
    ) -> dict[str, Any] | None:
        receipt = journal.get("finalization")
        if receipt is None or journal.get("phase") == "committed":
            return None
        submit = self._submit_finalization
        if not isinstance(receipt, dict) or submit is None:
            raise RuntimeError("上传文件已落盘，后台校验交接等待恢复")
        if "registration" in receipt:
            register = self._register_source
            source_identity = self.media_journal_identity(journal.get("uploaded_identity"))
            if register is None or source_identity is None:
                raise RuntimeError("上传文件已落盘，种子登记等待恢复")
            pending = receipt
            receipt = self._observe(lambda: register(target, pending, source_identity, source_data))
            journal["finalization"] = receipt
            # The tag remains available until the observed generation is durable.
            self.write_media_upload_journal(journal_path, journal)
        result = self._observe(lambda: submit(receipt))
        job = result.get("job")
        if not result.get("background") or not isinstance(job, dict) or not job.get("id"):
            raise RuntimeError("上传后台校验任务未确认入队")
        if receipt.get("resumable"):
            finish = self._finish_upload_session
            identity = self.media_journal_identity(journal.get("uploaded_identity"))
            if finish is None or identity is None:
                raise RuntimeError("上传后台校验已入队，会话收尾等待恢复")
            finish(receipt["id"], receipt["user"]["id"], target, identity, job)
        return result

    def _artifact_identity(self, path: Path, role: str) -> tuple[int, int, int, int]:
        try:
            if self._constrain(path) != path:
                raise ValueError("media path changed")
        except ValueError as exc:
            raise RuntimeError(f"media upload {role} changed before file operation") from exc
        observed = path.lstat()
        if not stat.S_ISREG(observed.st_mode):
            raise RuntimeError(f"media upload {role} changed before file operation")
        return observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns

    def _require_artifact(
        self, path: Path, expected: tuple[int, int, int, int] | None, role: str,
    ) -> tuple[int, int, int, int]:
        actual = self._artifact_identity(path, role)
        if actual != expected:
            raise RuntimeError(f"media upload {role} changed before file operation")
        return actual

    def _publish_verified(
        self, source: Path, destination: Path, expected: tuple[int, int, int, int] | None, role: str,
    ) -> None:
        def publish() -> None:
            if self._constrain(destination) != destination:
                raise ValueError("media upload destination changed before file operation")
            self._require_artifact(source, expected, role)
            self.files.publish_exclusive(source, destination)

        self._observe(publish)

    def _remove_verified(
        self, path: Path, expected: tuple[int, int, int, int] | None, role: str,
    ) -> None:
        def remove() -> None:
            try:
                self._require_artifact(path, expected, role)
            except FileNotFoundError:
                return
            self.files.remove(path)

        self._observe(remove)

    def _read_recovery_journal(self, path: Path) -> dict[str, Any]:
        def read() -> Any:
            if path.parent.is_symlink() or path.is_symlink() or path.parent.resolve() != self.media_upload_journal_dir:
                raise ValueError("media upload recovery journal is outside its managed directory")
            return self.files.read_journal(path)

        value = self._observe(read)
        if not isinstance(value, dict) or value.get("version") != 1:
            raise ValueError("unsupported media upload recovery journal")
        return value

    def recover_media_upload_journal(self, journal_path: Path) -> bool:
        return self._recover_journal_with_lock(journal_path, blocking=True)

    def _recover_journal_with_lock(self, path: Path, *, blocking: bool, require_target_key: bool = False) -> bool:
        tentative = self._read_recovery_journal(path)
        target = self.safe_media_journal_path(tentative.get("target"))
        if require_target_key and path != self._journal_for_target(self._root(), target):
            raise ValueError("media upload recovery journal does not match its target key")
        with self.media_target_lock(target, blocking=blocking):
            if not path.exists():
                return False
            current = self._read_recovery_journal(path)
            return self._replay_locked_journal(path, target, current)

    def _replay_locked_journal(self, journal_path: Path, target: Path, value: dict[str, Any]) -> bool:
        if self.safe_media_journal_path(value.get("target")) != target:
            raise ValueError("media upload recovery journal target changed before replay")
        temporary = self.safe_media_journal_path(value.get("temporary"))
        backup = self.safe_media_journal_path(value.get("backup"))
        if target.parent != temporary.parent or target.parent != backup.parent:
            raise ValueError("media upload recovery paths are not in one directory")
        if len({target, temporary, backup}) != 3:
            raise ValueError("media upload recovery requires distinct target, temporary and backup paths")
        if not backup.name.startswith(f".{target.name}.abupl-backup-"):
            raise ValueError("media upload recovery journal has an invalid backup name")
        original_identity = self.media_journal_identity(value.get("original_identity"))
        uploaded_identity = self.media_journal_identity(value.get("uploaded_identity"))
        had_target = bool(value.get("had_target"))
        temporary_identity = self.media_journal_identity(value.get("temporary_identity"))
        if backup.exists() and (
            not backup.is_file() or original_identity is None or self.media_file_identity(backup) != original_identity
        ):
            raise RuntimeError("media upload backup changed while an interrupted upload was pending")
        if (
            temporary.exists()
            and (not temporary.is_file() or temporary_identity is None or self.media_file_identity(temporary) != temporary_identity)
        ):
            raise RuntimeError("media upload temporary file changed while an interrupted upload was pending")

        if target.is_file() and uploaded_identity is not None and self.media_file_identity(target) == uploaded_identity:
            self.replay_media_upload_record(value, target)
        elif (
            target.is_file()
            and temporary_identity is not None
            and self.media_file_identity(target) == temporary_identity
        ):
            # Crash window: publication succeeded but the journal
            # had not yet recorded uploaded_identity. The journaled temporary
            # identity still proves the installed target is ours.
            value["uploaded_identity"] = list(self.media_file_identity(target))
            self.write_media_upload_journal(journal_path, value)
            self.replay_media_upload_record(value, target)
        elif backup.is_file() and not target.exists() and temporary.is_file():
            self._verify_qb_publication(value)
            self._require_artifact(backup, original_identity, "backup")
            self._publish_verified(temporary, target, temporary_identity, "temporary")
            self._observe(lambda: self.files.sync_directory(target.parent))
            value["uploaded_identity"] = list(self._require_artifact(target, temporary_identity, "target"))
            self.write_media_upload_journal(journal_path, value)
            self.replay_media_upload_record(value, target)
        elif backup.is_file() and not target.exists():
            self._verify_qb_publication(value)
            self._publish_verified(backup, target, original_identity, "backup")
            self._observe(lambda: self.files.sync_directory(target.parent))
            self._require_artifact(target, original_identity, "target")
            self._observe(lambda: self.files.remove(journal_path))
            self._observe(lambda: self.files.sync_directory(journal_path.parent))
            return True
        elif had_target and not backup.exists() and target.is_file() and temporary.is_file():
            if original_identity is None or self.media_file_identity(target) != original_identity:
                raise RuntimeError("media target changed while an interrupted upload was pending")
            self._verify_qb_publication(value)
            self._require_artifact(temporary, temporary_identity, "temporary")
            self._publish_verified(target, backup, original_identity, "target")
            self._publish_verified(temporary, target, temporary_identity, "temporary")
            self._observe(lambda: self.files.sync_directory(target.parent))
            value["uploaded_identity"] = list(self._require_artifact(target, temporary_identity, "target"))
            self.write_media_upload_journal(journal_path, value)
            self.replay_media_upload_record(value, target)
        elif not had_target and not target.exists() and temporary.is_file():
            self._verify_qb_publication(value)
            self._publish_verified(temporary, target, temporary_identity, "temporary")
            self._observe(lambda: self.files.sync_directory(target.parent))
            value["uploaded_identity"] = list(self._require_artifact(target, temporary_identity, "target"))
            self.write_media_upload_journal(journal_path, value)
            self.replay_media_upload_record(value, target)
        else:
            raise RuntimeError("media upload recovery found manual changes; files were preserved for inspection")

        self._require_artifact(target, self.media_journal_identity(value.get("uploaded_identity")), "target")
        self._queue_publication_finalization(journal_path, value, target)
        value["phase"] = "committed"
        self.write_media_upload_journal(journal_path, value)
        self._remove_verified(backup, original_identity, "backup")
        self._remove_verified(temporary, temporary_identity, "temporary")
        self._observe(lambda: self.files.remove(journal_path))
        self._observe(lambda: self.files.sync_directory(target.parent))
        self._observe(lambda: self.files.sync_directory(journal_path.parent))
        return True

    def _recover_pending_journal(self, journal_path: Path, *, blocking: bool) -> bool:
        self.execution.checkpoint()
        try:
            return self._recover_journal_with_lock(journal_path, blocking=blocking, require_target_key=True)
        except InterruptedError:
            raise
        except UploadTargetBusy:
            self.execution.checkpoint()
            return False
        except UploadStorageUnavailable:
            return False
        except Exception:
            self.execution.checkpoint()
            logging.getLogger("ab_monitor.uploads").exception(
                "media upload recovery could not finish path=%s", journal_path
            )
            return False

    def _pending_journal_paths(self) -> list[Path]:
        try:
            return self._observe(lambda: self.files.journal_paths(self.media_upload_journal_dir))
        except (FileNotFoundError, UploadStorageUnavailable):
            return []

    def recover_interrupted_media_uploads(self) -> int:
        self.execution.checkpoint()
        journal_paths = self._pending_journal_paths()
        return sum(self._recover_pending_journal(path, blocking=True) for path in journal_paths)

    def retry_interrupted_upload(self, after: str) -> tuple[str, bool]:
        self.execution.checkpoint()
        journal_paths = self._pending_journal_paths()
        if not journal_paths:
            return "", False
        path = next((item for item in journal_paths if item.name > after), journal_paths[0])
        return path.name, self._recover_pending_journal(path, blocking=False)

    @staticmethod
    def _journal_for_target(root: Path, target: Path) -> Path:
        journal_key = hashlib.sha256(str(target).encode("utf-8", errors="strict")).hexdigest()
        return root / ".ab-upload-journals" / f"{journal_key}.json"

    def discard_unjournaled_stage(
        self, target: Path, temporary: Path, expected: tuple[int, int, int, int] | None = None,
    ) -> bool:
        # Once prepared, the journal owns its stage even if installation raises.
        # This is best-effort cleanup of a unique stage, including after a
        # background job lost its lease. No other installer can adopt the stage.
        journal = self._journal_for_target(self.root().resolve(), target)
        pending = journal.exists()
        if pending and self.files.read_journal(journal).get("temporary") == str(temporary):
            return False
        if expected is None:
            return not pending
        try:
            stat_result = temporary.lstat()
        except FileNotFoundError:
            return not pending
        identity = (stat_result.st_dev, stat_result.st_ino, stat_result.st_size, stat_result.st_mtime_ns)
        if not stat.S_ISREG(stat_result.st_mode) or identity != expected or temporary.parent.resolve() != temporary.parent:
            return False
        self.files.remove(temporary)
        return not pending

    def recover_prepared_publication(self, plan: dict[str, Any]) -> bool:
        """Reconcile this session's publication without selecting a new target."""
        target = self.safe_media_journal_path(plan.get("target"))
        stage = self.safe_media_journal_path(plan.get("temporary"))
        expected = self.media_journal_identity(plan.get("temporary_identity"))
        original = self.media_journal_identity(plan.get("original_identity"))
        if expected is None or target == stage or stage.parent != target.parent:
            raise ValueError("上传恢复记录无效")
        with self.media_target_lock(target):
            journal = self._journal_for_target(self._root(), target)
            if journal.exists():
                value = self._read_recovery_journal(journal)
                if (value.get("target") != str(target) or value.get("temporary") != str(stage)
                        or self.media_journal_identity(value.get("temporary_identity")) != expected):
                    raise ValueError("目标文件有其他待恢复操作，已保留文件")
                self._replay_locked_journal(journal, target, value)
            try:
                identity = self.media_file_identity(target)
            except FileNotFoundError:
                identity = None
            if identity == expected:
                return True
            if identity != original:
                raise ValueError("目标文件在上传恢复前已改变，已保留文件")
            if stage.exists():
                if self.media_file_identity(stage) != expected:
                    raise ValueError("上传暂存文件已改变，已保留文件")
                self._observe(lambda: self.files.remove(stage))
            return False

    def install_uploaded_media(
        self,
        target: Path,
        temporary: Path,
        filename: str,
        *,
        torrent_hash: str | None = None,
        validation: dict[str, Any] | None = None,
        binding: UploadBinding | None = None,
        overwrite: bool = True,
        before_publish: Callable[[dict[str, Any]], None] | None = None,
        publication_tasks: Mapping[str, dict[str, Any] | None] | None = None,
        finalization: dict[str, Any] | None = None,
        source_data: bytes | None = None,
        expected_temporary: tuple[int, int, int, int] | None = None,
        expected_original_identity: Any = _UNSET_IDENTITY,
    ) -> dict[str, Any] | None:
        self.execution.checkpoint()
        target = self._constrain(target)
        temporary = self._constrain(temporary)
        if target.parent != temporary.parent:
            raise ValueError("uploaded temporary file must be beside its target")
        if temporary == target:
            raise ValueError("uploaded temporary file and target must be distinct")
        try:
            temporary_identity = self._observe(partial(self._artifact_identity, temporary, "temporary"))
        except FileNotFoundError:
            raise FileNotFoundError("uploaded temporary file disappeared before installation") from None
        if expected_temporary is not None and temporary_identity != expected_temporary:
            raise RuntimeError("media upload temporary changed before file operation")
        self._observe(lambda: self.files.sync_file(temporary))
        with self.media_target_lock(target):
            journal_path = self._journal_for_target(self._root(), target)
            if journal_path.exists():
                self._replay_locked_journal(journal_path, target, self._read_recovery_journal(journal_path))
            if journal_path.exists():
                raise RuntimeError("an unresolved upload transaction already exists for this media file")
            had_target = target.exists()
            if had_target and not overwrite:
                raise ValueError("目标文件已存在")
            if had_target and not target.is_file():
                raise ValueError("media upload target is not a regular file")
            original_identity = self._artifact_identity(target, "target") if had_target else None
            if expected_original_identity is not _UNSET_IDENTITY and original_identity != expected_original_identity:
                raise ValueError("目标文件在上传期间已发生变化，请刷新确认后重试")
            if had_target and binding:
                current = verified_upload_binding(self.manual_uploads().get(manual_upload_key(target)), target)
                if current and current.subscription_id != binding.subscription_id:
                    raise ValueError("目标文件已归属其他订阅，请选择保留副本")
            if had_target and target.stat().st_nlink > 1:
                raise ValueError("hard-linked media cannot be replaced safely")
            backup = target.with_name(f".{target.name}.abupl-backup-{self._observe(self.token)}")
            journal = {
                "version": 1,
                "phase": "prepared",
                "target": str(target),
                "temporary": str(temporary),
                "backup": str(backup),
                "had_target": had_target,
                "original_identity": list(original_identity) if original_identity is not None else None,
                "temporary_identity": list(temporary_identity),
                "publication_tasks": {
                    digest: {key: task.get(key) for key in ("hash", "name", "added_on", "save_path", "content_path")}
                    if task is not None else None
                    for digest, task in (publication_tasks or {}).items()
                },
                "record": {
                    "size": temporary.stat().st_size,
                    "filename": safe_basename(filename),
                    "torrent_hash": (torrent_hash or "").lower().strip(),
                    "validation": validation if isinstance(validation, dict) else {},
                    **({"binding": binding.record(temporary_identity)} if binding else {}),
                },
                "created_at": self._observe(self.clock),
                **({"finalization": finalization} if finalization is not None else {}),
            }
            self._verify_qb_publication(journal)
            if before_publish is not None:
                # The session must know the target and staged inode before the
                # journal becomes visible to the background recovery worker.
                self._observe(lambda: before_publish({
                    key: journal[key] for key in ("target", "temporary", "temporary_identity", "original_identity")
                }))
            self.write_media_upload_journal(journal_path, journal)
            if had_target:
                self._require_artifact(temporary, temporary_identity, "temporary")
                self._publish_verified(target, backup, original_identity, "target")
                self._observe(lambda: self.files.sync_directory(target.parent))
                journal["phase"] = "backed_up"
                self.write_media_upload_journal(journal_path, journal)
            try:
                self._publish_verified(temporary, target, temporary_identity, "temporary")
            except FileExistsError as exc:
                if had_target:
                    raise ValueError("目标文件被其他操作占用，已保留原文件备份与恢复记录") from exc
                # The exclusive syscall did not publish our stage. The other
                # writer owns the destination, so this journal cannot replay.
                self._observe(lambda: self.files.remove(journal_path))
                self._observe(lambda: self.files.sync_directory(journal_path.parent))
                raise ValueError("目标文件已存在") from exc
            self._observe(lambda: self.files.sync_directory(target.parent))
            journal["phase"] = "installed"
            journal["uploaded_identity"] = list(self._require_artifact(target, temporary_identity, "target"))
            self.write_media_upload_journal(journal_path, journal)
            self.replay_media_upload_record(journal, target)
            self._require_artifact(target, temporary_identity, "target")
            job = self._queue_publication_finalization(journal_path, journal, target, source_data)
            journal["phase"] = "committed"
            self.write_media_upload_journal(journal_path, journal)
            self._remove_verified(backup, original_identity, "backup")
            self._observe(lambda: self.files.remove(journal_path))
            self._observe(lambda: self.files.sync_directory(target.parent))
            self._observe(lambda: self.files.sync_directory(journal_path.parent))
            return job

    def write_uploaded_stream(
        self, temporary: Path, content_length: int, stream: Any, *, receipt: UploadStageReceipt | None = None,
    ) -> int:
        temporary = self._constrain(temporary)
        return write_uploaded_stream(temporary, content_length, stream, files=self.files, execution=self.execution, receipt=receipt)


def write_uploaded_stream(
    temporary: Path,
    content_length: int,
    stream: Any,
    *,
    files: UploadFiles | None = None,
    execution: ExecutionControl | None = None,
    receipt: UploadStageReceipt | None = None,
) -> int:
    files = files if files is not None else LocalUploadFiles()
    execution = execution if execution is not None else ContextExternalExecution()

    def observe(operation: Callable[[], _T]) -> _T:
        execution.checkpoint()
        try:
            value = operation()
        except Exception:
            execution.checkpoint()
            raise
        execution.checkpoint()
        return value

    written = 0
    execution.checkpoint()
    with files.open_temporary(temporary) as handle:
        opened = os.fstat(handle.fileno()) if receipt is not None else None
        try:
            remaining = content_length
            while remaining > 0:
                chunk = observe(partial(stream.read, min(1024 * 1024, remaining)))
                if not chunk:
                    break
                observe(partial(handle.write, chunk))
                written += len(chunk)
                remaining -= len(chunk)
            if written != content_length:
                raise OSError(f"upload interrupted: {written}/{content_length}")
            observe(lambda: files.sync_stream(handle))
            if receipt is not None:
                synced = os.fstat(handle.fileno())
                receipt.identity = (synced.st_dev, synced.st_ino, synced.st_size, synced.st_mtime_ns)
        except BaseException:
            if opened is not None:
                # Compare while the original descriptor still pins its inode.
                with contextlib.suppress(OSError, RuntimeError, UploadStorageUnavailable):
                    entry = temporary.lstat()
                    if (
                        temporary.parent.resolve() == temporary.parent
                        and stat.S_ISREG(entry.st_mode)
                        and (entry.st_dev, entry.st_ino) == (opened.st_dev, opened.st_ino)
                    ):
                        files.remove(temporary)
            raise
    return written
