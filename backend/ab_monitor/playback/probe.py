from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..media_input import MediaInputChanged
from ..media_storage import MEDIA_STORAGE_GUARD, MediaStorage
from .audio_tracks import inspect_audio_tracks
from .files import GuardedMediaFiles
from .inspection import InspectionSource, PlaybackInspection
from .ports import MediaFiles, ProbeCache, ProbeConfiguration
from .rules import infer_video_height_from_name

_T = TypeVar("_T")


class MediaProbeService:
    def __init__(
        self,
        *,
        configuration: Callable[[], ProbeConfiguration],
        cache: ProbeCache | None,
        probe: MediaStorage = MEDIA_STORAGE_GUARD,
        files: MediaFiles | None = None,
        execution: ExecutionControl | None = None,
        inspection: PlaybackInspection | None = None,
    ) -> None:
        self._configuration, self.cache, self.probe = configuration, cache, probe
        self.files = files if files is not None else GuardedMediaFiles()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.inspection = inspection if inspection is not None else PlaybackInspection()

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
    def settings(self) -> ProbeConfiguration:
        return self._observe(self._configuration)

    def _save(self, key: str, value: dict[str, Any]) -> None:
        cache = self.cache
        if cache is not None:
            self._observe(lambda: self.execution.commit(lambda: cache.set("video_meta", key, value)))

    def scan_metadata(self, path: Path) -> dict[str, Any]:
        return self.video_metadata(path, include_tracks=True)

    def video_metadata(self, path: Path, *, include_tracks: bool = False) -> dict[str, Any]:
        self.execution.checkpoint()
        source = self._observe(lambda: InspectionSource.capture(path, self.files))
        key = f"{source.identity}:inspection-v2"
        cache = self.cache
        cached = self._observe(lambda: cache.get("video_meta", key, 30 * 24 * 60 * 60)) if cache else None
        inferred_height = infer_video_height_from_name(path.name)

        def cached_after_probe_failure() -> dict[str, Any] | None:
            """Preserve legacy metadata when the expanded probe cannot read it."""
            nonlocal cached
            if not isinstance(cached, dict) or not cached:
                return None
            self._observe(lambda: source.verify(self.files))
            if "audio_tracks" not in cached or "audio_codec" not in cached:
                cached = {"audio_codec": "", "audio_tracks": None, **cached}
                self._save(key, cached)
            return cached

        if isinstance(cached, dict):
            cached = dict(cached)
            if not cached.get("height") and inferred_height:
                cached["height"] = inferred_height
            if (
                (cached.get("height") or cached.get("width"))
                and "codec_name" in cached
                and "pix_fmt" in cached
                and "audio_codec" in cached
                and "audio_tracks" in cached
            ):
                self._observe(lambda: source.verify(self.files))
                return cached
        duration = 0.0
        width = 0
        height = 0
        codec_name = ""
        pixel_format = ""
        profile = ""
        audio_codec = ""
        try:
            # 经存储悬挂断路器执行: NAS/CIFS 会话僵死时 ffprobe 会进入 D 状态,
            # subprocess 的 timeout 杀不掉、调用线程会永久挂起; 守卫到点放弃并
            # 拉冷却, 下方的 except 分支按探测失败回落缓存/推断高度。
            result = self._observe(
                lambda: self.inspection.read(
                    self.settings.ffprobe_path, source.path, source.identity, probe=self.probe,
                    timeout=12, version=source.version,
                )
            )
            if result.returncode != 0:
                served = cached_after_probe_failure()
                if served is not None:
                    return served
                return {"height": inferred_height} if inferred_height else {}
            raw = json.loads(result.stdout.decode("utf-8", "replace") or "{}")
            try:
                duration = float((raw.get("format") or {}).get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0.0
            streams = raw.get("streams") or []
            audio_tracks = inspect_audio_tracks(streams)
            has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
            for stream in streams:
                if stream.get("codec_type") != "audio":
                    continue
                audio_codec = str(stream.get("codec_name") or "").strip().lower()
                if audio_codec:
                    break
            for stream in streams:
                if stream.get("codec_type") != "video":
                    continue
                codec_name = str(stream.get("codec_name") or "").strip().lower()
                pixel_format = str(stream.get("pix_fmt") or "").strip().lower()
                profile = str(stream.get("profile") or "").strip()
                try:
                    width = int(stream.get("width") or 0)
                    height = int(stream.get("height") or 0)
                except (TypeError, ValueError):
                    width = 0
                    height = 0
                if height > 0:
                    break
        except (InterruptedError, MediaInputChanged):
            raise
        except Exception:
            self.execution.checkpoint()
            served = cached_after_probe_failure()
            if served is not None:
                return served
            return {"height": inferred_height} if inferred_height else {}
        if height <= 0 and inferred_height:
            height = inferred_height
        meta: dict[str, Any] = {
            "duration": duration if duration > 0 else None,
            "width": width or None,
            "height": height or None,
            "codec_name": codec_name,
            "pix_fmt": pixel_format,
            "profile": profile,
            "audio_codec": audio_codec,
            "audio_tracks": audio_tracks,
            **({"has_audio": False} if width > 0 and height > 0 and not has_audio else {}),
            "name": path.name,
            "size": source.info.st_size,
            "mtime": source.info.st_mtime,
        }
        self._observe(lambda: source.verify(self.files))
        if cache and (meta.get("duration") or meta.get("height")):
            self._save(key, meta)
        if include_tracks and any(stream.get("codec_type") == "video" for stream in streams):
            meta = dict(meta)
            meta["subtitle_languages"] = [
                str((stream.get("tags") or {}).get("language") or "und").lower()[:16]
                for stream in streams if stream.get("codec_type") == "subtitle"
            ]
        return meta

    def video_duration_seconds(self, path: Path) -> float | None:
        meta = self.video_metadata(path)
        try:
            duration = float(meta.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        return duration if duration > 0 else None
