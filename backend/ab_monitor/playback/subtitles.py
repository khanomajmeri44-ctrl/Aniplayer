from __future__ import annotations

import contextlib
import logging
import re
import stat
import subprocess
import threading
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..file_identity import FileVersion
from ..media_input import MediaInputChanged
from ..media_storage import MEDIA_STORAGE_GUARD, SubtitleSnapshotChanged
from ..rules.episodes import extract_episode_number, safe_episode_number, same_episode_number
from ..rules.paths import ensure_under_directory
from ..subtitle_observation import observe_subtitle
from ..uploads.rules import SUB_EXTENSIONS
from .embedded_rules import (
    HIGH_FIDELITY_TEXT_SUBTITLE_CODECS,
    is_image_subtitle_codec,
    subtitle_language_label,
    subtitle_render_mode_for_codec,
    subtitle_track_role,
)
from .files import GuardedMediaFiles
from .ports import MediaFiles, ProbeCache
from .rules import video_cache_key
from .subtitle_files import GuardedSubtitleReads, SubtitleReads
from .subtitle_mutations import (
    GeneratedSubtitlePublication,
    GuardedSubtitleWrites,
    SubtitleFileVersion,
    SubtitleWrites,
    authorize_subtitle_write,
    subtitle_file_version,
    subtitle_version_id,
)
from .subtitle_rules import (
    GENERATED_SUBTITLE_MARKER,
    ass_to_vtt,
    generated_subtitle_matches,
    generated_subtitle_names,
    safe_subtitle_upload_name,
    srt_to_vtt,
    subtitle_data_to_vtt,
    subtitle_resolved_path_id,
    subtitle_vtt_is_usable,
)
from .subtitle_source import SubtitleVideoBinding

_T = TypeVar('_T')
_CACHE_TTL = 30 * 24 * 60 * 60
# 负健康记录(invalid)只允许短期隐藏字幕轨: 一旦超过该窗口, 目录重新列出该轨并
# 允许 VTT 按需重试。瞬态提取失败(解码崩溃/SMB 抖动/OOM)不应被 30 天 TTL 记住。
_INVALID_HEALTH_RETRY_SECONDS = 2 * 60 * 60


class SubtitleConfiguration(Protocol):
    @property
    def ffmpeg_path(self) -> str: ...


class SubtitleExtraction(Protocol):
    def run_subtitle(self, path: Path, *, index: int, format: str, ffmpeg: str, timeout: float,
                     execution: ExecutionControl | None = None,
                     version: FileVersion | None = None) -> subprocess.CompletedProcess[bytes]: ...


