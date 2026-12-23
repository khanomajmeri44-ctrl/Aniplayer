"""Downloader pause, media verification and post-upload finalization rules."""

from __future__ import annotations

import re
import stat
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..rules.torrent_deletion import has_unstable_paths, qb_media_path, qb_progress, qb_task_receipt, same_torrent_in
from ..rules.torrent_metadata import index_qb_tasks
from .files import file_identity
from .ownership import qb_finalization_receipt
from .ports import UploadQB

_T = TypeVar("_T")
_CHECKS: ContextVar[tuple[Callable[[], None], ...]] = ContextVar("upload_finalization_checks", default=())


class UploadFinalizationService:
    def __init__(
        self,
        *,
        qb: Callable[[], UploadQB],
        monotonic: Callable[[], float] = time.monotonic,
        identity: Callable[[Path], tuple[int, int, int, int]] = file_identity,
        save_paths_match: Callable[[object, str], bool] | None = None,
        downloads_root: Callable[[], Path] | None = None,
        host_path: Callable[[str], Path | None] | None = None,
        execution: ExecutionControl | None = None,
    ) -> None:
        self._qb = qb
        self._save_paths_match = save_paths_match
        self._downloads_root = downloads_root
        self._host_path = host_path
        self._monotonic, self._identity = monotonic, identity
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _checkpoint(self) -> None:
        self.execution.checkpoint()
        for check in _CHECKS.get():
            check()

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self._checkpoint()
        try:
            value = operation()
        except Exception:
            self._checkpoint()
            raise
        self._checkpoint()
        return value

    def _ignore(self, operation: Callable[[], Any]) -> None:
        try:
            self._observe(operation)
        except InterruptedError:
            raise
        except Exception:
            self._checkpoint()

    def _provider(self) -> UploadQB:
        return self._observe(self._qb)

    def _now(self) -> float:
        return self._observe(self._monotonic)

    def _wait(self, seconds: float) -> None:
        self._observe(lambda: self.execution.wait(seconds))

    def media_file_identity(self, path: Path) -> tuple[int, int, int, int]:
        return self._observe(lambda: self._identity(path))

    def _pause(self, torrent_hash: str) -> None:
        self._observe(lambda: self._provider().pause(torrent_hash))

    def _resume(self, torrent_hash: str) -> None:
        self._observe(lambda: self._provider().resume(torrent_hash))

    def _recheck(self, torrent_hash: str) -> None:
        self._observe(lambda: self._provider().recheck(torrent_hash))

    def _force_start(self, torrent_hash: str) -> None:
        self._observe(lambda: self._provider().force_start(torrent_hash, True))

    def _reannounce(self, torrent_hash: str) -> None:
        self._observe(lambda: self._provider().reannounce(torrent_hash))

    def pause_qb_tasks_for_media_replace(
        self, torrent_hashes: Iterable[str], *,
        expected: dict[str, dict[str, Any]] | None = None,
        changed: dict[str, dict[str, Any]] | None = None,
    ) -> list[str]:
        self._checkpoint()
        hashes = sorted(
            {
                str(value or "").lower().strip()
                for value in torrent_hashes
                if re.fullmatch(r"[a-f0-9]{40}", str(value or "").lower().strip())
            }
        )
        paused: list[str] = []
        changed = changed if changed is not None else {}
        try:
            for torrent_hash in hashes:
                if expected is not None:
                    task = self._replacement_task(torrent_hash, expected, self._inventory())
                    if self._stopped(task):
                        paused.append(torrent_hash)
                        continue
                self._pause(torrent_hash)
                if expected is not None:
                    changed[torrent_hash] = expected[torrent_hash]
                paused.append(torrent_hash)
            if expected is not None and not changed:
                return paused
            deadline = self._now() + 15
            while paused and self._now() < deadline:
                current = self._inventory()
                ready = True
                for torrent_hash in paused:
                    self._checkpoint()
                    if expected is not None:
                        confirmed = self._replacement_task(torrent_hash, expected, current)
                        ready = self._stopped(confirmed) and ready
                        continue
                    row = current.get(torrent_hash)
                    if row is None:
                        raise RuntimeError("qB task disappeared before media replacement")
                    state = str(row.get("state") or "").lower()
                    if not state:
                        continue
                    stopped = "paused" in state or "stopped" in state
                    if not stopped or int(row.get("upspeed") or 0) != 0 or int(row.get("dlspeed") or 0) != 0:
                        ready = False
                        break
                if ready:
                    return paused
                self._wait(0.25)
            if paused:
                raise RuntimeError("qB task did not become safely paused before media replacement")
            return paused
        except InterruptedError:
            raise
        except Exception:
            self._checkpoint()
            if expected is None:
                for torrent_hash in paused:
                    self._ignore(partial(self._resume, torrent_hash))
            else:
                self._restore_replacement_tasks(changed)
                changed.clear()
            raise

    @staticmethod
    def _stopped(task: dict[str, Any]) -> bool:
        return (
            str(task.get("state") or "").lower() in {"pauseddl", "pausedup", "stoppeddl", "stoppedup"}
            and task.get("upspeed") == 0
            and task.get("dlspeed") == 0
        )

    def _replacement_task(
        self, digest: str, expected: Mapping[str, dict[str, Any] | None], current: dict[str, dict[str, Any] | None],
    ) -> dict[str, Any]:
        row = current.get(digest)
        original = expected.get(digest)
        if (
            row is None or original is None or qb_task_receipt(original) is None
            or not self._matching_task(original, row) or has_unstable_paths(row)
        ):
            raise ValueError("qB 任务或保存位置已变化，请重新选择上传目标")
        return row

    def require_tasks_paused_for_publication(self, expected: Mapping[str, dict[str, Any] | None]) -> None:
        if expected:
            current = self._inventory()
            for digest, task in expected.items():
                if task is None:
                    if digest in current:
                        raise ValueError("来源对应的 qB 任务已出现，请重新确认上传目标")
                elif not self._stopped(self._replacement_task(digest, expected, current)):
                    raise ValueError("qB 任务已恢复活动，请重新发起替换")

    def _restore_replacement_tasks(self, changed: dict[str, dict[str, Any]]) -> None:
        def resume_owned(digest: str) -> None:
            row = self._replacement_task(digest, changed, self._inventory())
            if self._stopped(row):
                self._resume(digest)

        for digest in changed:
            self._ignore(partial(resume_owned, digest))

    def _task_matches_save_path(self, task: dict[str, Any], expected: str) -> bool:
        actual = qb_media_path(task.get("save_path"))
        target = qb_media_path(expected)
        if actual is None or target is None:
            return False
        compare = self._save_paths_match
        return actual == target or (compare is not None and self._observe(partial(compare, str(actual), str(target))))

    def _matching_task(self, original: dict[str, Any], observed: dict[str, Any] | None) -> bool:
        return observed is not None and same_torrent_in(original, [observed]) is not None

    def _inventory(self) -> dict[str, dict[str, Any] | None]:
        rows = self._observe(lambda: self._provider().torrents())
        return index_qb_tasks(row for row in rows if isinstance(row, dict))

    def _require_current_task(
        self, digest: str, expected: dict[str, dict[str, Any]] | None,
        publications: dict[str, dict[str, Any]],
    ) -> None:
        if expected is None:
            return
        observed = self._inventory().get(digest)
        if observed is None or not self._matching_task(expected[digest], observed) or has_unstable_paths(observed):
            raise ValueError("qB task or its storage changed during verification")
        self._require_verification_target(digest, observed, publications.get(digest, {}))

    def _require_verification_target(self, digest: str, task: dict[str, Any], publication: dict[str, Any]) -> None:
        if "media" in publication:
            self._require_qb_content_path(digest, task, Path(publication["media"]["path"]))
        self._require_uploaded_media(publication)

    def _require_qb_content_path(self, digest: str, task: dict[str, Any], target: Path) -> None:
        content_path = qb_media_path(task.get("content_path"))
        resolve = self._host_path
        root = self._downloads_root
        if content_path is None or resolve is None or root is None:
            raise ValueError("qB content path could not be confirmed")
        configured_root = self._observe(root)
        canonical_root = self._observe(configured_root.resolve)

        def mapped_path(value: str) -> Path | None:
            path = resolve(value)
            if path is not None and path.is_relative_to(configured_root):
                return canonical_root / path.relative_to(configured_root)
            return path

        content = self._observe(partial(mapped_path, str(content_path)))
        if content == target:
            return
        if content is None or content not in target.parents:
            raise ValueError("qB content path does not identify the uploaded media")

        directory = qb_media_path(task.get("save_path"))
        if directory is None:
            raise ValueError("qB save directory could not be confirmed")
        try:
            files = self._observe(lambda: self._provider().torrent_files(digest))
        except InterruptedError:
            raise
        except Exception as exc:
            self._checkpoint()
            raise ValueError("qB file list could not be confirmed") from exc
        matches = 0
        for row in files:
            filename = row.get("name") if isinstance(row, dict) else None
            if isinstance(filename, str) and filename and not filename.startswith("/"):
                member = qb_media_path(f"{directory}/{filename}")
                if member is not None and self._observe(partial(mapped_path, str(member))) == target:
                    matches += 1
        if matches != 1:
            raise ValueError("qB file list does not uniquely identify the uploaded media")
        latest = self._inventory().get(digest)
        if latest is None or not self._matching_task(task, latest) or has_unstable_paths(latest):
            raise ValueError("qB task changed while checking the uploaded media")

    def _require_uploaded_media(self, receipt: dict[str, Any]) -> None:
        media = receipt.get("media")
        if media is None:
            return
        path = Path(media["path"])
        root = self._downloads_root

        def matches() -> bool:
            if root is None or not path.is_relative_to(root().resolve()) or path.resolve(strict=True) != path:
                return False
            observed = path.lstat()
            identity = [observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns]
            return stat.S_ISREG(observed.st_mode) and identity == media["identity"]

        try:
            valid = self._observe(matches)
        except (OSError, RuntimeError):
            self._checkpoint()
            valid = False
        if not valid:
            raise ValueError("uploaded media changed or is unavailable")

    def _pause_verified_task(
        self, digest: str, expected: dict[str, dict[str, Any]] | None,
        publications: dict[str, dict[str, Any]],
    ) -> None:
        self._require_current_task(digest, expected, publications)
        self._pause(digest)

    def finish_qb_media_replace(self, torrent_hashes: Iterable[str]) -> list[str]:
        errors, _ = self._finish_qb_media_replace(torrent_hashes)
        return errors

    def _finish_qb_media_replace(
        self, torrent_hashes: Iterable[str], *, expected: dict[str, dict[str, Any]] | None = None,
        publications: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[list[str], set[str]]:
        self._checkpoint()
        publications = publications or {}
        errors: list[str] = []
        verified: set[str] = set()
        hashes = list(dict.fromkeys(torrent_hashes))
        pending: set[str] = set()
        for torrent_hash in hashes:
            try:
                self._require_current_task(torrent_hash, expected, publications)
            except InterruptedError:
                raise
            except Exception as exc:
                self._checkpoint()
                errors.append(f"{torrent_hash[:8]} identity: {type(exc).__name__}: {exc}")
                continue
            try:
                self._recheck(torrent_hash)
                pending.add(torrent_hash)
            except InterruptedError:
                raise
            except Exception as exc:
                self._checkpoint()
                errors.append(f"{torrent_hash[:8]} recheck: {type(exc).__name__}: {exc}")
                self._ignore(partial(self._pause_verified_task, torrent_hash, expected, publications))
        if not pending:
            return errors, verified
        self._wait(0.5)
        deadline = self._now() + 120
        while pending and self._now() < deadline:
            current = self._inventory()
            for torrent_hash in list(pending):
                self._checkpoint()
                row = current.get(torrent_hash)
                if row is None:
                    errors.append(f"{torrent_hash[:8]}: qB task disappeared during verification")
                    pending.remove(torrent_hash)
                    continue
                if expected is not None and not self._matching_task(expected[torrent_hash], row):
                    errors.append(f"{torrent_hash[:8]}: qB task or its storage changed during verification")
                    pending.remove(torrent_hash)
                    continue
                state = str(row.get("state") or "").lower()
                if "checking" in state or (expected is not None and has_unstable_paths(row)):
                    continue
                try:
                    self._require_verification_target(torrent_hash, row, publications.get(torrent_hash, {}))
                except ValueError as exc:
                    errors.append(f"{torrent_hash[:8]}: {exc}")
                    pending.remove(torrent_hash)
                    continue
                complete = (
                    (qb_progress(row) or 0) >= 0.999999 and state not in {"error", "missingfiles", "unknown", ""}
                    if expected is not None else
                    "progress" not in row or float(row.get("progress") or 0) >= 0.999999
                )
                if complete:
                    try:
                        self._resume(torrent_hash)
                        self._require_current_task(torrent_hash, expected, publications)
                        self._force_start(torrent_hash)
                        verified.add(torrent_hash)
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        self._checkpoint()
                        errors.append(f"{torrent_hash[:8]} resume: {type(exc).__name__}: {exc}")
                    pending.remove(torrent_hash)
                    continue
                self._ignore(partial(self._pause_verified_task, torrent_hash, expected, publications))
                errors.append(
                    f"{torrent_hash[:8]}: uploaded file does not match the torrent; "
                    "the file was preserved and the qB task remains paused"
                )
                pending.remove(torrent_hash)
            if pending:
                self._wait(0.5)
        for torrent_hash in sorted(pending):
            self._ignore(partial(self._pause_verified_task, torrent_hash, expected, publications))
            errors.append(
                f"{torrent_hash[:8]}: qB verification timed out; the file was preserved and the task remains paused"
            )
        self._checkpoint()
        return errors, verified

    def resume_qb_if_media_unchanged(
        self,
        torrent_hashes: Iterable[str],
        target: Path,
        existed_before: bool,
        identity_before: tuple[int, int, int, int] | None,
        *,
        changed: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._checkpoint()
        unchanged = (not existed_before and not self._observe(target.exists)) or (
            existed_before
            and self._observe(target.is_file)
            and identity_before is not None
            and self.media_file_identity(target) == identity_before
        )
        if not unchanged:
            return
        if changed is not None:
            self._restore_replacement_tasks(changed)
        else:
            for torrent_hash in torrent_hashes:
                self._ignore(partial(self._resume, torrent_hash))

    def finalize_uploaded_qb_media(
        self,
        torrent_hashes: Iterable[str],
        *,
        save_path: str = "",
        reannounce: bool = False,
        execution_check: Callable[[], None] | None = None,
        expected_tasks: dict[str, Any] | None = None,
    ) -> list[str]:
        binding = _CHECKS.set((*_CHECKS.get(), execution_check)) if execution_check is not None else None
        try:
            self._checkpoint()
            value = self._finalize_uploaded_qb_media_impl(
                torrent_hashes, save_path=save_path, reannounce=reannounce, expected_tasks=expected_tasks,
            )
            self._checkpoint()
            return value
        finally:
            if binding is not None:
                _CHECKS.reset(binding)

    def _finalize_uploaded_qb_media_impl(
        self,
        torrent_hashes: Iterable[str],
        *,
        save_path: str = "",
        reannounce: bool = False,
        expected_tasks: dict[str, Any] | None = None,
    ) -> list[str]:
        self._checkpoint()
        hashes = sorted(
            {
                str(value or "").lower().strip()
                for value in torrent_hashes
                if re.fullmatch(r"[a-f0-9]{40}", str(value or "").lower().strip())
            }
        )
        errors: list[str] = []
        pending = set(hashes)
        publications = {}
        if expected_tasks is not None:
            for digest in hashes:
                receipt = qb_finalization_receipt(expected_tasks.get(digest))
                if receipt is None:
                    errors.append(f"{digest[:8]}: no qB task generation was confirmed during upload")
                    pending.remove(digest)
                else:
                    publications[digest] = receipt
        found: dict[str, dict[str, Any]] = {}
        deadline = self._now() + 30
        while pending and self._now() < deadline:
            current = self._inventory()
            for torrent_hash in sorted(pending):
                if torrent_hash not in current:
                    continue
                task = current[torrent_hash]
                publication = publications.get(torrent_hash, {})
                if task is None or str(task.get("hash") or "").lower() != torrent_hash:
                    errors.append(f"{torrent_hash[:8]}: qB task identity could not be confirmed after upload")
                elif qb_media_path(task.get("save_path")) is None or (
                    save_path and not self._task_matches_save_path(task, save_path)
                ):
                    errors.append(f"{torrent_hash[:8]}: qB task belongs to another or unknown save directory")
                elif qb_task_receipt(task) is None or (
                    expected_tasks is not None
                    and qb_task_receipt(task) != qb_task_receipt(publication)
                ):
                    errors.append(f"{torrent_hash[:8]}: qB task generation could not be confirmed after upload")
                elif has_unstable_paths(task) or (
                    "media" in publication and "content_path" not in publication and not str(task.get("content_path") or "").strip()
                ):
                    continue
                elif "content_path" in publication and qb_media_path(task.get("content_path")) != qb_media_path(publication["content_path"]):
                    errors.append(f"{torrent_hash[:8]}: qB content path changed after upload")
                else:
                    found[torrent_hash] = task
                pending.remove(torrent_hash)
            if pending:
                self._wait(0.5)
        for torrent_hash in sorted(pending):
            self._checkpoint()
            errors.append(f"{torrent_hash[:8]}: qB task did not appear at a stable location after upload")
        verification_errors, verified = self._finish_qb_media_replace(sorted(found), expected=found, publications=publications)
        errors.extend(verification_errors)
        if reannounce:
            for torrent_hash in sorted(verified):
                try:
                    self._require_current_task(torrent_hash, found, publications)
                    self._reannounce(torrent_hash)
                except InterruptedError:
                    raise
                except Exception as exc:
                    self._checkpoint()
                    errors.append(f"{torrent_hash[:8]} announce: {type(exc).__name__}: {exc}")
        self._checkpoint()
        return errors
