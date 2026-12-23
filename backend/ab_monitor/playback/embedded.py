from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..file_identity import FileVersion
from ..media_input import MediaInputChanged
from ..media_storage import MEDIA_STORAGE_GUARD
from ..persistence.files import atomic_write_json
from ..persistence.locks import ProcessFileRLock
from ..rules.paths import safe_basename
from .embedded_rules import (
    FONT_ATTACHMENT_CODECS,
    HIGH_FIDELITY_TEXT_SUBTITLE_CODECS,
    INVALID_SUBTITLE_CODECS,
    MAX_EMBEDDED_FONT_BYTES,
    MAX_EMBEDDED_FONT_COUNT,
    MAX_EMBEDDED_FONT_TOTAL_BYTES,
    is_image_subtitle_codec,
    subtitle_language_label,
    subtitle_render_mode_for_codec,
    subtitle_stream_public_id,
    subtitle_track_role,
)
from .files import GuardedMediaFiles
from .font_rules import FONT_EXTENSIONS, safe_font_upload_name, subtitle_font_catalog_stamp
from .inspection import InspectionSource, PlaybackInspection
from .ports import MediaFiles, ProbeCache

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class EmbeddedMediaConfiguration:
    downloads_host: Path
    static_dir: Path
    transcode_dir: Path
    ffprobe_path: str
    ffmpeg_path: str


class EmbeddedConfiguration(Protocol):
    @property
    def downloads_host(self) -> Path: ...
    @property
    def static_dir(self) -> Path: ...
    @property
    def transcode_dir(self) -> Path: ...
    @property
    def ffprobe_path(self) -> str: ...
    @property
    def ffmpeg_path(self) -> str: ...


class EmbeddedProbe(Protocol):
    def run_probe(
        self, cmd: list[str], path: Path | str, timeout: float | None = None
    ) -> subprocess.CompletedProcess[bytes]: ...


class FontBundleCommands(Protocol):
    def run_font_bundle(
        self, cmd: list[str], path: Path | str, *, staging: Path, timeout: float, version: FileVersion | None = None,
    ) -> subprocess.CompletedProcess[bytes]: ...