class SubtitleService:
    """Own subtitle content and health; ports never expose Monitor or arbitrary commands."""

    def __init__(self, *, configuration: Callable[[], SubtitleConfiguration], cache: ProbeCache | None,
                 ensure_media_file_path: Callable[[Path], Path], extraction_lock: Callable[[str], threading.Lock],
                 timestamp: Callable[[], str], files: MediaFiles | None = None,
                 commands: SubtitleExtraction = MEDIA_STORAGE_GUARD, execution: ExecutionControl | None = None,
                 video: Callable[[int, int | float, int, str], dict[str, Any]] | None = None,
                 embedded_streams: Callable[[Path], list[dict[str, Any]]] | None = None,
                 preferences: Callable[[], dict[str, Any]] | None = None,
                 local_files: SubtitleReads | None = None, writes: SubtitleWrites | None = None,
                 require_stable_write_source: Callable[[Path, Path], None] | None = None,
                 authorize_write: Callable[[], None] = authorize_subtitle_write) -> None:
        self._configuration, self.cache, self.ensure_media_file_path = configuration, cache, ensure_media_file_path
        self.extraction_lock, self.timestamp, self.commands = extraction_lock, timestamp, commands
        self.files = files if files is not None else GuardedMediaFiles()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.video, self.embedded_streams, self.preferences = video, embedded_streams, preferences
        self.local_files = local_files if local_files is not None else GuardedSubtitleReads()
        self.writes = writes if writes is not None else GuardedSubtitleWrites()
        self.require_stable_write_source = require_stable_write_source
        self.authorize_write = authorize_write

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def _key(self, path: Path) -> str:
        return self._observe(lambda: video_cache_key(path, files=self.files))

    def _cached_value(self, namespace: str, key: str) -> Any:
        cache = self.cache
        return self._observe(lambda: cache.get(namespace, key, _CACHE_TTL)) if cache else None

    def _save(self, namespace: str, key: str, value: Any) -> None:
        cache = self.cache
        if cache:
            self._observe(lambda: self.execution.commit(lambda: cache.set(namespace, key, value)))

    @contextlib.contextmanager
    def _hold(self, key: str, path: Path) -> Iterator[None]:
        lock = None
        acquired = False
        def acquire() -> None:
            nonlocal lock, acquired
            lock = self._observe(lambda: self.extraction_lock(key))
            while not lock.acquire(timeout=0.05):
                self.execution.checkpoint()
            acquired = True
        try:
            observe_subtitle('lock', path, acquire)
            self.execution.checkpoint()
            yield
            self.execution.checkpoint()
        finally:
            if acquired and lock is not None:
                lock.release()

    def embedded_subtitle_vtt(
        self, video_path: Path, stream: dict[str, Any], *, binding: SubtitleVideoBinding | None = None,
    ) -> str:
        if binding is None:
            video_path = observe_subtitle('validate', video_path, lambda: self._observe(
                lambda: self.ensure_media_file_path(video_path)))
        # Zero is deliberately kept invalid here, matching the pre-migration API.
        stream_index = int(stream.get('stream_index') or -1)
        if stream_index < 0:
            raise ValueError('invalid embedded subtitle stream')
        codec = str(stream.get('codec') or '').lower()
        if is_image_subtitle_codec(codec):
            raise ValueError('image subtitles require burned-in compatible playback')
        source = binding or observe_subtitle('identity', video_path, lambda: self._observe(
            lambda: SubtitleVideoBinding.capture(video_path, self.files)))
        video_path = source.path
        cache_key = f'{source.version}:{stream_index}:{codec}:vtt-v4'
        cached = observe_subtitle('cache', video_path, lambda: self._cached_value('embedded_subtitle_vtt', cache_key))
        if isinstance(cached, str) and cached.startswith('WEBVTT'):
            self._observe(lambda: source.verify_for_read(self.files))
            return cached
        with self._hold(cache_key, video_path):
            cached = observe_subtitle('cache', video_path, lambda: self._cached_value('embedded_subtitle_vtt', cache_key))
            if isinstance(cached, str) and cached.startswith('WEBVTT'):
                self._observe(lambda: source.verify_for_read(self.files))
                return cached

            def ensure_webvtt(text: str) -> str:
                value = text if text.lstrip('\ufeff').upper().startswith('WEBVTT') else 'WEBVTT\n\n' + text
                return value.rstrip() + '\n'

            converter: Callable[[str], str]
            if codec in {'ass', 'ssa'}:
                fmt, converter = 'ass', lambda raw: ass_to_vtt(raw)
            elif codec in {'subrip', 'srt'}:
                fmt, converter = 'srt', srt_to_vtt
            else:
                fmt, converter = 'webvtt', ensure_webvtt
            size = source.file_version[2]
            timeout = max(45, min(180, int(size / (20 * 1024 * 1024)) + 20))
            try:
                result = observe_subtitle('extract', video_path, lambda: self._observe(lambda: self.commands.run_subtitle(
                    video_path, index=stream_index, format=fmt,
                    ffmpeg=self._observe(self._configuration).ffmpeg_path, timeout=timeout,
                    execution=self.execution, version=source.file_version,
                )))
            except subprocess.TimeoutExpired as exc:
                raise ValueError('内封字幕提取超时，请稍后重试') from exc
            if result.returncode != 0 or not result.stdout:
                detail = result.stderr.decode('utf-8', errors='replace').strip()
                raise ValueError(f'内封字幕提取失败: {detail or result.returncode}')
            if len(result.stdout) > 16 * 1024 * 1024:
                raise ValueError('内封字幕数据过大')
            converted = observe_subtitle('convert', video_path, lambda: converter(
                result.stdout.decode('utf-8-sig', errors='replace')))
            if not subtitle_vtt_is_usable(converted):
                raise ValueError('内封字幕没有可显示的有效时间轴')
            self._observe(lambda: source.verify_for_read(self.files))
            if converted.startswith('WEBVTT'):
                observe_subtitle('save', video_path, lambda: self._save('embedded_subtitle_vtt', cache_key, converted))
            return converted

    def subtitle_health_status(self, video_path: Path, subtitle_id: str, *, verified_only: bool = False) -> str:
        if not self.cache:
            self.execution.checkpoint()
            return 'unknown'
        key = f'{self._key(video_path)}:{subtitle_id}'
        value = self._cached_value('subtitle_health', key)
        if not isinstance(value, dict) or (verified_only and value.get('verified_source') is not True):
            return 'unknown'
        status = str(value.get('status') or 'unknown')
        if status == 'invalid' and self._invalid_health_expired(value.get('checked_at')):
            return 'unknown'
        return status

    def _invalid_health_expired(self, checked_at: Any) -> bool:
        """时间不可判读或超过重试窗口的负记录一律按过期处理, 宁可多试一次提取。"""
        try:
            checked = datetime.fromisoformat(str(checked_at))
            now = datetime.fromisoformat(str(self._observe(self.timestamp)))
        except (TypeError, ValueError):
            return True
        if checked.tzinfo is None or now.tzinfo is None:
            return True
        return not 0 <= (now - checked).total_seconds() <= _INVALID_HEALTH_RETRY_SECONDS

    def record_subtitle_health(
        self, video_path: Path, subtitle_id: str, status: str, detail: str = '', *, video_key: str | None = None,
    ) -> None:
        if not self.cache:
            self.execution.checkpoint()
            return
        key = f'{video_key or self._key(video_path)}:{subtitle_id}'
        current = self._cached_value('subtitle_health', key)
        if (isinstance(current, dict) and current.get('status') == status
                and (status == 'valid' or (current.get('detail') == detail[:240]
                                           and not self._invalid_health_expired(current.get('checked_at'))))
                and (video_key is None or current.get('verified_source') is True)):
            return
        value: dict[str, Any] = {'status': status, 'detail': detail[:240], 'checked_at': self._observe(self.timestamp)}
        if video_key is not None:
            value['verified_source'] = True
        self._save('subtitle_health', key, value)

    def _video(self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
        callback = self.video
        if callback is None:
            raise RuntimeError("subtitle video source unavailable")
        return self._observe(lambda: callback(bangumi_id, episode, file_index, episode_kind))

    def _bound_video(self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str) -> SubtitleVideoBinding:
        payload = self._video(bangumi_id, episode, file_index, episode_kind)
        file = payload["file"]
        path = self._observe(lambda: self.ensure_media_file_path(Path(file["path"])))
        binding = self._observe(lambda: SubtitleVideoBinding.capture(path, self.files))
        self._check_write_source(Path(file.get("_catalog_path") or file["path"]), binding.path)
        return binding

    def _check_write_source(self, selected: Path, resolved: Path) -> None:
        if self.require_stable_write_source is not None:
            self._observe(partial(self.require_stable_write_source, selected, resolved))

    def _streams(self, path: Path) -> list[dict[str, Any]]:
        callback = self.embedded_streams
        return self._observe(lambda: callback(path)) if callback is not None else []

    def _preferences(self) -> dict[str, Any]:
        callback = self.preferences
        return self._observe(callback) if callback is not None else {}

    def _local_path(self, parent: Path, path: Path) -> Path:
        candidate = self._observe(lambda: ensure_under_directory(parent, path, "字幕路径越界", files=self.files))
        actual = self._observe(lambda: self.files.resolve(candidate, strict=True))
        try:
            actual.relative_to(parent)
        except ValueError as error:
            raise ValueError("字幕路径越界") from error
        return candidate

    def _public_id(self, path: Path) -> str:
        # Preserve the actual legacy path identity without an unguarded resolve.
        resolved = self._observe(lambda: self.files.resolve(path))
        return subtitle_resolved_path_id(resolved)

    def _local_vtt(
        self, path: Path, parent: Path, version: SubtitleFileVersion, *, style_prefs: dict[str, Any] | None = None,
    ) -> str:
        data = self._observe(lambda: self.local_files.content(path, parent, execution=self.execution, version=version))
        return self._observe(lambda: subtitle_data_to_vtt(data, path.suffix, style_prefs=style_prefs))


    def subtitle_entries_for_video_payload(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        video_path = self._observe(lambda: self.ensure_media_file_path(Path(payload["file"]["path"])))
        episode = safe_episode_number(payload.get("episode")) or 0.0
        parent = self._observe(lambda: self.files.resolve(video_path.parent, strict=True))
        entries: list[dict[str, Any]] = []
        for stream in self._streams(video_path):
            subtitle_id = str(stream.get("id") or "")
            if self.subtitle_health_status(video_path, subtitle_id, verified_only=True) == "invalid":
                continue
            entries.append(dict(stream, _related=True))
        try:
            neighbors = self._observe(lambda: self.local_files.paths(parent, execution=self.execution))
        except OSError as exc:
            # 外挂字幕枚举对目录故障静默归零, 与「真无字幕」不可区分; 留一条取证日志。
            logging.getLogger(__name__).warning("subtitle sidecar listing failed for %s: %s", parent, exc)
            neighbors = ()
        generated_names = generated_subtitle_names(video_path, neighbors)
        generated_ass_stems = {
            path.stem.casefold()
            for path in neighbors
            if path.suffix.lower() == ".ass"
            and path.name.startswith(GENERATED_SUBTITLE_MARKER)
            and generated_subtitle_matches(path.name, generated_names)
        }
        video_stem = video_path.stem.lower()
        for path in neighbors:
            if path.suffix.lower() not in SUB_EXTENSIONS:
                continue
            generated = path.name.startswith(GENERATED_SUBTITLE_MARKER)
            if generated and not generated_subtitle_matches(path.name, generated_names):
                continue
            # 历史版本会同时写出同名 .ass 与 .srt 两份 AI 字幕; 若 .ass 已存在, 列表中只保留主 .ass 避免重复项。
            if generated and path.suffix.lower() == ".srt" and path.stem.casefold() in generated_ass_stems:
                continue
            try:
                resolved = self._local_path(parent, path)
                version = self.writes.identity(resolved, execution=self.execution)
                info = self._observe(partial(self.files.stat, resolved))
                if not stat.S_ISREG(info.st_mode):
                    continue
            except (OSError, ValueError):
                continue
            subtitle_episode = extract_episode_number(resolved.name)
            stem = resolved.stem.lower()
            related = generated or stem.startswith(video_stem) or same_episode_number(subtitle_episode, episode)
            if not related and subtitle_episode is not None:
                continue
            entries.append(
                {
                    "id": subtitle_version_id(resolved, version, target_version=subtitle_file_version(info)),
                    "name": resolved.name,
                    "relative": resolved.name,
                    "format": resolved.suffix.lower().lstrip("."),
                    "language": subtitle_language_label(resolved.name),
                    "role": subtitle_track_role(resolved.name),
                    "source": "local",
                    "ai_generated": bool(generated),
                    "deletable": True,
                    "size": info.st_size,
                    "mtime": info.st_mtime,
                    "_path": resolved,
                    "_related": related,
                }
            )
        entries.sort(key=lambda item: (0 if item.get("_related") else 1, str(item.get("name") or "").lower()))
        public: list[dict[str, Any]] = []
        for entry in entries[:80]:
            clean = {key: value for key, value in entry.items() if not key.startswith("_")}
            clean["related"] = bool(entry.get("_related"))
            clean["usable"] = True
            clean["ai_generated"] = bool(entry.get("ai_generated"))
            subtitle_format = str(clean.get("format") or clean.get("codec") or "").lower()
            if clean["ai_generated"]:
                # 本项目 AI 生成字幕由各端动态样式引擎实时渲染, 与个性化预览 1:1 一致, 无需服务端烧录。
                clean["render_mode"] = "track"
                clean["high_fidelity"] = False
                clean["render_label"] = "AI 动态样式"
            else:
                clean["render_mode"] = subtitle_render_mode_for_codec(subtitle_format)
                clean["high_fidelity"] = clean["render_mode"] == "burn"
                if subtitle_format in HIGH_FIDELITY_TEXT_SUBTITLE_CODECS:
                    clean["render_label"] = "libass high fidelity"
                elif is_image_subtitle_codec(subtitle_format):
                    clean["render_label"] = "bitmap overlay"
            public.append(clean)
        return public

    def resolve_subtitle_for_transcode(
        self, bangumi_id: int, episode: int | float, file_index: int, subtitle_id: str,
        episode_kind: str = "tv",
    ) -> tuple[str, Path | int, str]:
        payload = self._video(bangumi_id, episode, file_index, episode_kind)
        return self.resolve_subtitle_for_selected_video(Path(payload["file"]["path"]), subtitle_id)

    def resolve_subtitle_for_selected_video(self, path: Path, subtitle_id: str) -> tuple[str, Path | int, str]:
        wanted = str(subtitle_id or "").strip()
        if not re.fullmatch(r"[a-f0-9]{24}", wanted):
            raise ValueError("invalid subtitle id")
        video_path = self._observe(lambda: self.ensure_media_file_path(path))
        for stream in self._streams(video_path):
            if str(stream.get("id") or "") == wanted:
                return "stream", int(stream.get("stream_index") or 0), str(stream.get("codec") or "")
        subtitle_path, _, _ = self._find_local_subtitle_for_video(video_path, wanted, allow_legacy=True)
        return "file", subtitle_path, subtitle_path.suffix.lower().lstrip(".")

    def subtitle_payload(
        self, bangumi_id: int, episode: int | float, file_index: int = 0, episode_kind: str = "tv",
        *, selected_video: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = selected_video if selected_video is not None else self._video(bangumi_id, episode, file_index, episode_kind)
        settings = self._preferences()
        configured = bool(settings.get("opensubtitles_enabled") and settings.get("opensubtitles_api_key"))
        public_episode: int | float = int(episode) if float(episode).is_integer() else float(episode)
        return {
            "ok": True,
            "bangumi_id": int(bangumi_id),
            "episode": public_episode,
            "file": int(payload["file"]["index"]) if selected_video is not None else int(file_index),
            "video_name": payload["file"]["name"],
            "subtitles": self.subtitle_entries_for_video_payload(payload),
            "opensubtitles": {
                "enabled": bool(settings.get("opensubtitles_enabled")),
                "configured": configured,
            },
        }

    def resolve_subtitle_path(self, bangumi_id: int, episode: int | float, file_index: int, subtitle_id: str, episode_kind: str = "tv") -> Path:
        path, _, _ = self._find_local_subtitle(bangumi_id, episode, file_index, subtitle_id, episode_kind, allow_legacy=True)
        return path

    def _find_local_subtitle(
        self, bangumi_id: int, episode: int | float, file_index: int, subtitle_id: str,
        episode_kind: str, *, allow_legacy: bool, for_write: bool = False,
    ) -> tuple[Path, SubtitleFileVersion, SubtitleFileVersion]:
        payload = self._video(bangumi_id, episode, file_index, episode_kind)
        wanted = str(subtitle_id or "").strip()
        if not re.fullmatch(r"[a-f0-9]{24}", wanted):
            raise ValueError("invalid subtitle id")
        file = payload["file"]
        video_path = self._observe(lambda: self.ensure_media_file_path(Path(file["path"])))
        original = Path(file.get("_catalog_path") or file["path"])
        if for_write:
            self._check_write_source(original, video_path)
        local = self._find_local_subtitle_for_video(video_path, wanted, allow_legacy=allow_legacy)
        if for_write:
            self._check_write_source(original, local[0])
        return local

    def _find_local_subtitle_for_video(
        self, video_path: Path, wanted: str, *, allow_legacy: bool,
    ) -> tuple[Path, SubtitleFileVersion, SubtitleFileVersion]:
        parent = self._observe(lambda: self.files.resolve(video_path.parent, strict=True))
        try:
            neighbors = self._observe(lambda: self.local_files.paths(parent, execution=self.execution))
        except OSError as exc:
            # 外挂字幕枚举对目录故障静默归零, 与「真无字幕」不可区分; 留一条取证日志。
            logging.getLogger(__name__).warning("subtitle sidecar listing failed for %s: %s", parent, exc)
            neighbors = ()
        generated_names = generated_subtitle_names(video_path, neighbors)
        for path in neighbors:
            if path.suffix.lower() not in SUB_EXTENSIONS:
                continue
            if path.name.startswith(GENERATED_SUBTITLE_MARKER) and not generated_subtitle_matches(path.name, generated_names):
                continue
            try:
                resolved = self._local_path(parent, path)
                version = self.writes.identity(resolved, execution=self.execution)
                info = self._observe(partial(self.files.stat, resolved))
                if not stat.S_ISREG(info.st_mode):
                    continue
            except OSError:
                continue
            except ValueError:
                if allow_legacy and self._public_id(path) == wanted:
                    raise
                continue
            target_version = subtitle_file_version(info)
            if subtitle_version_id(resolved, version, target_version=target_version) == wanted or (
                allow_legacy and wanted in {self._public_id(resolved), subtitle_version_id(resolved, version)}
            ):
                return resolved, version, target_version
        raise FileNotFoundError("subtitle not found")

    def subtitle_vtt_payload(
        self,
        bangumi_id: int,
        episode: int | float,
        file_index: int,
        subtitle_id: str,
        episode_kind: str = "tv",
        *,
        style_prefs: dict[str, Any] | None = None,
        selected_video: dict[str, Any] | None = None,
    ) -> str:
        payload = selected_video if selected_video is not None else self._video(bangumi_id, episode, file_index, episode_kind)
        wanted = str(subtitle_id or "").strip()
        if not re.fullmatch(r"[a-f0-9]{24}", wanted):
            raise ValueError("invalid subtitle id")
        video_path = self._observe(lambda: self.ensure_media_file_path(Path(payload["file"]["path"])))
        version = payload["file"].get("_stream_version")
        source = self._observe(lambda: SubtitleVideoBinding.capture(video_path, self.files, expected_version=version))

        try:
            for stream in self._streams(source.path):
                if str(stream.get("id")) == wanted:
                    self._observe(lambda: source.verify_for_read(self.files))
                    value = self.embedded_subtitle_vtt(source.path, stream, binding=source)
                    self.record_subtitle_health(source.path, wanted, "valid", video_key=source.version)
                    return value
            path, _, subtitle_version = self._find_local_subtitle_for_video(source.path, wanted, allow_legacy=True)
            value = self._local_vtt(path, source.path.parent, subtitle_version, style_prefs=style_prefs)
            self._observe(lambda: source.verify_for_read(self.files))
            if not subtitle_vtt_is_usable(value):
                raise ValueError("字幕没有可显示的有效时间轴")
            self.record_subtitle_health(source.path, wanted, "valid", video_key=source.version)
            return value
        except MediaInputChanged as error:
            raise SubtitleSnapshotChanged(video=True) from error
        except (SubtitleSnapshotChanged, FileNotFoundError, InterruptedError):
            raise
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
            self._observe(lambda: source.verify_for_read(self.files))
            detail = str(exc)
            # Image subtitles (PGS/VobSub) cannot be converted to WebVTT but are
            # still valid for burned-in playback; never poison their health cache.
            if (
                "超时" not in detail
                and "temporar" not in detail.lower()
                and "burned-in" not in detail.lower()
            ):
                self.record_subtitle_health(source.path, wanted, "invalid", detail, video_key=source.version)
            raise


    def unique_media_subtitle_target(self, video_path: Path, filename: str) -> Path:
        original = video_path
        video_path = self._observe(lambda: self.ensure_media_file_path(original))
        parent = self._observe(lambda: self.files.resolve(video_path.parent, strict=True))
        self._check_write_source(original, parent / video_path.name)
        if not self._observe(lambda: self.writes.writable(parent, execution=self.execution)):
            raise PermissionError("该媒体目录为只读，无法保存字幕")
        target = self._observe(lambda: ensure_under_directory(parent,
            video_path.with_name(safe_subtitle_upload_name(video_path, filename)), "字幕路径越界", files=self.files))
        if self._observe(lambda: self.files.is_symlink(target)):
            raise ValueError("字幕目标是符号链接，拒绝写入")
        if not self._observe(lambda: self.files.exists(target)):
            return target
        for index in range(2, 1000):
            candidate = self._observe(partial(ensure_under_directory, parent,
                target.with_name(f"{target.stem}.{index}{target.suffix}"), "字幕路径越界", files=self.files))
            if not self._observe(partial(self.files.exists, candidate)) and not self._observe(partial(self.files.is_symlink, candidate)):
                return candidate
        raise ValueError("无法生成不重名的字幕文件")

    def upload_subtitle_payload(self, bangumi_id: int, episode: int | float, file_index: int, filename: str,
                                content_length: int, stream: Any, episode_kind: str = "tv") -> dict[str, Any]:
        self.execution.checkpoint()
        if content_length <= 0:
            raise ValueError("subtitle file is empty")
        if content_length > 20 * 1024 * 1024:
            raise ValueError("subtitle file is too large")
        binding = self._bound_video(bangumi_id, episode, file_index, episode_kind)
        target = self.unique_media_subtitle_target(binding.path, filename)
        remaining, chunks = content_length, []
        while remaining > 0:
            chunk = self._observe(partial(stream.read, min(1024 * 1024, remaining)))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining != 0:
            raise ValueError("subtitle upload interrupted")
        data = b"".join(chunks)
        binding.require_same(self._bound_video(bangumi_id, episode, file_index, episode_kind))
        return self._store_subtitle_payload(bangumi_id, episode, file_index, binding, target, filename, data, "local", episode_kind=episode_kind)

    def _store_subtitle_payload(self, bangumi_id: int, episode: int | float, file_index: int,
                               binding: SubtitleVideoBinding, target: Path, filename: str, data: bytes,
                               source: str,
                               episode_kind: str = "tv",
                               generated: GeneratedSubtitlePublication | None = None) -> dict[str, Any]:
        if target.parent != binding.path.parent:
            raise ValueError("字幕目录已改变，请重试")
        self._observe(lambda: subtitle_data_to_vtt(data, target.suffix))
        # Do not wrap resource delivery in _observe: retain the stage before any
        # later checkpoint so cancellation can always clean its owned file.
        stage = self.writes.stage(target.parent, data, target.suffix, execution=self.execution)
        try:
            self.execution.checkpoint()
            for _ in range(1000):
                try:
                    target = self.writes.publish_new(stage, target, execution=self.execution,
                                                     authorize=self.authorize_write, binding=binding,
                                                     generated=generated)
                    break
                except FileExistsError:
                    self.execution.checkpoint()
                    if generated is not None:
                        raise ValueError("字幕文件已改变，请重试") from None
                    target = self.unique_media_subtitle_target(binding.path, filename)
            else:
                raise ValueError("无法生成不重名的字幕文件")
        finally:
            self.writes.discard(stage)
        info = self._observe(partial(self.files.stat, target))
        version = self.writes.identity(target, execution=self.execution)
        return {"ok": True, "subtitle": {"id": subtitle_version_id(target, version), "name": target.name,
            "format": target.suffix.lower().lstrip("."), "language": subtitle_language_label(target.name),
            "source": source, "size": info.st_size},
            "subtitles": self.subtitle_payload(bangumi_id, episode, file_index, episode_kind)["subtitles"]}

    def store_external_subtitle(self, bangumi_id: int, episode: int | float, file_index: int, filename: str,
                                data: bytes, source: str, episode_kind: str = "tv", *,
                                expected_video: SubtitleVideoBinding | None = None) -> dict[str, Any]:
        self.execution.checkpoint()
        if source not in {"opensubtitles", "ai_subtitle"}:
            raise ValueError("unsupported external subtitle source")
        if len(data) > 20 * 1024 * 1024:
            raise ValueError("subtitle file is too large")
        binding = self._bound_video(bangumi_id, episode, file_index, episode_kind)
        if expected_video is not None:
            expected_video.require_same(binding)
        target = self.unique_media_subtitle_target(binding.path, filename)
        return self._store_subtitle_payload(bangumi_id, episode, file_index, binding, target, filename, data, source, episode_kind=episode_kind)

    def store_generated_subtitle(self, bangumi_id: int, episode: int | float, file_index: int,
                                 filename: str, data: bytes, episode_kind: str = "tv", *,
                                 expected_source_version: str | None = None) -> dict[str, Any]:
        """Publish or replace only the generated sidecar for the selected video."""
        self.execution.checkpoint()
        if len(data) > 20 * 1024 * 1024:
            raise ValueError("subtitle file is too large")
        binding = self._bound_video(bangumi_id, episode, file_index, episode_kind)
        video_path = binding.path
        base_names = generated_subtitle_names(video_path)
        if filename not in base_names:
            raise ValueError("生成字幕文件名与当前片源不匹配")
        if expected_source_version is not None and expected_source_version != binding.version:
            raise ValueError("字幕任务的原始片源已变化，请重新选择后提交")
        parent = video_path.parent
        neighbors = self._observe(lambda: self.local_files.paths(parent, execution=self.execution))
        target = parent / generated_subtitle_names(video_path, neighbors)[base_names.index(filename)]
        try:
            previous = self.writes.identity(target, execution=self.execution)
        except FileNotFoundError:
            previous = None
        generated = GeneratedSubtitlePublication(previous)
        return self._store_subtitle_payload(bangumi_id, episode, file_index, binding, target,
                                            filename, data, "ai_subtitle",
                                            episode_kind=episode_kind, generated=generated)

    def delete_subtitle_payload(self, bangumi_id: int, episode: int | float, file_index: int, subtitle_id: str, episode_kind: str = "tv") -> dict[str, Any]:
        path, identity, target_version = self._find_local_subtitle(
            bangumi_id, episode, file_index, subtitle_id, episode_kind, allow_legacy=False, for_write=True,
        )
        self.writes.remove_local(
            path, path.parent, identity, execution=self.execution, authorize=self.authorize_write,
            target_version=target_version if target_version != identity else None,
        )
        return self.subtitle_payload(bangumi_id, episode, file_index, episode_kind)
