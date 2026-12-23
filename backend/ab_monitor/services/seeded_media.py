from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from pathlib import Path
from threading import Event
from typing import Any, BinaryIO

from ..capabilities.download_maintenance import SeededRuntime
from ..persistence.exclusive import rename_exclusive
from ..persistence.files import fsync_directory
from ..rules.torrent_deletion import other_tasks_may_use_path, qb_media_path, same_torrent_in

LOG = logging.getLogger("uvicorn.error.seeded_media")

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".webm"}
COMPATIBLE_VIDEO_CODECS = {"h264", "avc1"}
INCOMPATIBLE_PIXEL_FORMATS = {"yuv420p10le", "yuv422p", "yuv422p10le", "yuv444p", "yuv444p10le"}
BUSY_STATES = {
    "checkingUP",
    "checkingDL",
    "checkingResumeData",
    "moving",
    "allocating",
    "metaDL",
    "forcedMetaDL",
    "downloading",
}
JOURNAL_VERSION = 1


class SeededMediaOptimizer:
    """Convert completed seeded media without ever exposing a partial replacement."""

    namespace = "post_seed_transcode"

    def __init__(self, runtime: SeededRuntime, stop_event: Event):
        self.capabilities = runtime.seeded_media
        self.repository = runtime.repository
        self.stop_event = stop_event

    def settings(self) -> tuple[bool, float]:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        enabled = bool(services.get("post_seed_transcode_enabled", True))
        try:
            ratio = float(services.get("post_seed_transcode_ratio", 1.2))
        except (TypeError, ValueError):
            ratio = 1.2
        return enabled, max(0.1, min(1000.0, ratio))

    def _record(self, status: str, **details: Any) -> dict[str, Any]:
        value = {"status": status, "updated_at": time.time(), **details}
        self.repository.set_cache(self.namespace, "last", value)
        return value

    def _should_skip(self, torrent_hash: str) -> bool:
        entry = self.repository.get_cache_entry(self.namespace, torrent_hash)
        if not entry:
            return False
        value = entry.get("value") or {}
        status = str(value.get("status") or "")
        if status in {"completed", "not_needed", "skipped"}:
            return True
        return status == "failed" and time.time() - float(entry.get("ts") or 0) < 24 * 60 * 60

    def _active_playback_transcode(self) -> bool:
        root = Path(self.capabilities.paths.transcode_dir)
        if not root.is_dir():
            return False
        for status_path in root.glob("*/status.json"):
            try:
                status = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            state = str(status.get("status") or "")
            try:
                pid = int(status.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            pid_running = False
            if pid > 1:
                try:
                    os.kill(pid, 0)
                    pid_running = True
                except (OSError, ProcessLookupError):
                    pass
            try:
                recently_queued = state == "queued" and time.time() - status_path.stat().st_mtime < 120
            except OSError:
                recently_queued = False
            if (state in {"running", "stopping"} and pid_running) or recently_queued:
                return True
        return False

    @staticmethod
    def _torrent_ratio(torrent: dict[str, Any]) -> float:
        try:
            return float(torrent.get("ratio") or 0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _eligible_torrent(torrent: dict[str, Any], threshold: float) -> bool:
        try:
            progress = float(torrent.get("progress") or 0)
        except (TypeError, ValueError):
            return False
        return (
            progress >= 0.999999
            and SeededMediaOptimizer._torrent_ratio(torrent) >= threshold
            and str(torrent.get("state") or "") not in BUSY_STATES
            and bool(torrent.get("hash"))
        )

    def _host_path(self, container_path: str) -> Path:
        resolved = self.capabilities.paths.host_path(container_path)
        if resolved is None:
            raise ValueError("qB media path is empty")
        resolved = Path(resolved).resolve()
        root = Path(self.capabilities.paths.downloads_host).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError("qB media path is outside the configured download root") from exc
        return resolved

    @property
    def _journal_dir(self) -> Path:
        return Path(self.capabilities.paths.downloads_host).resolve() / ".abopt-journals"

    def _journal_path(self, torrent_hash: str) -> Path:
        key = hashlib.sha256(torrent_hash.encode("utf-8", errors="strict")).hexdigest()
        return self._journal_dir / f"{key}.json"

    @property
    def _media_lock_dir(self) -> Path:
        return Path(self.capabilities.paths.downloads_host).resolve() / ".ab-media-locks"

    @contextmanager
    def _media_locks(self, paths: list[Path]) -> Iterator[None]:
        lock_dir = self._media_lock_dir
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        handles = []
        try:
            for path in sorted({item.resolve() for item in paths}, key=str):
                lock_name = hashlib.sha256(str(path).encode("utf-8", errors="strict")).hexdigest() + ".lock"
                handle = (lock_dir / lock_name).open("a+b")
                if os.name == "posix":
                    fcntl: Any = __import__("fcntl")
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                handles.append(handle)
            yield
        finally:
            for handle in reversed(handles):
                if os.name == "posix":
                    fcntl = __import__("fcntl")
                    with suppress(OSError):
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()

    def _write_journal(self, path: Path, value: dict[str, Any], *, exclusive: bool = False) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        handle = temporary.open("x", encoding="utf-8")
        try:
            with handle:
                json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            if exclusive:
                rename_exclusive(temporary, path, allow_link=True)
            else:
                os.replace(temporary, path)
            fsync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def _allocate_stage(self, torrent_hash: str, source: Path) -> Iterator[tuple[Path, Path, BinaryIO, int]]:
        token = secrets.token_hex(12)
        stage = source.with_name(f".{source.stem}.abopt-{token}.mkv")
        record = self._journal_dir / f"{token}.stage"
        lease = record.with_suffix(".lease")
        record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with lease.open("xb") as hold:
            if os.name == "posix":
                fcntl: Any = __import__("fcntl")
                fcntl.flock(hold.fileno(), fcntl.LOCK_EX)
            try:
                with stage.open("xb") as output:
                    identity = self._fd_identity(output)
                    try:
                        fsync_directory(stage.parent)
                        self._write_journal(record, {
                            "version": JOURNAL_VERSION,
                            "torrent_hash": torrent_hash,
                            "source": str(source),
                            "stage": str(stage),
                            "identity": list(identity[:2]),
                        }, exclusive=True)
                    except Exception:
                        if not record.exists() and self._regular_identity_or_missing(stage) == identity:
                            stage.unlink()
                        raise
                    yield stage, record, output, hold.fileno()
            finally:
                if not record.exists():
                    lease.unlink(missing_ok=True)

    @staticmethod
    def _fd_identity(handle: BinaryIO) -> tuple[int, int, int, int]:
        info = os.fstat(handle.fileno())
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def _recover_stage(self, record: Path) -> bool:
        """Reclaim an abandoned stage, returning true while its lease is busy."""
        if os.name != "posix":
            return False
        fcntl: Any = __import__("fcntl")
        lease = record.with_suffix(".lease")
        try:
            self._safe_journal_path(record)
            descriptor = os.open(lease, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "r+b") as hold:
                if not stat.S_ISREG(os.fstat(hold.fileno()).st_mode):
                    raise ValueError("optimizer stage lease is not a regular file")
                try:
                    fcntl.flock(hold.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                if not stat.S_ISREG(record.lstat().st_mode):
                    raise ValueError("optimizer stage record is not a regular file")
                value = json.loads(record.read_bytes())
                source = self._safe_journal_path(value.get("source"))
                stage = self._safe_journal_path(value.get("stage"))
                torrent_hash = value.get("torrent_hash")
                identity = value.get("identity")
                if (
                    value.get("version") != JOURNAL_VERSION or not isinstance(torrent_hash, str)
                    or stage != source.with_name(f".{source.stem}.abopt-{record.stem}.mkv")
                    or not isinstance(identity, list) or len(identity) != 2
                    or any(type(part) is not int for part in identity)
                ):
                    raise ValueError("invalid optimizer stage record")
                if self._journal_path(torrent_hash).exists():
                    return False
                current = self._regular_identity_or_missing(stage)
                if current is not None:
                    if list(current[:2]) != identity:
                        raise ValueError("optimizer stage identity changed")
                    stage.unlink()
                    fsync_directory(stage.parent)
                record.unlink()
                lease.unlink()
                fsync_directory(record.parent)
        except FileNotFoundError:
            if record.exists():
                LOG.exception("failed to recover optimizer stage path=%s", record)
        except Exception:
            LOG.exception("failed to recover optimizer stage path=%s", record)
        return False

    def _recover_stages(self) -> bool:
        busy = False
        for record in sorted(self._journal_dir.glob("*.stage")):
            busy = self._recover_stage(record) or busy
        return busy

    def _safe_journal_path(self, raw: Any) -> Path:
        path = Path(str(raw or ""))
        root = Path(self.capabilities.paths.downloads_host).resolve()
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("optimizer recovery journal contains an unsafe path")
        try:
            path.relative_to(root)
            if path.parent.resolve() != path.parent:
                raise ValueError("optimizer recovery journal contains a linked directory")
        except ValueError as exc:
            raise ValueError("optimizer recovery journal contains an unsafe path") from exc
        return path

    def _transfer_upload_binding(
        self, source: Path, original: tuple[int, int, int, int], optimized: tuple[int, int, int, int],
    ) -> None:
        key = str(source)

        def matching_record(records: Any) -> dict[str, Any] | None:
            record = records.get(key) if isinstance(records, dict) else None
            binding = record.get("binding") if isinstance(record, dict) else None
            if isinstance(binding, dict) and binding.get("identity") == list(original):
                subscription = binding.get("subscription_id")
                if type(subscription) is int and subscription > 0:
                    return record
            return None

        # This fresh read avoids rewriting the whole cache when the file has
        # never been uploaded. Recheck inside the upload cache's process lock.
        snapshot = self.repository.get_cache_entry("manual_uploads", "files")
        if not snapshot or matching_record(snapshot.get("value")) is None:
            return

        def transfer(records: Any) -> Any:
            record = matching_record(records)
            if record is None:
                return records
            binding = {**record["binding"], "identity": list(optimized)}
            return {**records, key: {**record, "binding": binding, "size": optimized[2]}}

        self.capabilities.upload_records.update("manual_uploads", "files", transfer)

    def _recover_entry(self, entry: dict[str, Any], *, committed: bool) -> bool:
        source = self._safe_journal_path(entry.get("source"))
        temporary = self._safe_journal_path(entry.get("temporary"))
        backup = self._safe_journal_path(entry.get("backup"))
        if (
            source.parent != backup.parent or source.parent != temporary.parent
            or not backup.name.startswith(f".{source.name}.abopt-backup-")
            or not temporary.name.startswith(f".{source.stem}.abopt")
        ):
            raise ValueError("optimizer recovery journal has invalid paths")
        original = self._journal_identity(entry.get("source_identity"))
        optimized = self._journal_identity(entry.get("temporary_identity"))
        if original is None or optimized is None:
            raise ValueError("optimizer recovery journal lacks file identities")
        # Older journals were recorded before copystat set the stage mtime
        # to the original's mtime. Both variants still identify the same inode.
        published = (*optimized[:3], original[3])
        optimized_versions = {optimized, published}
        current = self._regular_identity_or_missing(source)
        backup_identity = self._regular_identity_or_missing(backup)
        staged = self._regular_identity_or_missing(temporary)
        if backup_identity is not None and backup_identity != original:
            raise ValueError("optimizer backup identity changed")
        if staged is not None and staged not in optimized_versions:
            raise ValueError("optimizer stage identity changed")

        restored = False
        if current is None:
            if backup_identity is None:
                raise ValueError("optimizer source and backup are missing")
            rename_exclusive(backup, source, allow_link=True)
            restored = True
        elif committed:
            if current not in (original, *optimized_versions):
                raise ValueError("source was changed after optimizer commit")
            if current != original:
                self._transfer_upload_binding(source, original, current)
            if backup_identity is not None:
                backup.unlink()
        elif backup_identity is not None:
            if current == original:
                backup.unlink()
            elif current in optimized_versions and staged is None:
                rename_exclusive(source, temporary, allow_link=True)
                rename_exclusive(backup, source, allow_link=True)
                restored = True
            else:
                raise ValueError("source was changed after an interrupted optimizer install")
        elif current != original:
            raise ValueError("optimizer original backup is unavailable")

        if self._regular_identity_or_missing(temporary) in optimized_versions:
            temporary.unlink()
        fsync_directory(source.parent)
        return restored

    def _recover_pause_record(self, phase: str, owner: dict[str, Any]) -> bool:
        if phase == "pause_acknowledged":
            return self._resume_owned_pause(owner)
        current = same_torrent_in(owner, self.capabilities.qb.torrents())
        if current is None:
            return True
        state = str(current.get("state") or "").lower()
        if state in {"uploading", "forcedup", "stalledup", "queuedup"}:
            return True
        LOG.warning("optimizer pause request has no acknowledgement hash=%s state=%s", owner["hash"], state)
        return False

    def _qb_endpoint_id(self) -> str:
        return hashlib.sha256(self.capabilities.qb.endpoint().encode("utf-8")).hexdigest()

    def _confirm_interrupted_removal(self, value: dict[str, Any], journal_path: Path) -> bool:
        task = value.get("remove_task")
        torrent_hash = value.get("torrent_hash")
        if (
            not isinstance(task, dict) or not isinstance(torrent_hash, str) or not torrent_hash
            or task.get("hash") != torrent_hash or journal_path != self._journal_path(torrent_hash)
        ):
            raise ValueError("optimizer recovery journal has an invalid qB removal record")
        endpoint_id = self._qb_endpoint_id()
        if endpoint_id != value.get("qb_endpoint"):
            LOG.warning("optimizer cannot verify qB removal hash=%s: qB endpoint changed", torrent_hash)
            return False
        inventory = self.capabilities.qb.torrents()
        if endpoint_id != self._qb_endpoint_id():
            return False
        if any(str(item["hash"]).lower() == torrent_hash.lower() for item in inventory):
            LOG.warning("optimizer cannot verify qB removal hash=%s: task still listed", torrent_hash)
            return False
        if not self._exclusive_torrent(task, inventory):
            LOG.warning("optimizer cannot finish qB removal hash=%s: media ownership changed", torrent_hash)
            return False
        return True

    def _recover_journal(self, journal_path: Path, *, pause_only_under_lock: bool = False) -> bool:
        try:
            contents = journal_path.read_bytes()
            value = json.loads(contents)
            if int(value.get("version") or 0) != JOURNAL_VERSION:
                raise ValueError("unsupported optimizer recovery journal")
            phase = str(value.get("phase") or "")
            pause_only = phase in {"pause_requested", "pause_acknowledged"}
            if pause_only_under_lock and not pause_only:
                return False
            pause_owner = value.get("pause_owner")
            torrent_hash = value.get("torrent_hash")
            if pause_only:
                paths = value.get("sources")
                if (
                    not isinstance(paths, list) or not paths
                    or not isinstance(torrent_hash, str) or journal_path != self._journal_path(torrent_hash)
                    or not isinstance(pause_owner, dict) or pause_owner.get("hash") != torrent_hash
                    or type(pause_owner.get("added_on")) is not int or pause_owner["added_on"] <= 0
                ):
                    raise ValueError("optimizer recovery journal has an invalid pause record")
                sources = [self._safe_journal_path(path) for path in paths]
                entries = []
            else:
                if phase not in {"prepared", "delete_requested", "committed"}:
                    raise ValueError("optimizer recovery journal has an invalid phase")
                entries = value.get("entries")
                if not isinstance(entries, list) or not entries:
                    raise ValueError("optimizer recovery journal has no file entries")
                if any(not isinstance(entry, dict) for entry in entries):
                    raise ValueError("optimizer recovery journal has a malformed entry")
                sources = [self._safe_journal_path(entry.get("source")) for entry in entries]
            recovered = False
            locks = nullcontext() if pause_only_under_lock else self._media_locks(sources)
            with locks:
                if not journal_path.exists() or journal_path.read_bytes() != contents:
                    return False
                if pause_only:
                    if not self._recover_pause_record(phase, pause_owner):
                        return False
                else:
                    if phase == "delete_requested":
                        if not self._confirm_interrupted_removal(value, journal_path):
                            return False
                        phase = value["phase"] = "committed"
                        self._write_journal(journal_path, value)
                    for entry in entries:
                        recovered = self._recover_entry(entry, committed=phase == "committed") or recovered
                    if phase == "prepared" and isinstance(pause_owner, dict):
                        if pause_owner.get("hash") != torrent_hash:
                            raise ValueError("optimizer recovery journal has an invalid pause owner")
                        if not self._resume_owned_pause(pause_owner, recheck=True):
                            return recovered
                journal_path.unlink()
                fsync_directory(journal_path.parent)
            return recovered
        except FileNotFoundError:
            if journal_path.exists():
                LOG.exception("failed to recover optimizer journal path=%s", journal_path)
            return False
        except Exception:
            LOG.exception("failed to recover optimizer journal path=%s", journal_path)
            return False

    def recover_interrupted_installs(self) -> int:
        directory = self._journal_dir
        if not directory.is_dir():
            return 0
        recovered = 0
        for journal_path in sorted(directory.glob("*.json")):
            recovered += int(self._recover_journal(journal_path))
        return recovered

    @staticmethod
    def _file_identity(path: Path) -> tuple[int, int, int, int]:
        observed = path.lstat()
        if not stat.S_ISREG(observed.st_mode):
            raise ValueError("optimizer file is not a regular file")
        return observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns

    @classmethod
    def _regular_identity_or_missing(cls, path: Path) -> tuple[int, int, int, int] | None:
        try:
            return cls._file_identity(path)
        except FileNotFoundError:
            return None

    @staticmethod
    def _journal_identity(raw: Any) -> tuple[int, int, int, int] | None:
        if not isinstance(raw, list) or len(raw) != 4:
            return None
        try:
            values = tuple(int(value) for value in raw)
        except (TypeError, ValueError):
            return None
        return values[0], values[1], values[2], values[3]

    def _torrent_video_paths(self, torrent: dict[str, Any]) -> list[Path]:
        torrent_hash = str(torrent.get("hash") or "")
        files = self.capabilities.qb.torrent_files(torrent_hash)
        if not files:
            content_path = str(torrent.get("content_path") or "")
            path = self._host_path(content_path)
            if path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
                return []
            if path.stat().st_nlink > 1:
                raise ValueError(f"hard-linked media is not safe to replace automatically: {path.name}")
            return [path]
        save_path = str(torrent.get("save_path") or "").rstrip("/")
        paths: list[Path] = []
        for row in files:
            try:
                progress = float(row.get("progress") or 0)
                priority = int(row.get("priority") or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("qB returned malformed file state") from exc
            name = str(row.get("name") or "").replace("\\", "/").lstrip("/")
            if not name or ".." in Path(name).parts:
                raise ValueError("qB returned an unsafe file path")
            if priority <= 0:
                continue
            if priority > 0 and progress < 0.999999:
                raise ValueError("torrent still contains incomplete selected files")
            if Path(name).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            path = self._host_path(f"{save_path}/{name}")
            if not path.is_file():
                raise FileNotFoundError(f"completed qB media is missing: {path.name}")
            if path.stat().st_nlink > 1:
                raise ValueError(f"hard-linked media is not safe to replace automatically: {path.name}")
            paths.append(path)
        return paths

    def _probe(self, path: Path) -> dict[str, Any]:
        # 经存储悬挂断路器执行: NAS/CIFS 会话僵死时 ffprobe 进入 D 状态,
        # subprocess 的 timeout 杀不掉、优化线程会永久挂起并停摆整条优化
        # 队列。守卫到点放弃并拉根冷却, 调用方按普通失败记录并继续。
        result = self.capabilities.storage.run_probe(
            [
                self.capabilities.paths.ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=index,codec_type,codec_name,pix_fmt,width,height",
                "-of",
                "json",
                str(path),
            ],
            path,
            timeout=30,
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ffprobe failed: {detail or result.returncode}")
        value = json.loads(result.stdout.decode("utf-8", errors="replace") or "{}")
        if not isinstance(value, dict):
            raise RuntimeError("ffprobe returned malformed media metadata")
        return value

    @staticmethod
    def _primary_video(probe: dict[str, Any]) -> dict[str, Any]:
        stream = next(
            (row for row in probe.get("streams") or [] if row.get("codec_type") == "video"),
            None,
        )
        if not isinstance(stream, dict):
            raise ValueError("media has no video stream")
        return stream

    def _requires_optimization(self, path: Path, probe: dict[str, Any]) -> bool:
        video = self._primary_video(probe)
        codec = str(video.get("codec_name") or "").lower()
        pixel_format = str(video.get("pix_fmt") or "").lower()
        if path.suffix.lower() != ".mkv":
            if codec not in COMPATIBLE_VIDEO_CODECS or pixel_format in INCOMPATIBLE_PIXEL_FORMATS:
                raise ValueError(f"incompatible non-MKV media is not safe to replace automatically: {path.name}")
            return False
        return codec not in COMPATIBLE_VIDEO_CODECS or pixel_format in INCOMPATIBLE_PIXEL_FORMATS

    @staticmethod
    def _duration(probe: dict[str, Any]) -> float:
        try:
            return float((probe.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _stream_counts(probe: dict[str, Any]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for stream in probe.get("streams") or []:
            kind = str(stream.get("codec_type") or "")
            counts[kind] = counts.get(kind, 0) + 1
        return counts

    def _validate_output(self, source_probe: dict[str, Any], output: Path) -> None:
        if not output.is_file() or output.stat().st_size < 2 * 1024 * 1024:
            raise RuntimeError("transcoded output is missing or unexpectedly small")
        output_probe = self._probe(output)
        video = self._primary_video(output_probe)
        if str(video.get("codec_name") or "").lower() not in COMPATIBLE_VIDEO_CODECS:
            raise RuntimeError("transcoded output is not H.264")
        source_duration = self._duration(source_probe)
        output_duration = self._duration(output_probe)
        if source_duration <= 0 or output_duration <= 0 or abs(source_duration - output_duration) > max(2.0, source_duration * 0.002):
            raise RuntimeError("transcoded output duration does not match the source")
        source_counts = self._stream_counts(source_probe)
        output_counts = self._stream_counts(output_probe)
        for kind in ("video", "audio", "subtitle", "attachment"):
            if output_counts.get(kind, 0) != source_counts.get(kind, 0):
                raise RuntimeError(f"transcoded output did not preserve {kind} streams")

    def _transcode(self, source: Path, output: BinaryIO, stage_lease: int) -> None:
        command = [
            self.capabilities.paths.ffmpeg_path,
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-n",
            "-fflags",
            "+genpts",
            "-err_detect",
            "explode",
            "-i",
            str(source),
            "-map",
            "0",
            "-map_metadata",
            "0",
            "-map_chapters",
            "0",
            "-c",
            "copy",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "2",
            "-g",
            "48",
            "-keyint_min",
            "48",
            "-sc_threshold",
            "0",
            "-max_muxing_queue_size",
            "4096",
            "-f",
            "matroska",
            "fd:",
        ]
        with tempfile.TemporaryFile() as log:
            proc = subprocess.Popen(
                command,
                stdout=output,
                stderr=log,
                start_new_session=os.name == "posix",
                pass_fds=(stage_lease,) if os.name == "posix" else (),
            )
            if os.name == "posix":
                with suppress(AttributeError, OSError):
                    posix_os: Any = os
                    posix_os.setpriority(posix_os.PRIO_PROCESS, proc.pid, 15)
            while proc.poll() is None:
                if self.stop_event.wait(1):
                    with suppress(ProcessLookupError):
                        proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        with suppress(ProcessLookupError):
                            proc.kill()
                    raise InterruptedError("service is stopping")
            if proc.returncode != 0:
                detail = ""
                with suppress(OSError):
                    log.seek(max(0, log.seek(0, os.SEEK_END) - 2000))
                    detail = log.read().decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"ffmpeg exited with code {proc.returncode}: {detail}")

    @staticmethod
    def _exclusive_torrent(torrent: dict[str, Any], inventory: list[dict[str, Any]]) -> bool:
        content = qb_media_path(torrent.get("content_path"))
        return content is not None and not other_tasks_may_use_path(content, torrent, inventory)

    @staticmethod
    def _qb_paused(task: dict[str, Any]) -> bool:
        state = str(task.get("state") or "").lower()
        return state in {"pausedup", "pauseddl", "stoppedup", "stoppeddl"}

    def _resume_owned_pause(self, task: dict[str, Any], *, recheck: bool = False) -> bool:
        digest = str(task.get("hash") or "")
        added_on = task.get("added_on")
        if not digest or type(added_on) is not int or added_on <= 0:
            LOG.warning("cannot verify optimizer pause ownership hash=%s", digest)
            return False
        try:
            current = same_torrent_in(task, self.capabilities.qb.torrents())
            if current is None or not self._qb_paused(current):
                return True
            if recheck:
                self.capabilities.qb.recheck(digest)
                if same_torrent_in(task, self.capabilities.qb.torrents()) is None:
                    return True
            self.capabilities.qb.resume(digest)
            return True
        except Exception:
            LOG.warning("could not release optimizer pause hash=%s", digest, exc_info=True)
            return False

    def _pause_and_confirm(
        self, torrent: dict[str, Any], threshold: float, source_paths: list[Path],
    ) -> dict[str, Any] | None:
        torrent_hash = str(torrent["hash"])
        inventory = self.capabilities.qb.torrents()
        initial = same_torrent_in(torrent, inventory)
        if initial is None:
            raise ValueError("qB task moved, changed or disappeared before replacement")
        if not self._exclusive_torrent(initial, inventory):
            raise ValueError("qB media may still be used by another task")
        added_on = initial.get("added_on")
        if not self._qb_paused(initial) and (type(added_on) is not int or added_on <= 0):
            raise ValueError("cannot verify the qB task generation before pausing")
        journal_path = self._journal_path(torrent_hash)
        if journal_path.exists():
            raise RuntimeError("an optimizer recovery journal already exists for this qB task")
        pause_owner = None
        pause_journal = None
        if not self._qb_paused(initial):
            pause_owner = {
                key: initial.get(key) for key in ("hash", "name", "save_path", "content_path", "added_on")
            }
            pause_journal = {
                "version": JOURNAL_VERSION,
                "phase": "pause_requested",
                "torrent_hash": torrent_hash,
                "pause_owner": pause_owner,
                "sources": [str(path) for path in source_paths],
                "created_at": time.time(),
            }
            self._write_journal(journal_path, pause_journal, exclusive=True)
        try:
            if pause_journal is not None:
                self.capabilities.qb.pause(torrent_hash)
                pause_journal["phase"] = "pause_acknowledged"
                self._write_journal(journal_path, pause_journal)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                inventory = self.capabilities.qb.torrents()
                current = same_torrent_in(initial, inventory)
                if current is None:
                    raise ValueError("qB task moved, changed or disappeared before replacement")
                if not self._exclusive_torrent(current, inventory):
                    raise ValueError("qB media may still be used by another task")
                if self._torrent_ratio(current) < threshold:
                    raise RuntimeError("qB sharing ratio dropped below the configured threshold")
                if int(current.get("upspeed") or 0) == 0 and self._qb_paused(current):
                    if sorted(self._torrent_video_paths(current)) != sorted(source_paths):
                        raise ValueError("qB file list changed while media was being transcoded")
                    return pause_owner
                if self.stop_event.wait(1):
                    raise InterruptedError("service is stopping")
            raise RuntimeError("qB task did not become safely paused")
        except Exception:
            if pause_journal is not None:
                self._recover_journal(journal_path, pause_only_under_lock=True)
            raise

    def _install(
        self,
        torrent_hash: str,
        replacements: list[tuple[Path, Path]],
        identities: dict[Path, tuple[int, int, int, int]] | None = None,
        temporary_identities: dict[Path, tuple[int, int, int, int]] | None = None,
        *,
        pause_owner: dict[str, Any] | None = None,
        expected_task: dict[str, Any] | None = None,
    ) -> None:
        journal_path = self._journal_path(torrent_hash)
        journal_entries: list[dict[str, Any]] = []
        for source, temporary in replacements:
            source_stat = source.lstat()
            original = self._file_identity(source)
            if identities is not None and original != identities[source]:
                raise RuntimeError(f"source changed while it was being transcoded: {source.name}")
            stage = self._file_identity(temporary)
            if temporary_identities is not None and stage != temporary_identities[temporary]:
                raise RuntimeError("transcoded output identity changed after encoding")
            if source_stat.st_nlink > 1:
                raise RuntimeError(f"source became hard-linked while it was being transcoded: {source.name}")
            if temporary.parent != source.parent or temporary.stat().st_dev != source.stat().st_dev:
                raise RuntimeError("transcoded output is not on the same filesystem as its source")
            backup = source.with_name(f".{source.name}.abopt-backup-{secrets.token_hex(4)}")
            shutil.copystat(source, temporary)
            if hasattr(os, "chown"):
                with suppress(OSError):
                    os.chown(temporary, source_stat.st_uid, source_stat.st_gid)
            journal_entries.append(
                {
                    "source": str(source),
                    "temporary": str(temporary),
                    "backup": str(backup),
                    "source_identity": list(original),
                    "temporary_identity": list(self._file_identity(temporary)),
                }
            )
        journal = {
            "version": JOURNAL_VERSION,
            "phase": "prepared",
            "torrent_hash": torrent_hash,
            "pause_owner": pause_owner,
            "entries": journal_entries,
            "created_at": time.time(),
        }
        self._write_journal(journal_path, journal, exclusive=pause_owner is None)
        removal_started = False
        try:
            for (source, temporary), entry in zip(replacements, journal_entries, strict=True):
                if self._file_identity(source) != self._journal_identity(entry["source_identity"]):
                    raise ValueError("optimizer source identity changed")
                if self._file_identity(temporary) != self._journal_identity(entry["temporary_identity"]):
                    raise ValueError("optimizer stage identity changed")
                rename_exclusive(source, Path(entry["backup"]), allow_link=True)
                rename_exclusive(temporary, source, allow_link=True)
                fsync_directory(source.parent)
            if expected_task is not None:
                endpoint_id = self._qb_endpoint_id()
                inventory = self.capabilities.qb.torrents()
                current = same_torrent_in(expected_task, inventory)
                if current is None or not self._qb_paused(current) or not self._exclusive_torrent(current, inventory):
                    raise ValueError("qB task changed during optimizer installation")
                journal["phase"] = "delete_requested"
                journal["qb_endpoint"] = endpoint_id
                journal["remove_task"] = {
                    key: current.get(key) for key in ("hash", "content_path")
                }
                removal_started = True
                self._write_journal(journal_path, journal)
                if endpoint_id != self._qb_endpoint_id():
                    raise ValueError("qB endpoint changed before optimizer removal")
            self.capabilities.qb.delete(torrent_hash, delete_files=False)
            journal["phase"] = "committed"
            self._write_journal(journal_path, journal)
        except Exception:
            if removal_started:
                # A lost response can follow a successful removal. Preserve both versions
                # until recovery can verify the outcome without repeating the qB request.
                raise
            rollback_complete = True
            for entry in reversed(journal_entries):
                try:
                    self._recover_entry(entry, committed=False)
                except (OSError, ValueError):
                    rollback_complete = False
                    LOG.exception("failed to restore optimizer backup source=%s", entry["source"])
            if rollback_complete and (pause_owner is None or self._resume_owned_pause(pause_owner, recheck=True)):
                journal_path.unlink(missing_ok=True)
            raise
        for entry in journal_entries:
            self._recover_entry(entry, committed=True)
        journal_path.unlink(missing_ok=True)
        fsync_directory(journal_path.parent)

    def optimize_torrent(self, torrent: dict[str, Any], threshold: float) -> dict[str, Any]:
        torrent_hash = str(torrent.get("hash") or "")
        source_paths = self._torrent_video_paths(torrent)
        if not source_paths:
            return self._record("skipped", torrent_hash=torrent_hash, reason="torrent has no video files")
        probes = {path: self._probe(path) for path in source_paths}
        identities = {path: self._file_identity(path) for path in source_paths}
        targets = [path for path in source_paths if self._requires_optimization(path, probes[path])]
        if not targets:
            value = {"status": "not_needed", "updated_at": time.time(), "files": len(source_paths)}
            self.repository.set_cache(self.namespace, torrent_hash, value)
            return self._record("not_needed", torrent_hash=torrent_hash, files=len(source_paths))
        required_bytes = sum(path.stat().st_size for path in targets)
        free_bytes = min(shutil.disk_usage(path.parent).free for path in targets)
        if free_bytes < required_bytes + 512 * 1024**2:
            raise RuntimeError("not enough free space for safe pre-transcoding")
        replacements: list[tuple[Path, Path]] = []
        temporary_identities: dict[Path, tuple[int, int, int, int]] = {}
        stages = ExitStack()
        stage_records: list[Path] = []
        try:
            self._record(
                "running",
                torrent_hash=torrent_hash,
                ratio=round(self._torrent_ratio(torrent), 3),
                files_total=len(targets),
                files_completed=0,
            )
            for index, source in enumerate(targets, start=1):
                if self.stop_event.is_set():
                    raise InterruptedError("service is stopping")
                temporary, record, output, stage_lease = stages.enter_context(
                    self._allocate_stage(torrent_hash, source)
                )
                stage_records.append(record)
                with output:
                    self._transcode(source, output, stage_lease)
                    output.flush()
                    os.fsync(output.fileno())
                    temporary_identities[temporary] = self._fd_identity(output)
                if self._file_identity(temporary) != temporary_identities[temporary]:
                    raise ValueError("optimizer stage changed during encoding")
                self._validate_output(probes[source], temporary)
                replacements.append((source, temporary))
                self._record(
                    "running",
                    torrent_hash=torrent_hash,
                    ratio=round(self._torrent_ratio(torrent), 3),
                    files_total=len(targets),
                    files_completed=index,
                )
            with self._media_locks(targets):
                pause_owner = self._pause_and_confirm(torrent, threshold, source_paths)
                try:
                    self._install(
                        torrent_hash, replacements, identities, temporary_identities,
                        pause_owner=pause_owner, expected_task=torrent,
                    )
                except Exception:
                    if pause_owner is not None:
                        self._recover_journal(self._journal_path(torrent_hash), pause_only_under_lock=True)
                    raise
            value = {
                "status": "completed",
                "updated_at": time.time(),
                "ratio": round(self._torrent_ratio(torrent), 3),
                "files": len(targets),
            }
            self.repository.set_cache(self.namespace, torrent_hash, value)
            return self._record("completed", torrent_hash=torrent_hash, **{k: v for k, v in value.items() if k != "status"})
        except Exception as exc:
            value = {
                "status": "failed",
                "updated_at": time.time(),
                "error": f"{type(exc).__name__}: {exc}",
            }
            self.repository.set_cache(self.namespace, torrent_hash, value)
            self._record("failed", torrent_hash=torrent_hash, error=value["error"])
            raise
        finally:
            stages.close()
            for record in stage_records:
                self._recover_stage(record)

    def run_once(self, *, allow_new_jobs: bool = True) -> dict[str, Any]:
        recovered = self.recover_interrupted_installs()
        encoder_still_active = self._recover_stages()
        unresolved = list(self._journal_dir.glob("*.json")) if self._journal_dir.is_dir() else []
        if unresolved:
            return self._record(
                "blocked",
                reason="an optimizer recovery journal requires manual inspection",
                journals=len(unresolved),
            )
        if encoder_still_active:
            return self._record("deferred", reason="another optimizer encoder still owns its staged output")
        upload_journal_dir = (
            Path(self.capabilities.paths.downloads_host).resolve() / ".ab-upload-journals"
        )
        unresolved_uploads = (
            list(upload_journal_dir.glob("*.json")) if upload_journal_dir.is_dir() else []
        )
        if unresolved_uploads:
            return self._record(
                "blocked",
                reason="a media upload recovery journal requires manual inspection",
                journals=len(unresolved_uploads),
            )
        if recovered:
            return self._record("recovered", files=recovered)
        enabled, threshold = self.settings()
        # Recovery above must still run when the downloader was disconnected.
        if not enabled or not allow_new_jobs:
            return self._record("disabled", threshold=threshold)
        if self._active_playback_transcode():
            return self._record("deferred", threshold=threshold, reason="interactive playback transcode is active")
        inventory = self.capabilities.qb.torrents()
        torrents = sorted(
            (
                torrent
                for torrent in inventory
                if self._eligible_torrent(torrent, threshold)
                and not self._should_skip(str(torrent.get("hash") or ""))
                and self._exclusive_torrent(torrent, inventory)
            ),
            key=lambda row: (-self._torrent_ratio(row), int(row.get("added_on") or 0)),
        )
        if not torrents:
            return self._record("idle", threshold=threshold)
        torrent = torrents[0]
        try:
            return self.optimize_torrent(torrent, threshold)
        except ValueError as exc:
            torrent_hash = str(torrent.get("hash") or "")
            value = {
                "status": "skipped",
                "updated_at": time.time(),
                "reason": str(exc),
            }
            self.repository.set_cache(self.namespace, torrent_hash, value)
            return self._record(
                "skipped",
                torrent_hash=torrent_hash,
                threshold=threshold,
                reason=str(exc),
            )
