"""Upload entry decisions over installation, finalization and narrow external ports."""

from __future__ import annotations

import contextlib
import hashlib
import re
import secrets
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.files import unique_temp_path
from ..rules.combined_video import combined_span
from ..rules.episodes import safe_episode_number, same_episode_number
from ..rules.paths import (
    ensure_under_directory,
    ensure_under_download_root,
    host_path_from_container,
    safe_basename,
    save_path_matches,
)
from ..rules.sources import format_size
from ..rules.torrent_deletion import qb_task_receipt
from ..rules.torrent_metadata import index_qb_tasks
from .conflicts import UploadConflictService
from .files import UploadStageReceipt
from .finalization import UploadFinalizationService
from .installation import _UNSET_IDENTITY, UploadInstallationService
from .ownership import UploadBinding, qb_finalization_receipt
from .planning import UploadPlanningService
from .ports import UploadEntryQB, UploadPlanningConfiguration, UploadPlanningRSS
from .rules import (
    SUB_EXTENSIONS,
    VIDEO_EXTENSIONS,
    UploadSizeMismatchError,
    choose_torrent_content_entry,
    unique_upload_copy_target,
    upload_size_mismatch,
    validate_torrent_destinations,
    verified_source_torrent,
)
from .session_part import UploadSessionPart

_T = TypeVar("_T")
PreparePublication = Callable[[dict[str, Any], dict[str, Any]], None]
_SPECIAL_FILENAME_RE = re.compile(
    r"(?:^|[\s._\-\[(])(?:SP|OVA|OAD|OAV|NCOP|NCED|SPECIAL)\s*\d*(?=$|[\s._\-\])])",
    re.IGNORECASE,
)


def _parse_strict_bool(value: Any, name: str, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"{name} 必须是布尔值")


def _parse_expected_identity(raw: Any) -> tuple[int, int, int, int] | None:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)) and len(raw) == 4 and all(type(item) is int for item in raw):
        return (raw[0], raw[1], raw[2], raw[3])
    raise ValueError("目标文件身份指纹无效")


def _validate_conflict_policy(raw: Any, *, overwrite: bool, policy_explicit: bool) -> str:
    policy = str(raw if raw is not None else "replace").strip() or "replace"
    if policy not in {"replace", "keep_both"}:
        raise ValueError("冲突策略无效")
    if not overwrite and policy_explicit and policy == "replace":
        raise ValueError("overwrite=false 与 conflict_policy=replace 冲突")
    return policy


def _check_combined_video_replace(
    *,
    target: Path,
    upload_name: str,
    allow_overwrite: bool,
    target_exists: bool,
    episode_kind: str,
    confirm_combined_replace: bool,
    confirm_combined_span: Any,
    expected_target_identity: Any,
    actual_target_identity: tuple[int, int, int, int] | None,
) -> None:
    if not (allow_overwrite and target_exists and episode_kind == "tv"):
        return
    target_span = combined_span(target.name)
    if target_span is None or combined_span(upload_name) == target_span:
        return
    if not confirm_combined_replace:
        raise ValueError(
            f"目标文件 {target.name} 为第 {target_span[0]}–{target_span[1]} 集合并视频，"
            "不能直接使用单集文件覆盖；请保留副本或明确确认替换整个范围"
        )
    if (
        not isinstance(confirm_combined_span, (list, tuple))
        or len(confirm_combined_span) != 2
        or any(type(item) is not int for item in confirm_combined_span)
        or tuple(confirm_combined_span) != target_span
    ):
        raise ValueError("确认替换的剧集范围与当前合并视频不一致")
    if actual_target_identity is None or expected_target_identity != actual_target_identity:
        raise ValueError("目标文件在上传期间已发生变化，请刷新确认后重试")