class EmbeddedMediaService:
    def __init__(
        self,
        *,
        configuration: Callable[[], EmbeddedConfiguration],
        cache: ProbeCache | None,
        ensure_media_file_path: Callable[[Path], Path],
        timestamp: Callable[[], str],
        files: MediaFiles | None = None,
        probe: EmbeddedProbe = MEDIA_STORAGE_GUARD,
        commands: FontBundleCommands = MEDIA_STORAGE_GUARD,
        execution: ExecutionControl | None = None,
        process_locks: Callable[[str], contextlib.AbstractContextManager[None]] | None = None,
        inspection: PlaybackInspection | None = None,
    ) -> None:
        self._configuration, self.cache, self.ensure_media_file_path = configuration, cache, ensure_media_file_path
        self.files = files if files is not None else GuardedMediaFiles()
        self.probe, self.commands, self.timestamp = probe, commands, timestamp
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.inspection = inspection if inspection is not None else PlaybackInspection()
        self.process_locks = process_locks if process_locks is not None else self._process_lock
        self._lock_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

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
    def settings(self) -> EmbeddedConfiguration:
        return self._observe(self._configuration)

    def _save(self, namespace: str, key: str, value: Any) -> None:
        cache = self.cache
        if cache is not None:
            self._observe(lambda: self.execution.commit(lambda: cache.set(namespace, key, value)))

    def _publish(self, staging: Path, directory: Path) -> None:
        retired: Path | None = None
        published = False

        def publish() -> None:
            nonlocal retired, published
            # A sibling execution may already have published a valid bundle.
            # Its complete marker and unknown fields must never be replaced.
            if (directory / ".complete.json").is_file():
                return
            if directory.exists():
                retired = staging.with_suffix(".retired")
                directory.replace(retired)
            try:
                staging.replace(directory)
                published = True
            except BaseException:
                if retired is not None and not directory.exists():
                    retired.replace(directory)
                raise

        try:
            self._observe(lambda: self.execution.commit(publish))
        finally:
            # Expensive deletion happens outside the task storage commit lock;
            # only these execution-owned directories are cleanup targets.
            shutil.rmtree(staging, ignore_errors=True)
            # A failed rollback may leave the only old copy in retired.
            if published and retired is not None:
                shutil.rmtree(retired, ignore_errors=True)

    @contextlib.contextmanager
    def _process_lock(self, key: str) -> Iterator[None]:
        self.execution.checkpoint()
        root = self.settings.transcode_dir / "subtitle-extraction-locks"
        lock = ProcessFileRLock(root / (hashlib.sha256(key.encode()).hexdigest() + ".lock"), blocking=False)
        deadline = time.monotonic() + 30
        while True:
            self.execution.checkpoint()
            try:
                lock.__enter__()
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        try:
            self.execution.checkpoint()
            yield
        finally:
            lock.__exit__(None, None, None)

    def subtitle_extraction_lock(self, key: str) -> threading.Lock:
        self.execution.checkpoint()
        with self._lock_guard:
            lock = self._locks.setdefault(key, threading.Lock())
        self.execution.checkpoint()
        return lock

    @contextlib.contextmanager
    def _hold(self, key: str) -> Iterator[None]:
        lock = self.subtitle_extraction_lock(key)
        while not lock.acquire(timeout=0.1):
            self.execution.checkpoint()
        try:
            with self.process_locks(key):
                self.execution.checkpoint()
                yield
                self.execution.checkpoint()
        finally:
            lock.release()

    def embedded_subtitle_assets(self, path: Path) -> dict[str, list[dict[str, Any]]]:
        return self._observe(lambda: self._assets(path))

    def ensure_subtitle_font_bundle(self, video_path: Path) -> Path:
        return self._observe(lambda: self._bundle(video_path))

    def _assets(self, path: Path, *, bound: InspectionSource | None = None) -> dict[str, list[dict[str, Any]]]:
        if bound is None:
            path = self._observe(lambda: self.ensure_media_file_path(path))
        source = bound or self._observe(lambda: InspectionSource.capture(path, self.files))
        path = source.path
        key = f"{source.identity}:subtitle-assets-v4"
        cache = self.cache
        cached = self._observe(lambda: cache.get("embedded_subtitles", key, 30 * 24 * 60 * 60)) if cache else None
        if isinstance(cached, dict):
            subtitles = []
            for item in cached.get("subtitles") or []:
                if not isinstance(item, dict):
                    continue
                row = dict(item)
                row["language"] = subtitle_language_label(
                    " ".join(str(row.get(field) or "") for field in ("title", "language_code", "codec", "name"))
                )
                row["role"] = subtitle_track_role(
                    " ".join(str(row.get(field) or "") for field in ("title", "language_code", "name"))
                )
                subtitles.append(row)
            fonts = [dict(item) for item in cached.get("fonts") or [] if isinstance(item, dict)]
            self._observe(lambda: source.verify(self.files))
            return {"subtitles": subtitles, "fonts": fonts}
        raw = None
        # ffprobe 挂载抖动/超时等瞬态失败曾静默等价于「本片无内嵌字幕」;
        # 对异常类失败(超时/IO/忙碌)重试一次, 确定性失败(returncode!=0)不重试。
        for attempt in range(2):
            try:
                result = self._observe(
                    lambda: self.inspection.read(
                        self.settings.ffprobe_path, path, source.identity, probe=self.probe,
                        timeout=15, version=source.version,
                    )
                )
                if result.returncode != 0:
                    logging.getLogger(__name__).warning(
                        "embedded subtitle probe rejected %s: returncode=%s stderr=%s",
                        path, result.returncode,
                        (result.stderr or b"")[:200].decode("utf-8", errors="replace"),
                    )
                    raw = None
                    break
                raw = json.loads(result.stdout.decode("utf-8", errors="replace") or "{}")
                break
            except (InterruptedError, MediaInputChanged):
                raise
            except Exception as exc:
                if attempt == 1:
                    logging.getLogger(__name__).warning(
                        "embedded subtitle probe failed for %s: %s", path, exc,
                    )
                    raw = None
                else:
                    continue
        if raw is None:
            return {"subtitles": [], "fonts": []}
        fonts = []
        total_font_bytes = 0
        raw_font_count = 0
        for stream in raw.get("streams") or []:
            if stream.get("codec_type") != "attachment":
                continue
            codec = str(stream.get("codec_name") or "").lower().strip()
            if codec not in FONT_ATTACHMENT_CODECS:
                continue
            raw_font_count += 1
            try:
                stream_index = int(stream.get("index"))
                size = int(stream.get("extradata_size") or 0)
            except (TypeError, ValueError):
                continue
            if size <= 0 or size > MAX_EMBEDDED_FONT_BYTES:
                continue
            if len(fonts) >= MAX_EMBEDDED_FONT_COUNT or total_font_bytes + size > MAX_EMBEDDED_FONT_TOTAL_BYTES:
                continue
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            raw_name = safe_basename(str(tags.get("filename") or f"attachment-{stream_index}.{codec}"))
            try:
                name = safe_font_upload_name(raw_name)
            except ValueError:
                name = f"attachment-{stream_index}.{codec}"
            fonts.append(
                {
                    "stream_index": stream_index,
                    "codec": codec,
                    "name": name,
                    "size": size,
                    "mimetype": str(tags.get("mimetype") or ""),
                }
            )
            total_font_bytes += size
        streams: list[dict[str, Any]] = []
        for stream in raw.get("streams") or []:
            if stream.get("codec_type") != "subtitle":
                continue
            try:
                stream_index = int(stream.get("index"))
            except (TypeError, ValueError):
                continue
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            codec = str(stream.get("codec_name") or "").lower().strip()
            if codec in INVALID_SUBTITLE_CODECS:
                continue
            image_subtitle = is_image_subtitle_codec(codec)
            render_mode = subtitle_render_mode_for_codec(codec)
            title = str(tags.get("title") or "").strip()
            language = str(tags.get("language") or "").strip()
            disposition = stream.get("disposition") if isinstance(stream.get("disposition"), dict) else {}
            role = subtitle_track_role(" ".join([title, language, "commentary" if disposition.get("comment") else ""]))
            name = "内封字幕"
            if title:
                name += f" · {title}"
            elif language:
                name += f" · {language}"
            streams.append(
                {
                    "id": subtitle_stream_public_id(path, stream_index, files=self.files),
                    "stream_index": stream_index,
                    "codec": codec,
                    "title": title,
                    "language_code": language,
                    "name": name,
                    "format": codec or "subtitle",
                    "language": subtitle_language_label(" ".join([title, language, codec])),
                    "role": role,
                    "disposition": {key: bool(value) for key, value in disposition.items() if value},
                    "source": "embedded",
                    "render_mode": render_mode,
                    "render_label": "libass high fidelity"
                    if codec in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS
                    else "bitmap overlay"
                    if image_subtitle
                    else "WebVTT",
                    "high_fidelity": render_mode == "burn",
                    "image": image_subtitle,
                    "embedded_font_count": len(fonts),
                    "embedded_fonts_truncated": raw_font_count > len(fonts),
                    "deletable": False,
                }
            )
        assets = {"subtitles": streams, "fonts": fonts}
        self._observe(lambda: source.verify(self.files))
        if cache:
            self._save("embedded_subtitles", key, assets)
        return assets

    def _bundle(self, video_path: Path) -> Path:
        """Extract bounded MKV font attachments for external ASS/SSA rendering."""
        video_path = self._observe(lambda: self.ensure_media_file_path(video_path))
        media = self._observe(lambda: InspectionSource.capture(video_path, self.files))
        video_path = media.path
        uploaded_fonts = (self.settings.static_dir / "fonts").resolve()
        self._observe(lambda: uploaded_fonts.mkdir(parents=True, exist_ok=True))
        try:
            attachments = self._observe(lambda: self.embedded_font_attachments(video_path, bound=media))
        except MediaInputChanged:
            return uploaded_fonts
        if not attachments:
            return uploaded_fonts
        catalog_stamp = subtitle_font_catalog_stamp(uploaded_fonts)
        bundle_key = hashlib.sha256(
            f"{media.identity}\x00{catalog_stamp}\x00font-bundle-v3".encode(
                "utf-8", "surrogateescape"
            )
        ).hexdigest()
        root = (self.settings.transcode_dir / "subtitle-fonts").resolve()
        self._observe(lambda: root.mkdir(parents=True, exist_ok=True))
        directory = (root / bundle_key).resolve()
        directory.relative_to(root)
        marker = directory / ".complete.json"

        def ready_bundle() -> Path | None:
            if not self._observe(marker.is_file):
                return None
            try:
                self._observe(lambda: media.verify(self.files))
            except MediaInputChanged:
                return uploaded_fonts
            return directory

        if (ready := ready_bundle()) is not None:
            return ready
        with self._hold(f"font-bundle:{bundle_key}"):
            if (ready := ready_bundle()) is not None:
                return ready
            staging = (
                root / f".{bundle_key}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(6)}.tmp"
            ).resolve()
            staging.relative_to(root)
            shutil.rmtree(staging, ignore_errors=True)
            self._observe(lambda: staging.mkdir(parents=True, exist_ok=False))
            try:
                command = [self.settings.ffmpeg_path, "-nostdin", "-hide_banner", "-loglevel", "error"]
                targets: list[tuple[Path, dict[str, Any]]] = []
                for attachment in attachments:
                    stream_index = int(attachment["stream_index"])
                    target = (staging / f"att-{stream_index:03d}-{safe_basename(str(attachment['name']))}").resolve()
                    target.relative_to(staging)
                    command.extend([f"-dump_attachment:{stream_index}", str(target)])
                    targets.append((target, attachment))
                command.extend(["-i", str(video_path), "-t", "0", "-f", "null", "-"])
                result = self._observe(
                    lambda: self.commands.run_font_bundle(command, video_path, staging=staging, timeout=60, version=media.version)
                )
                if result.returncode != 0:
                    detail = result.stderr.decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"font attachment extraction failed: {detail[-800:]}")
                extracted_total = 0
                for target, attachment in targets:
                    stat = target.stat()
                    if stat.st_size <= 0 or stat.st_size > MAX_EMBEDDED_FONT_BYTES:
                        raise RuntimeError("extracted font attachment has an invalid size")
                    expected = int(attachment.get("size") or 0)
                    if expected and stat.st_size != expected:
                        raise RuntimeError("extracted font attachment size mismatch")
                    extracted_total += stat.st_size
                if extracted_total > MAX_EMBEDDED_FONT_TOTAL_BYTES:
                    raise RuntimeError("extracted font attachments exceed the safety limit")
                for index, source in enumerate(
                    path
                    for path in sorted(uploaded_fonts.iterdir(), key=lambda item: item.name.lower())
                    if path.is_file() and path.suffix.lower() in FONT_EXTENSIONS
                ):
                    if index >= 512:
                        break
                    target = staging / f"user-{index:03d}-{safe_basename(source.name)}"
                    try:
                        os.link(source, target)
                    except OSError:
                        shutil.copy2(source, target)
                atomic_write_json(
                    staging / ".complete.json",
                    {
                        "video": str(video_path),
                        "attachments": len(targets),
                        "uploaded_font_stamp": catalog_stamp,
                        "created_at": self._observe(self.timestamp),
                    },
                )
                self._observe(lambda: media.verify(self.files))
                self._publish(staging, directory)
                return directory
            except InterruptedError:
                shutil.rmtree(staging, ignore_errors=True)
                raise
            except MediaInputChanged:
                shutil.rmtree(staging, ignore_errors=True)
                return uploaded_fonts
            except Exception as exc:
                shutil.rmtree(staging, ignore_errors=True)
                logging.getLogger(__name__).warning("subtitle font bundle fallback for %s: %s", video_path, exc)
                return uploaded_fonts

    def embedded_subtitle_streams(self, path: Path) -> list[dict[str, Any]]:
        return self.embedded_subtitle_assets(path)["subtitles"]

    def embedded_font_attachments(self, path: Path, *, bound: InspectionSource | None = None) -> list[dict[str, Any]]:
        return self._observe(lambda: self._assets(path, bound=bound))["fonts"]