class UploadExecutionService:
    def __init__(
        self,
        *,
        configuration: Callable[[], UploadPlanningConfiguration],
        qb: Callable[[], UploadEntryQB],
        rss: Callable[[], UploadPlanningRSS],
        planning: UploadPlanningService,
        installation: UploadInstallationService,
        finalization: UploadFinalizationService,
        conflicts: UploadConflictService,
        status: Callable[[int], dict[str, Any] | None],
        ab_row: Callable[[int], dict[str, Any]],
        candidates: Callable[[dict[str, Any], float, str], list[dict[str, Any]]],
        execution: ExecutionControl | None = None,
    ) -> None:
        self._configuration, self._qb, self._rss = configuration, qb, rss
        self.planning, self.installation, self.finalization, self.conflicts = (
            planning,
            installation,
            finalization,
            conflicts,
        )
        self._status, self._ab_row, self._candidates = status, ab_row, candidates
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

    @property
    def settings(self) -> UploadPlanningConfiguration:
        return self._observe(self._configuration)

    def _torrents(self) -> list[dict[str, Any]]:
        return self._observe(lambda: self._observe(self._qb).torrents())

    @staticmethod
    def _finalization_receipts(
        hashes: list[str], inventory: Iterable[dict[str, Any]], *,
        target: Path, identity: tuple[int, int, int, int],
    ) -> dict[str, Any]:
        tasks = index_qb_tasks(inventory)
        receipts = {}
        for digest in hashes:
            task = tasks.get(digest)
            if task is None or str(task.get("hash") or "").lower() != digest:
                continue
            receipt = qb_finalization_receipt({
                **task, "media": {"path": str(target), "identity": list(identity)},
            })
            if receipt is not None:
                receipts[digest] = receipt
        return receipts

    def _capture_added_task(
        self, finalize: dict[str, Any], tag: str, target: Path, identity: tuple[int, int, int, int],
    ) -> None:
        try:
            tagged = [
                row for row in self._torrents()
                if tag in {value.strip() for value in str(row.get("tags") or "").split(",")}
            ]
            receipts = self._finalization_receipts(
                finalize.get("torrent_hashes") or [], tagged, target=target, identity=identity,
            )
            if not receipts:
                return
            finalize["expected_tasks"] = receipts
            self.clear_source_tag(tag)
        except InterruptedError:
            raise
        except Exception:
            self.execution.checkpoint()
            # A missing receipt keeps the worker from adopting a replacement.

    def clear_source_tag(self, tag: str) -> None:
        if not re.fullmatch(r"aniplayer-upload-[0-9a-f]{24}", tag):
            return
        try:
            self._observe(lambda: self._observe(self._qb).delete_tag_definition(tag))
        except InterruptedError:
            raise
        except Exception:
            self.execution.checkpoint()

    def register_publication_source(
        self, target: Path, receipt: dict[str, Any], identity: tuple[int, int, int, int], data: bytes | None,
    ) -> dict[str, Any]:
        registration = receipt["registration"]
        digest, = receipt["torrent_hashes"]
        directory = receipt["save_path"]
        save_root = self._host_path(directory)
        if save_root is None:
            raise ValueError("上传所属的 qB 保存目录已不可解析")
        self._directory_path(save_root, target, "torrent content path escapes this bangumi save directory")
        tag = registration["tag"]
        expected = (receipt.get("expected_tasks") or {}).get(digest)
        if expected is None and (not isinstance(tag, str) or not re.fullmatch(r"aniplayer-upload-[0-9a-f]{24}", tag)):
            raise ValueError("上传来源缺少可确认的 qB 任务身份")

        def inspect_task() -> dict[str, Any] | None:
            inventory = index_qb_tasks(self._torrents())
            row = inventory.get(digest)
            if row is None:
                if digest in inventory or expected is not None:
                    raise ValueError("无法确认上传来源对应的 qB 任务")
                return None
            if str(row.get("hash") or "").lower() != digest or self._host_path(row.get("save_path")) != save_root:
                raise ValueError("上传来源的 qB 任务或保存目录已变化")
            if expected is not None:
                if qb_task_receipt(row) != qb_task_receipt(expected):
                    raise ValueError("上传来源的 qB 任务已被替换")
            elif not tag or tag not in {value.strip() for value in str(row.get("tags") or "").split(",")}:
                raise ValueError("同哈希 qB 任务不属于本次来源上传")
            return row

        task = inspect_task()
        if task is None or (expected is not None and self._source_metadata_incomplete(task)):
            data = data if data is not None else self._source_bytes(registration["url"])
            if hashlib.sha256(data).hexdigest() != registration["digest"]:
                raise ValueError("种子内容在上传恢复前已改变")
            _, entries = verified_source_torrent(data, registration["url"], digest)
            self._observe(lambda: validate_torrent_destinations(self.settings, save_root, entries))
            # Fetching a torrent may take a while. Re-read task ownership before add.
            task = inspect_task()
            if task is None or (expected is not None and self._source_metadata_incomplete(task)):
                if task is not None:
                    self.finalization.require_tasks_paused_for_publication({digest: task})
                if not target.is_file() or self.media_file_identity(target) != identity:
                    raise ValueError("目标文件在恢复做种前已改变，已保留文件")
                self._add_torrent(data, registration["name"], directory, info_hash=digest, tag=tag if task is None else None)
                task = inspect_task()
                for _ in range(4):
                    if task is not None and not self._source_metadata_incomplete(task):
                        break
                    self._observe(lambda: self.execution.wait(0.25))
                    task = inspect_task()
        if not target.is_file() or self.media_file_identity(target) != identity:
            raise ValueError("目标文件在恢复做种前已改变，已保留文件")
        if task is None or self._source_metadata_incomplete(task):
            raise ValueError("qB 尚未确认上传来源，已保留文件等待恢复")
        content = self._host_path(task.get("content_path"))
        if content != target and content not in target.parents:
            raise ValueError("上传来源的 qB 任务使用其他媒体路径")
        confirmed = self._finalization_receipts([digest], [task], target=target, identity=identity)
        if not confirmed:
            raise ValueError("qB 尚未确认上传来源，已保留文件等待恢复")
        return {
            **{key: value for key, value in receipt.items() if key != "registration"},
            "expected_tasks": confirmed,
            "source_tag": tag,
        }

    @staticmethod
    def _source_metadata_incomplete(task: dict[str, Any]) -> bool:
        return (
            "metadl" in str(task.get("state") or "").lower()
            or int(task.get("total_size") or task.get("size") or 0) <= 0
            or not str(task.get("content_path") or "").strip()
        )

    def _source_bytes(self, url: str) -> bytes:
        provider = self._observe(self._rss)
        purpose = self._observe(lambda: provider.registered_purpose(url))
        return self._observe(lambda: provider.fetch_bytes(url, purpose=purpose))

    def _add_torrent(
        self, data: bytes, name: str, save_path: str, *, info_hash: str | None = None, tag: str | None = None,
    ) -> bool:
        response = self._observe(lambda: self._observe(self._qb).add_torrent_bytes(data, name, save_path, tag=tag))
        if "fail" not in str(response or "").strip().lower():
            return True
        target = str(save_path or "").rstrip("/")
        existing = info_hash and any(
            str(item.get("hash") or "").lower() == info_hash
            and str(item.get("save_path") or "").rstrip("/") == target
            for item in self._torrents()
        )
        if existing:
            return False
        raise ValueError("qB 拒绝了该种子任务（可能参数无效或保存路径不可用）")

    def _host_path(self, value: str | None) -> Path | None:
        return self._observe(lambda: host_path_from_container(self.settings, value))

    def _target_path(self, target: Path) -> Path:
        return self._observe(lambda: ensure_under_download_root(self.settings, target))

    def _directory_path(self, base: Path, target: Path, message: str) -> Path:
        return self._observe(lambda: ensure_under_directory(base, target, message))

    def _copy_target(self, target: Path, filename: str) -> Path:
        return self._observe(lambda: unique_upload_copy_target(self.settings, target, filename))

    @staticmethod
    def _ensure_target_type(target: Path, upload_suffix: str) -> None:
        """A subtitle must never replace a video path (or vice versa)."""
        target_suffix = target.suffix.lower()
        if target_suffix in VIDEO_EXTENSIONS and upload_suffix not in VIDEO_EXTENSIONS:
            raise ValueError("字幕文件不能覆盖视频文件；请上传同类型文件")
        if target_suffix in SUB_EXTENSIONS and upload_suffix not in SUB_EXTENSIONS:
            raise ValueError("视频文件不能覆盖字幕文件；请上传同类型文件")

    def _exists(self, path: Path) -> bool:
        return self._observe(path.exists)

    def _is_file(self, path: Path) -> bool:
        return self._observe(path.is_file)

    def _make_directory(self, path: Path) -> None:
        self.installation.ensure_media_directory(path)

    def _temporary(self, target: Path) -> Path:
        return self._observe(lambda: unique_temp_path(target, suffix=".part"))

    def _write_input(
        self, temporary: Path, content_length: int, stream: Any, staged: Path | UploadSessionPart | None, receipt: UploadStageReceipt,
    ) -> tuple[int, tuple[int, int, int, int]]:
        if staged is None:
            written = self.write_uploaded_stream(temporary, content_length, stream, receipt=receipt)
        else:
            # The session retains its bytes until installation and downloader setup succeed.
            with staged.open("rb") as source:
                if staged.stat().st_size != content_length:
                    raise ValueError("分片汇总文件与声明大小不一致，请重新上传")
                written = self.write_uploaded_stream(temporary, content_length, source, receipt=receipt)
        if receipt.identity is None:
            raise RuntimeError("could not confirm the written upload stage")
        return written, receipt.identity

    @staticmethod
    def _consume_staged(staged: Path | UploadSessionPart | None) -> None:
        if staged is not None:
            with contextlib.suppress(OSError):
                if isinstance(staged, UploadSessionPart):
                    staged.discard()
                else:
                    staged.unlink(missing_ok=True)

    def ensure_targets_available(self, hashes: Iterable[str]) -> None:
        self._observe(lambda: self.conflicts.ensure_available(hashes))

    def source_upload_context(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        return self._observe(lambda: self.planning.source_upload_context(payload))

    def status_item_by_id(self, identifier: int) -> dict[str, Any] | None:
        return self._observe(lambda: self._status(identifier))

    def ab_bangumi_row(self, identifier: int) -> dict[str, Any]:
        return self._observe(lambda: self._ab_row(identifier))

    def video_candidates_for_item(
        self, item: dict[str, Any], episode: float, episode_kind: str
    ) -> list[dict[str, Any]]:
        return self._observe(lambda: self._candidates(item, episode, episode_kind))

    def write_uploaded_stream(
        self, temporary: Path, length: int, stream: Any, *, receipt: UploadStageReceipt | None = None,
    ) -> int:
        return self._observe(lambda: self.installation.write_uploaded_stream(temporary, length, stream, receipt=receipt))

    def media_file_identity(self, target: Path) -> tuple[int, int, int, int]:
        return self.finalization.media_file_identity(target)

    def _abort_install(
        self, target: Path, temporary: Path, changed: dict[str, dict[str, Any]],
        existed: bool, identity: tuple[int, int, int, int] | None,
        temporary_identity: tuple[int, int, int, int] | None,
    ) -> None:
        try:
            safe_to_resume = self.installation.discard_unjournaled_stage(target, temporary, temporary_identity)
        except Exception:
            # An unreadable journal is also an unresolved transaction.
            return
        if safe_to_resume and changed:
            self.finalization.resume_qb_if_media_unchanged((), target, existed, identity, changed=changed)

    def _episode_replacement_tasks(self, hashes: list[str], target: Path) -> dict[str, dict[str, Any]]:
        inventory = index_qb_tasks(self._torrents())
        result = {}
        for digest in hashes:
            if digest in inventory and inventory[digest] is None:
                raise ValueError("种子标识对应多个 qB 任务，请先核对任务归属")
            row = inventory.get(digest)
            if not row:
                continue
            content = self._host_path(row.get("content_path"))
            if content is None:
                save = self._host_path(row.get("save_path"))
                if save is None or save in target.parents:
                    raise ValueError("无法确认该集 qB 任务使用的文件")
            elif content == target or content in target.parents:
                primary = str(row["hash"]).lower()
                result[primary] = row
        return result

    @staticmethod
    def _publication_finalization(
        result: dict[str, Any], user: dict[str, Any] | None, title: str, *, receipt_id: str = "",
    ) -> dict[str, Any] | None:
        finalize = result["_qb_finalize"]
        if not user or not user.get("id") or not finalize["torrent_hashes"]:
            return None
        return {
            **finalize,
            "id": receipt_id or f"publication-{secrets.token_hex(16)}",
            "user": {"id": str(user["id"]), "username": str(user.get("username") or "")},
            "title": title[:120],
            **({"resumable": True} if receipt_id else {}),
        }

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
        return self._observe(
            lambda: self.installation.install_uploaded_media(
                target, temporary, filename, torrent_hash=torrent_hash, validation=validation, overwrite=overwrite,
                binding=binding, before_publish=before_publish, publication_tasks=publication_tasks,
                finalization=finalization, source_data=source_data, expected_temporary=expected_temporary,
                expected_original_identity=expected_original_identity,
            )
        )

    def upload_for_torrent(
        self,
        torrent_hash: str,
        filename: str,
        content_length: int,
        stream: Any = None,
        overwrite: bool = True,
        confirm_size_mismatch: bool = False,
        conflict_policy: str = "replace",
        validation: dict[str, Any] | None = None,
        staged: Path | UploadSessionPart | None = None,
        consume_staged: bool = True,
        prepare_publication: PreparePublication | None = None,
        finalization_user: dict[str, Any] | None = None,
        confirm_combined_replace: bool = False,
        confirm_combined_span: Any = None,
        expected_target_identity: Any = _UNSET_IDENTITY,
        expected_target_path: str | None = None,
        require_target_snapshot: bool = False,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        if not isinstance(confirm_combined_replace, bool):
            raise ValueError("confirm_combined_replace 必须是布尔值")
        if conflict_policy not in {"replace", "keep_both"}:
            raise ValueError("冲突策略无效")
        torrent_hash = (torrent_hash or "").lower().strip()
        if not re.fullmatch("[a-f0-9]{40}", torrent_hash):
            raise ValueError("qB hash 无效")
        self.ensure_targets_available([torrent_hash])
        if content_length <= 0:
            raise ValueError("上传文件为空")
        if content_length > self.settings.upload_max_bytes:
            raise ValueError(f"上传文件超过限制: {format_size(self.settings.upload_max_bytes)}")
        upload_name = safe_basename(filename)
        upload_suffix = Path(upload_name).suffix.lower()
        if upload_suffix not in VIDEO_EXTENSIONS and upload_suffix not in SUB_EXTENSIONS:
            raise ValueError("只允许上传常见视频或字幕文件")
        torrents = self._torrents()
        qb = next((item for item in torrents if (item.get("hash") or "").lower() == torrent_hash), None)
        if not qb:
            raise ValueError("qB 中找不到对应任务")
        content_path = qb.get("content_path") or qb.get("save_path")
        host_content_path = self._host_path(content_path)
        if not host_content_path:
            raise ValueError("无法解析 qB 内容路径")
        if host_content_path.suffix.lower() in VIDEO_EXTENSIONS or host_content_path.suffix.lower() in SUB_EXTENSIONS:
            target = host_content_path
            expected_size = int(qb.get("size") or 0)
        else:
            target = host_content_path / upload_name
            expected_size = 0
        target = self._target_path(target)
        self._ensure_target_type(target, upload_suffix)
        exact_qb_target = target
        keep_both = conflict_policy == "keep_both"
        if keep_both and self._exists(target):
            target = self._copy_target(target, upload_name)
        if upload_size_mismatch(expected_size, content_length) and (not confirm_size_mismatch):
            raise UploadSizeMismatchError(expected_size, content_length, target.name)
        if self._exists(target) and (not overwrite):
            raise ValueError("目标文件已存在")
        self._make_directory(target.parent)
        tmp = self._temporary(target)
        changed: dict[str, dict[str, Any]] = {}
        existed_before = self._exists(target)
        identity_before = self.media_file_identity(target) if self._is_file(target) else None
        allow_overwrite = bool(overwrite and not keep_both)
        if not keep_both:
            if require_target_snapshot and expected_target_identity is _UNSET_IDENTITY and existed_before:
                raise ValueError("缺少上传前的目标版本快照，无法安全覆盖，请刷新确认后重试")
            if expected_target_path is not None and str(target) != expected_target_path:
                raise ValueError("目标文件在上传期间已发生变化，请刷新确认后重试")
        _check_combined_video_replace(
            target=target,
            upload_name=upload_name,
            allow_overwrite=allow_overwrite,
            target_exists=existed_before,
            episode_kind="tv",
            confirm_combined_replace=confirm_combined_replace,
            confirm_combined_span=confirm_combined_span,
            expected_target_identity=expected_target_identity,
            actual_target_identity=identity_before,
        )
        effective_expected_identity = (
            identity_before if keep_both or expected_target_identity is _UNSET_IDENTITY else expected_target_identity
        )
        stage_receipt = UploadStageReceipt()
        try:
            written, temporary_identity = self._write_input(tmp, content_length, stream, staged, stage_receipt)
            tasks = {torrent_hash: qb} if target == exact_qb_target else {}
            finalize_hashes = self.finalization.pause_qb_tasks_for_media_replace(tasks, expected=tasks, changed=changed)
            result: dict[str, Any] = {
                "ok": True,
                "hash": torrent_hash,
                "torrent": qb.get("name"),
                "target": str(target),
                "size": written,
                "kept_copy": target != exact_qb_target,
                "qb_warnings": [],
                "_qb_finalize": {
                    "torrent_hashes": finalize_hashes, "save_path": "", "reannounce": False,
                    "expected_tasks": self._finalization_receipts(
                        finalize_hashes, [qb], target=target, identity=temporary_identity,
                    ),
                },
                "message": "上传完成，已保留为副本；qB 原任务不会因此校验为 100%"
                if target != exact_qb_target
                else "文件已安全落盘，qB 校验已转入后台任务",
            }
            job = self.install_uploaded_media(
                target, tmp, upload_name, torrent_hash=torrent_hash, validation=validation, overwrite=allow_overwrite,
                before_publish=partial(prepare_publication, result) if prepare_publication is not None else None,
                publication_tasks=tasks, expected_temporary=temporary_identity,
                expected_original_identity=effective_expected_identity,
                finalization=self._publication_finalization(result, finalization_user, str(result.get("torrent") or filename)),
            )
            if job is not None:
                result["_qb_finalize_job"] = job
        except Exception:
            self._abort_install(target, tmp, changed, existed_before, identity_before, stage_receipt.identity)
            raise
        if consume_staged:
            self._consume_staged(staged)
        return result

    def upload_for_source(
        self,
        payload: dict[str, Any],
        filename: str,
        content_length: int,
        stream: Any = None,
        overwrite: bool = True,
        confirm_size_mismatch: bool = False,
        conflict_policy: str = "replace",
        validation: dict[str, Any] | None = None,
        staged: Path | UploadSessionPart | None = None,
        consume_staged: bool = True,
        prepare_publication: PreparePublication | None = None,
        finalization_user: dict[str, Any] | None = None,
        finalization_id: str = "",
        confirm_combined_replace: bool = False,
        confirm_combined_span: Any = None,
        expected_target_identity: Any = _UNSET_IDENTITY,
        expected_target_path: str | None = None,
        require_target_snapshot: bool = False,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        if not isinstance(confirm_combined_replace, bool):
            raise ValueError("confirm_combined_replace 必须是布尔值")
        if conflict_policy not in {"replace", "keep_both"}:
            raise ValueError("冲突策略无效")
        if content_length <= 0:
            raise ValueError("上传文件为空")
        if content_length > self.settings.upload_max_bytes:
            raise ValueError(f"上传文件超过限制: {format_size(self.settings.upload_max_bytes)}")
        upload_name = safe_basename(filename)
        upload_suffix = Path(upload_name).suffix.lower()
        if upload_suffix not in VIDEO_EXTENSIONS and upload_suffix not in SUB_EXTENSIONS:
            raise ValueError("只允许上传常见视频或字幕文件")
        source, ab = self.source_upload_context(payload)
        save_path = ab.get("save_path")
        if not save_path:
            raise ValueError("找不到对应 AB 保存路径")
        host_save_path = self._host_path(save_path)
        if not host_save_path:
            raise ValueError("无法解析 AB 保存路径")
        source_url = source.get("url") or ""
        if not source_url:
            raise ValueError("上传做种需要 .torrent 来源")
        torrent_bytes = self._source_bytes(source_url)
        info_hash, entries = verified_source_torrent(torrent_bytes, source_url, source.get("hash"))
        content_entry = choose_torrent_content_entry(entries, upload_name)
        content_path = str(content_entry.get("path") or "")
        expected_size = int(content_entry.get("size") or 0)
        target = self._target_path(host_save_path / content_path)
        target = self._directory_path(
            host_save_path, target, "torrent content path escapes this bangumi save directory"
        )
        self._ensure_target_type(target, upload_suffix)
        exact_qb_target = target
        keep_both = conflict_policy == "keep_both"
        if keep_both and self._exists(target):
            target = self._copy_target(target, upload_name)
        if upload_size_mismatch(expected_size, content_length) and (not confirm_size_mismatch):
            raise UploadSizeMismatchError(expected_size, content_length, target.name)
        if self._exists(target) and (not overwrite):
            raise ValueError("目标文件已存在")
        seed_target = target == exact_qb_target
        self._observe(lambda: validate_torrent_destinations(
            self.settings, host_save_path, entries if seed_target else [content_entry],
        ))
        self.ensure_targets_available([info_hash])
        existing_qb = None
        changed: dict[str, dict[str, Any]] = {}
        if seed_target:
            existing_qb = next(
                (item for item in self._torrents() if (item.get("hash") or "").lower() == info_hash), None
            )
            if existing_qb and not self._observe(
                lambda: save_path_matches(self.settings, existing_qb.get("save_path"), save_path)
            ):
                raise ValueError("同一个种子已在另一个保存目录中，请先核对 qB 任务归属")
        self._make_directory(target.parent)
        tmp = self._temporary(target)
        existed_before = self._exists(target)
        identity_before = self.media_file_identity(target) if self._is_file(target) else None
        allow_overwrite = bool(overwrite and not keep_both)
        if not keep_both:
            if require_target_snapshot and expected_target_identity is _UNSET_IDENTITY and existed_before:
                raise ValueError("缺少上传前的目标版本快照，无法安全覆盖，请刷新确认后重试")
            if expected_target_path is not None and str(target) != expected_target_path:
                raise ValueError("目标文件在上传期间已发生变化，请刷新确认后重试")
        _check_combined_video_replace(
            target=target,
            upload_name=upload_name,
            allow_overwrite=allow_overwrite,
            target_exists=existed_before,
            episode_kind="tv",
            confirm_combined_replace=confirm_combined_replace,
            confirm_combined_span=confirm_combined_span,
            expected_target_identity=expected_target_identity,
            actual_target_identity=identity_before,
        )
        effective_expected_identity = (
            identity_before if keep_both or expected_target_identity is _UNSET_IDENTITY else expected_target_identity
        )
        stage_receipt = UploadStageReceipt()
        try:
            written, temporary_identity = self._write_input(tmp, content_length, stream, staged, stage_receipt)
            tasks = {info_hash: existing_qb} if existing_qb else {}
            self.finalization.pause_qb_tasks_for_media_replace(tasks, expected=tasks, changed=changed)
            metadata_incomplete = bool(existing_qb and self._source_metadata_incomplete(existing_qb))
            needs_source = seed_target and (not existing_qb or metadata_incomplete)
            torrent_name = Path(urllib.parse.urlparse(source_url).path).name or f"{info_hash or 'source'}.torrent"
            finalize_hashes = [info_hash] if info_hash and seed_target else []
            result: dict[str, Any] = {
                "ok": True,
                "hash": info_hash,
                "title": source.get("name"),
                "save_path": save_path,
                "target": str(target),
                "size": written,
                "source_type": source.get("source_type"),
                "metadata_repaired": metadata_incomplete,
                "kept_copy": target != exact_qb_target,
                "qb_warnings": [],
                "_qb_finalize": {
                    "torrent_hashes": finalize_hashes, "save_path": save_path, "reannounce": True,
                    "expected_tasks": self._finalization_receipts(
                        finalize_hashes, [existing_qb] if existing_qb else [], target=target, identity=temporary_identity,
                    ),
                },
                "message": "上传完成，已保留为副本；qB 原任务不会因此校验为 100%"
                if target != exact_qb_target
                else "文件已按种子元数据安全落盘，qB 校验与恢复做种已转入后台任务",
            }

            registration_tag = f"aniplayer-upload-{secrets.token_hex(12)}" if needs_source and not existing_qb else None
            registration = {
                "url": source_url, "name": torrent_name,
                "digest": hashlib.sha256(torrent_bytes).hexdigest(), "tag": registration_tag,
            } if needs_source else None
            receipt = self._publication_finalization(
                result, finalization_user, str(result.get("title") or filename), receipt_id=finalization_id,
            )
            recovery_result = result
            if registration is not None:
                if receipt is not None:
                    receipt["registration"] = registration
                else:
                    recovery_result = {**result, "_source_registration": registration}
            job = self.install_uploaded_media(
                target, tmp, upload_name, torrent_hash=info_hash, validation=validation, overwrite=allow_overwrite,
                binding=UploadBinding.from_record({"subscription_id": ab.get("id")}),
                before_publish=partial(prepare_publication, recovery_result) if prepare_publication is not None else None,
                publication_tasks={info_hash: None} if receipt and registration_tag else tasks,
                finalization=receipt, source_data=torrent_bytes if registration and receipt else None,
                expected_temporary=temporary_identity,
                expected_original_identity=effective_expected_identity,
            )
            if job is not None:
                result["_qb_finalize_job"] = job
        except Exception:
            self._abort_install(target, tmp, changed, existed_before, identity_before, stage_receipt.identity)
            raise
        if needs_source and receipt is None:
            with self.installation.media_target_lock(target):
                if not target.is_file() or self.media_file_identity(target) != temporary_identity:
                    raise ValueError("目标文件在提交做种前已改变，已保留文件")
                self._observe(lambda: validate_torrent_destinations(self.settings, host_save_path, entries))
                created = self._add_torrent(torrent_bytes, torrent_name, save_path, info_hash=info_hash, tag=registration_tag)
                if created and registration_tag:
                    self._capture_added_task(result["_qb_finalize"], registration_tag, target, temporary_identity)
        if consume_staged:
            self._consume_staged(staged)
        return result

    def upload_for_episode_file(
        self,
        bangumi_id: int,
        episode: float,
        filename: str,
        content_length: int,
        stream: Any = None,
        conflict_policy: str = "replace",
        validation: dict[str, Any] | None = None,
        staged: Path | UploadSessionPart | None = None,
        consume_staged: bool = True,
        prepare_publication: PreparePublication | None = None,
        episode_kind: str = "tv",
        finalization_user: dict[str, Any] | None = None,
        overwrite: bool = True,
        episode_kind_explicit: bool = True,
        confirm_combined_replace: bool = False,
        confirm_combined_span: Any = None,
        expected_target_identity: Any = _UNSET_IDENTITY,
        expected_target_path: str | None = None,
        require_target_snapshot: bool = False,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        """Land a locally supplied episode even when no torrent source exists."""
        if not isinstance(confirm_combined_replace, bool):
            raise ValueError("confirm_combined_replace 必须是布尔值")
        number = safe_episode_number(episode)
        if number is None or episode_kind not in {"tv", "sp"}:
            raise ValueError("上传目标集数或类型无效")
        if conflict_policy not in {"replace", "keep_both"}:
            raise ValueError("冲突策略无效")
        episode = int(number) if number.is_integer() else number
        if content_length <= 0:
            raise ValueError("上传文件为空")
        if content_length > self.settings.upload_max_bytes:
            raise ValueError(f"上传文件超过限制: {format_size(self.settings.upload_max_bytes)}")
        upload_name = safe_basename(filename)
        if Path(upload_name).suffix.lower() not in VIDEO_EXTENSIONS:
            raise ValueError("批量本地换源只允许上传常见视频文件")
        item = self.status_item_by_id(int(bangumi_id))
        if not item:
            raise ValueError("状态缓存中找不到该番剧")
        status_key = "special_episode_statuses" if episode_kind == "sp" else "episode_statuses"
        episode_row: dict[str, Any] = next(
            (row for row in item.get(status_key) or []
             if str(row.get("episode_kind") or episode_kind) == episode_kind
             and same_episode_number(row.get("episode"), episode)),
            {},
        )
        ab = self.ab_bangumi_row(int(bangumi_id))
        host_save_path = self._host_path(ab.get("save_path"))
        if not host_save_path:
            raise ValueError("无法解析订阅保存目录")
        host_save_path = self._target_path(host_save_path)
        existing = self.video_candidates_for_item(item, episode, episode_kind)
        if conflict_policy == "replace" and existing:
            if not overwrite:
                raise ValueError("目标文件已存在且当前请求禁止覆盖")
            if not episode_kind_explicit:
                sp_candidates = self.video_candidates_for_item(item, episode, "sp")
                if sp_candidates or _SPECIAL_FILENAME_RE.search(Path(upload_name).stem):
                    raise ValueError("正片与特别篇存在同集号歧义，请明确指定 episode_kind 后再覆盖")
            target = Path(existing[0]["path"])
        else:
            target = host_save_path / upload_name
            if self._exists(target):
                if conflict_policy == "keep_both":
                    target = self._copy_target(target, upload_name)
                elif not overwrite:
                    raise ValueError("目标文件已存在且当前请求禁止覆盖")
                else:
                    target = self._copy_target(target, upload_name)
            elif conflict_policy == "keep_both":
                target = self._copy_target(target, upload_name)
        target = self._directory_path(host_save_path, target, "upload target escapes this bangumi save directory")
        target = self._target_path(target)
        self._make_directory(target.parent)
        tmp = self._temporary(target)
        episode_hashes = [
            str(row.get("hash") or "").strip().lower()
            for row in episode_row.get("qb_tasks") or [] if isinstance(row, dict)
        ]
        self.ensure_targets_available(episode_hashes)
        changed: dict[str, dict[str, Any]] = {}
        existed_before = self._exists(target)
        identity_before = self.media_file_identity(target) if self._is_file(target) else None
        keep_both = conflict_policy == "keep_both"
        allow_overwrite = bool(overwrite and not keep_both and existing)
        if not keep_both:
            if require_target_snapshot and expected_target_identity is _UNSET_IDENTITY and existed_before:
                raise ValueError("缺少上传前的目标版本快照，无法安全覆盖，请刷新确认后重试")
            if expected_target_path is not None and str(target) != expected_target_path:
                raise ValueError("目标文件在上传期间已发生变化，请刷新确认后重试")
        _check_combined_video_replace(
            target=target,
            upload_name=upload_name,
            allow_overwrite=allow_overwrite,
            target_exists=existed_before,
            episode_kind=episode_kind,
            confirm_combined_replace=confirm_combined_replace,
            confirm_combined_span=confirm_combined_span,
            expected_target_identity=expected_target_identity,
            actual_target_identity=identity_before,
        )
        effective_expected_identity = (
            identity_before if keep_both or expected_target_identity is _UNSET_IDENTITY else expected_target_identity
        )
        stage_receipt = UploadStageReceipt()
        try:
            tasks = (
                self._episode_replacement_tasks(episode_hashes, target)
                if allow_overwrite and existed_before and episode_hashes else {}
            )
            written, temporary_identity = self._write_input(tmp, content_length, stream, staged, stage_receipt)
            paused = self.finalization.pause_qb_tasks_for_media_replace(tasks, expected=tasks, changed=changed)
            result: dict[str, Any] = {
                "ok": True,
                "bangumi_id": int(bangumi_id),
                "episode": episode,
                "target": str(target),
                "size": written,
                "seeded": False,
                "qb_warnings": [],
                "_qb_finalize": {
                    "torrent_hashes": paused, "save_path": "", "reannounce": False,
                    "expected_tasks": self._finalization_receipts(
                        paused, tasks.values(), target=target, identity=temporary_identity,
                    ),
                },
                "message": "本地文件已安全落盘，qB 校验已转入后台任务。"
                if paused
                else "本地文件已安全落盘；该集没有可用种子来源，因此未自动创建 qB 做种任务。",
            }
            job = self.install_uploaded_media(
                target, tmp, upload_name, validation=validation, overwrite=allow_overwrite,
                binding=UploadBinding.from_record({
                    "subscription_id": ab.get("id"), "episode": episode, "episode_kind": episode_kind,
                }),
                before_publish=partial(prepare_publication, result) if prepare_publication is not None else None,
                publication_tasks=tasks, expected_temporary=temporary_identity,
                expected_original_identity=effective_expected_identity,
                finalization=self._publication_finalization(result, finalization_user, f"第 {episode} 集 · {filename}"),
            )
            if job is not None:
                result["_qb_finalize_job"] = job
        except Exception:
            self._abort_install(target, tmp, changed, existed_before, identity_before, stage_receipt.identity)
            raise
        if consume_staged:
            self._consume_staged(staged)
        return result

    @staticmethod
    def target_binding_for_intent(intent: dict[str, Any]) -> dict[str, Any] | None:
        """Extract canonical target selector fields used to bind a resumable upload session."""
        if not isinstance(intent, dict):
            return None
        mode = str(intent.get("mode") or "").strip()
        if mode == "episode":
            bangumi_id = int(intent.get("bangumi_id") or 0)
            number = safe_episode_number(intent.get("episode"))
            episode_kind = str(intent.get("episode_kind") or "tv").strip().lower() or "tv"
            if bangumi_id <= 0 or number is None or episode_kind not in {"tv", "sp"}:
                return None
            ep = int(number) if number.is_integer() else number
            return {"mode": "episode", "bangumi_id": bangumi_id, "episode": ep, "episode_kind": episode_kind}
        if mode == "hash":
            torrent_hash = str(intent.get("hash") or "").lower().strip()
            if not re.fullmatch("[a-f0-9]{40}", torrent_hash):
                return None
            return {"mode": "hash", "hash": torrent_hash}
        if mode == "source":
            binding: dict[str, Any] = {
                "mode": "source",
                "source_url": str(intent.get("source_url") or ""),
                "source_hash": str(intent.get("source_hash") or "").lower().strip(),
            }
            for key in ("torrent_id", "bangumi_id", "episode"):
                raw = intent.get(key)
                if raw not in (None, "", 0):
                    try:
                        binding[key] = int(str(raw))
                    except (TypeError, ValueError):
                        return None
            return binding
        return None

    def snapshot_target_identity(self, intent: dict[str, Any], filename: str = "") -> dict[str, Any] | None:
        """Capture the real target path & current identity (or explicit absence) at upload creation."""
        binding = self.target_binding_for_intent(intent)
        if binding is None:
            return None
        mode = binding["mode"]
        upload_name = safe_basename(filename) if filename else ""
        try:
            target: Path | None = None
            if mode == "episode":
                item = self.status_item_by_id(int(binding["bangumi_id"]))
                if not item:
                    return {"present": False, "binding": binding}
                existing = self.video_candidates_for_item(item, binding["episode"], binding["episode_kind"])
                ab = self.ab_bangumi_row(int(binding["bangumi_id"]))
                host_save_path = self._host_path(ab.get("save_path"))
                if not host_save_path:
                    return {"present": False, "binding": binding}
                host_save_path = self._target_path(host_save_path)
                if existing:
                    candidate = Path(existing[0]["path"])
                elif upload_name:
                    candidate = host_save_path / upload_name
                else:
                    return {"present": True, "binding": binding, "target": None, "identity": None}
                target = self._target_path(
                    self._directory_path(host_save_path, candidate, "upload target escapes this bangumi save directory")
                )
            elif mode == "hash":
                qb = next(
                    (item for item in self._torrents() if (item.get("hash") or "").lower() == binding["hash"]),
                    None,
                )
                if not qb:
                    return {"present": False, "binding": binding}
                content_path = qb.get("content_path") or qb.get("save_path")
                host_content_path = self._host_path(content_path)
                if not host_content_path:
                    return {"present": False, "binding": binding}
                if host_content_path.suffix.lower() in VIDEO_EXTENSIONS or host_content_path.suffix.lower() in SUB_EXTENSIONS:
                    candidate = host_content_path
                elif upload_name:
                    candidate = host_content_path / upload_name
                else:
                    return {"present": False, "binding": binding}
                target = self._target_path(candidate)
            elif mode == "source":
                if not upload_name:
                    return {"present": False, "binding": binding}
                payload = {k: v for k, v in binding.items() if k != "mode"}
                source, ab = self.source_upload_context(payload)
                host_save_path = self._host_path(ab.get("save_path"))
                source_url = source.get("url") or ""
                if not host_save_path or not source_url:
                    return {"present": False, "binding": binding}
                torrent_bytes = self._source_bytes(source_url)
                _info_hash, entries = verified_source_torrent(torrent_bytes, source_url, source.get("hash"))
                content_entry = choose_torrent_content_entry(entries, upload_name)
                content_path = str(content_entry.get("path") or "")
                target = self._directory_path(
                    host_save_path,
                    self._target_path(host_save_path / content_path),
                    "torrent content path escapes this bangumi save directory",
                )
            if target is None:
                return {"present": False, "binding": binding}
            identity = list(self.media_file_identity(target)) if self._is_file(target) else None
            return {"present": True, "binding": binding, "target": str(target), "identity": identity}
        except Exception:
            return {"present": False, "binding": binding}

    _STAGED_INTENT_KEYS = frozenset({
        "mode", "hash", "source_url", "source_hash", "torrent_id", "bangumi_id", "episode",
        "overwrite", "confirm_size_mismatch", "conflict_policy", "validation_warnings", "episode_kind",
        "episode_kind_explicit", "confirm_combined_replace", "confirm_combined_span",
        "expected_target_identity", "expected_target_path", "require_target_snapshot",
    })

    def upload_staged_for_intent(
        self, intent: dict[str, Any], staged: Path | UploadSessionPart, filename: str, total_size: int, *,
        preserve_staged: bool = False, prepare_publication: PreparePublication | None = None,
        finalization_user: dict[str, Any] | None = None, finalization_id: str = "",
    ) -> dict[str, Any]:
        """分片直传换源的终结入口 (2026-11-03): 用会话已收齐的文件执行换源落盘。

        intent 由前端在 complete 时提交, 键白名单校验; 字节来自 /api/v1/uploads
        会话 (断点续传), 因此三条 upload_for_* 都走 staged 路径而不是请求体流。
        失败时 staged 文件保持原位, 会话仍在, 修正意图后可重试 complete。
        """
        self.execution.checkpoint()
        if not isinstance(intent, dict):
            raise ValueError("上传意图无效")
        unknown = set(intent) - self._STAGED_INTENT_KEYS
        if unknown:
            raise ValueError(f"上传意图包含未知字段: {','.join(sorted(str(item) for item in unknown))[:200]}")
        mode = str(intent.get("mode") or "").strip()
        if mode not in {"hash", "source", "episode"}:
            raise ValueError("上传模式无效")
        if not staged.is_file():
            raise ValueError("上传会话文件不存在，请重新上传")
        actual_size = self._observe(staged.stat).st_size
        if total_size and actual_size != int(total_size):
            raise ValueError("上传会话文件大小与声明不一致，请重新上传")
        if actual_size <= 0:
            raise ValueError("上传文件为空")
        if actual_size > self.settings.upload_max_bytes:
            raise ValueError(f"上传文件超过限制: {format_size(self.settings.upload_max_bytes)}")
        overwrite = _parse_strict_bool(intent.get("overwrite"), "overwrite", default=True)
        policy_explicit = "conflict_policy" in intent and intent.get("conflict_policy") is not None
        conflict_policy = _validate_conflict_policy(
            intent.get("conflict_policy"), overwrite=overwrite, policy_explicit=policy_explicit,
        )
        confirm_size_mismatch = _parse_strict_bool(
            intent.get("confirm_size_mismatch"), "confirm_size_mismatch", default=False,
        )
        confirm_combined_replace = _parse_strict_bool(
            intent.get("confirm_combined_replace"), "confirm_combined_replace", default=False,
        )
        confirm_combined_span = intent.get("confirm_combined_span")
        require_target_snapshot = _parse_strict_bool(
            intent.get("require_target_snapshot"), "require_target_snapshot", default=False,
        )
        expected_target_identity = (
            _parse_expected_identity(intent.get("expected_target_identity"))
            if "expected_target_identity" in intent
            else _UNSET_IDENTITY
        )
        raw_target_path = intent.get("expected_target_path")
        expected_target_path = str(raw_target_path) if isinstance(raw_target_path, str) and raw_target_path else None
        warnings_raw = intent.get("validation_warnings")
        validation_warnings = [str(item).strip() for item in (warnings_raw or [])][:8] if isinstance(warnings_raw, list) else []
        validation = {
            "method": "resumable_media_upload",
            "warnings": validation_warnings,
            "confirmed_size_mismatch": confirm_size_mismatch,
            "conflict_policy": conflict_policy,
        }
        if mode == "hash":
            return self.upload_for_torrent(
                torrent_hash=str(intent.get("hash") or ""),
                filename=filename,
                content_length=actual_size,
                overwrite=overwrite,
                confirm_size_mismatch=confirm_size_mismatch,
                conflict_policy=conflict_policy,
                validation=validation,
                staged=staged,
                consume_staged=not preserve_staged,
                prepare_publication=prepare_publication,
                confirm_combined_replace=confirm_combined_replace,
                confirm_combined_span=confirm_combined_span,
                expected_target_identity=expected_target_identity,
                expected_target_path=expected_target_path,
                require_target_snapshot=require_target_snapshot,
            )
        if mode == "source":
            payload: dict[str, Any] = {
                "source_url": str(intent.get("source_url") or ""),
                "source_hash": str(intent.get("source_hash") or ""),
            }
            for key in ("torrent_id", "bangumi_id", "episode"):
                raw = intent.get(key)
                if raw not in (None, "", 0):
                    try:
                        payload[key] = int(str(raw))
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"上传意图字段 {key} 无效") from exc
            return self.upload_for_source(
                payload=payload,
                filename=filename,
                content_length=actual_size,
                overwrite=overwrite,
                confirm_size_mismatch=confirm_size_mismatch,
                conflict_policy=conflict_policy,
                validation=validation,
                staged=staged,
                consume_staged=not preserve_staged,
                prepare_publication=prepare_publication,
                finalization_user=finalization_user,
                finalization_id=finalization_id,
                confirm_combined_replace=confirm_combined_replace,
                confirm_combined_span=confirm_combined_span,
                expected_target_identity=expected_target_identity,
                expected_target_path=expected_target_path,
                require_target_snapshot=require_target_snapshot,
            )
        episode = safe_episode_number(intent.get("episode"))
        if episode is None:
            raise ValueError("上传目标集数无效")
        raw_kind = intent.get("episode_kind")
        episode_kind_explicit = _parse_strict_bool(
            intent.get("episode_kind_explicit"),
            "episode_kind_explicit",
            default=(raw_kind is not None and str(raw_kind).strip() != ""),
        )
        episode_kind = str(raw_kind if raw_kind is not None else "tv").strip().lower() or "tv"
        return self.upload_for_episode_file(
            bangumi_id=int(intent.get("bangumi_id") or 0),
            episode=episode,
            episode_kind=episode_kind,
            episode_kind_explicit=episode_kind_explicit,
            filename=filename,
            content_length=actual_size,
            conflict_policy=conflict_policy,
            overwrite=overwrite,
            confirm_combined_replace=confirm_combined_replace,
            confirm_combined_span=confirm_combined_span,
            expected_target_identity=expected_target_identity,
            expected_target_path=expected_target_path,
            require_target_snapshot=require_target_snapshot,
            validation=validation,
            staged=staged,
            consume_staged=not preserve_staged,
            prepare_publication=prepare_publication,
        )

    def resume_prepared_upload(self, plan: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        if not self.installation.recover_prepared_publication(plan):
            return None
        result = result.copy()
        source = result.pop("_source_registration", None)
        if source is not None:
            # Existing session receipts predate the shared publication journal.
            target = self.installation.safe_media_journal_path(plan["target"])
            identity = self.installation.media_journal_identity(plan.get("temporary_identity"))
            if identity is None:
                raise ValueError("上传恢复记录无效")
            with self.installation.media_target_lock(target):
                confirmed = self.register_publication_source(
                    target, {**result["_qb_finalize"], "registration": source}, identity, None,
                )
            result["_qb_finalize"] = confirmed
        return result
