from __future__ import annotations

import hashlib
from collections.abc import Callable, Hashable
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from pathlib import Path
from stat import S_ISREG
from typing import Any, TypeVar

from ..capabilities.external import EXTERNAL_EXECUTION_CHECK, ContextExternalExecution, ExecutionControl
from ..catalog.library_file_visibility import VideoWriters, blocks_observed_video
from ..catalog.projection import episode_matches_season, safe_episode_int
from ..catalog.root_scan import scan_file_fingerprint
from ..rules.episodes import safe_episode_number, same_episode_number
from ..rules.folder_identity import is_extra_release, is_hardsub_staging, is_hardsub_video, parse_media_episode
from ..rules.paths import DownloadPaths, ensure_under_directory, ensure_under_download_root
from ..uploads.ownership import upload_binding_fingerprint
from .bonus import Bonus, collect
from .files import GuardedMediaFiles, PlaybackSourceChanged, media_file_version, media_version_token
from .ports import MediaFiles
from .request_timing import playback_stage
from .rules import infer_video_height_from_name, is_video
from .selection_flight import ForegroundSelectionFlights

_T = TypeVar("_T")


class PlaybackSourcesService:
    def __init__(
        self,
        *,
        configuration: Callable[[], DownloadPaths],
        status: Callable[[int], dict[str, Any] | None],
        refresh: Callable[..., Any],
        validator: Callable[[Path], bool],
        files: MediaFiles | None = None,
        execution: ExecutionControl | None = None,
        selection_revision: Callable[[], Hashable] | None = None,
        share_selection: bool = False,
        foreground_activity: Callable[[], None] | None = None,
        foreground_stream: Callable[[], AbstractContextManager[None]] | None = None,
        pending_video_writers: Callable[[], VideoWriters] = dict,
        smb_root_validator: Callable[[int, Path], bool] | None = None,
    ) -> None:
        self._configuration, self._status, self._refresh, self._validator = configuration, status, refresh, validator
        self.files = files if files is not None else GuardedMediaFiles()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self._selection_flights = ForegroundSelectionFlights()
        self._selection_revision = selection_revision
        self._share_selection = share_selection
        self._foreground_activity = foreground_activity
        self._foreground_stream = foreground_stream
        self._pending_video_writers = pending_video_writers
        self._smb_root_validator = smb_root_validator

    def streaming_activity(self) -> AbstractContextManager[None]:
        if self._foreground_stream is not None and EXTERNAL_EXECUTION_CHECK.get() is None:
            return self._foreground_stream()
        return nullcontext()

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
    def settings(self) -> DownloadPaths:
        return self._observe(self._configuration)

    def status_item_by_id(self, identifier: int) -> dict[str, Any] | None:
        return self._observe(lambda: self._status(identifier))

    def status_snapshot(self, **options: Any) -> Any:
        return self._observe(lambda: self._refresh(**options))

    def _directory(self, base: Path, target: Path, message: str) -> Path:
        return self._observe(lambda: ensure_under_directory(base, target, message, files=self.files))

    def _primary(self, target: Path) -> Path:
        return self._observe(lambda: ensure_under_download_root(self.settings, target, files=self.files))

    def _valid(self, target: Path) -> bool:
        return self._observe(lambda: self._validator(target))

    def is_trusted_path(self, target: Path) -> bool:
        if self._valid(target):
            return True
        try:
            self._primary(target)
        except (ValueError, AttributeError, OSError):
            return False
        return True

    def bonus_material(self, identifier: int, target: Path | None = None) -> list[Bonus]:
        item = self.status_item_by_id(identifier)
        if not item:
            raise FileNotFoundError("番剧不存在")
        local = item.get("local") or {}
        smb = local.get("_smb_root_id")
        if smb is not None:
            paths = local.get("paths") or []
            if (type(smb) is not int or len(paths) != 1 or not self._smb_root_validator
                    or not self._smb_root_validator(smb, Path(paths[0]))):
                return []
        return collect(self, item, self._pending_video_writers(), target)

    def video_candidates_for_item(
        self, item: dict[str, Any], episode: float, episode_kind: str = "tv"
    ) -> list[dict[str, Any]]:
        self.execution.checkpoint()
        raw_local = item.get("local")
        local = raw_local if isinstance(raw_local, dict) else {}
        paths = [Path(str(path)) for path in (local.get("paths") or []) if str(path or "").strip()]
        if not paths:
            return []
        smb_root_id = local.get("_smb_root_id")
        if smb_root_id is not None:
            validator = self._smb_root_validator
            if (type(smb_root_id) is not int or len(paths) != 1 or validator is None
                    or not self._observe(partial(validator, smb_root_id, paths[0]))):
                return []
        blocked_writers = self._pending_video_writers()
        candidates: list[dict[str, Any]] = []
        numbering = item.get("numbering") or {}
        aliases = numbering.get("episode_aliases") or {}
        season = safe_episode_int(numbering.get("season") or item.get("season"))
        expected_count = int(
            numbering.get("season_episode_count") or (item.get("summary") or {}).get("expected_count") or 0
        )
        for raw in local.get("files") or []:
            # NCED/NCOP/CM/Menu/PV 等映像即便存量行还带着集号, 也不能当成
            # 该集的播放源: 1080p 的 NCED 会按分辨率排在 1072p 正片之前。
            name = str(raw.get("name") or "")
            # SP N 与正片第 N 集共用集号: 按 kind 分组取候选, 否则 SP 卡片
            # 拿到的 file 索引会指向正片(same_episode_number 只看集号)。
            legacy_feature = (
                episode_kind == "tv" and raw.get("episode_kind") == "sp"
                and not item.get("episode_statuses") and not item.get("special_episode_statuses")
                and not item.get("installment_kind") and not expected_count
                and parse_media_episode(name)[::2] == (None, "tv")
                and len([f for f in local.get("files") or []
                         if f.get("kind") == "video" and not is_extra_release(f.get("name") or "")]) == 1
            )
            if not legacy_feature and episode_kind != "all" and str(raw.get("episode_kind") or "tv") != episode_kind:
                continue
            # A standalone SP/OVA uses its main grid. Permit numbered specials
            # there, but never turn menus, trailers or staging files into sources.
            numbered_special = episode_kind == "sp" or item.get("installment_kind") in {"sp", "ova", "recap"}
            if is_extra_release(name, allow_numbered_specials=numbered_special) or is_hardsub_staging(name):
                continue
            movie = item.get("installment_kind") == "movie" and "qb_progress" not in raw and expected_count == 1
            if not movie and not episode_matches_season(raw, season, expected_count):
                continue
            number = 0.0 if raw.get("episode") == 0 else safe_episode_number(raw.get("episode"))
            raw_episode = int(number) if number is not None and number.is_integer() else number
            # Older cached snapshots serialized integral float keys as "11.0".
            mapped_episode = aliases.get(
                str(raw_episode),
                aliases.get(str(float(raw_episode)) if raw_episode is not None else "None", raw_episode),
            )
            if raw.get("kind") != "video" or not (mapped_episode == episode == 0 or same_episode_number(mapped_episode, episode)):
                continue
            if not raw.get("completed"):
                continue
            raw_info = raw.get("media_info")
            if raw.get("truncated") is True or (isinstance(raw_info, dict) and raw_info.get("truncated") is True):
                continue
            try:
                scan_index = int(raw.get("scan_path_index") or 0)
            except (TypeError, ValueError):
                scan_index = 0
            if scan_index < 0 or scan_index >= len(paths):
                continue
            base = paths[scan_index]
            rel = str(raw.get("path_relative") or "")
            if not rel.strip() and len(paths) == 1:
                rel = str(raw.get("relative") or raw.get("name") or "")
            if not rel.strip():
                continue
            target = catalog_path = base / rel
            try:
                target = self._directory(base, target, "视频路径不在番剧目录内")
                try:
                    target = self._primary(target)
                except ValueError:
                    if not self._valid(target):
                        raise
            except ValueError:
                continue
            if not is_video(target) or is_hardsub_staging(target.name):
                continue
            try:
                stat = self._observe(partial(self.files.stat, target))
            except InterruptedError:
                raise
            except OSError:
                continue
            if not S_ISREG(stat.st_mode):
                continue
            if blocked_writers and blocks_observed_video(
                blocked_writers, catalog_path, stat, owns_pending_upload=raw.get("manual_upload_pending_qb") is True,
            ):
                continue
            expected_upload = raw.get("upload_binding_fingerprint")
            if expected_upload and upload_binding_fingerprint(stat) != expected_upload:
                continue
            # Subscription rows carry qb_progress. These and indexed sources
            # with a recorded fingerprint need a scan-time identity for admission.
            if "qb_progress" in raw or "_scanned_fingerprint" in raw:
                scanned_fingerprint = raw.get("_scanned_fingerprint")
                if not isinstance(scanned_fingerprint, str) or scan_file_fingerprint(rel, stat) != scanned_fingerprint:
                    continue
            candidates.append(
                {
                    "path": target,
                    # Mutations also need the original media root when a directory is redirected.
                    **({"_catalog_path": catalog_path} if catalog_path != target else {}),
                    "name": target.name,
                    "relative": raw.get("relative") or rel,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "_stream_version": media_file_version(stat),
                    "manual_upload": bool(raw.get("manual_upload")),
                    "source_id": str(raw.get("source_id") or ""),
                    "source_label": str(raw.get("source_label") or ""),
                    "media_info": raw.get("media_info") if isinstance(raw.get("media_info"), dict) else {},
                }
            )

        def source_order(candidate: dict[str, Any]) -> tuple[Any, ...]:
            raw_info = candidate.get("media_info")
            info = raw_info if isinstance(raw_info, dict) else {}
            codec = str(info.get("codec_name") or "").lower()
            pix_fmt = str(info.get("pix_fmt") or "").lower()
            height = int(info.get("height") or infer_video_height_from_name(str(candidate.get("name") or "")) or 0)
            managed_by_ab = not bool(candidate.get("source_id"))
            directly_compatible = codec in {"h264", "avc", "avc1"} and not any(
                token in pix_fmt for token in ("10", "12", "14", "16")
            )
            # 画面文字翻译产物排为该集默认源(安全替换: 原片保留, 仍可手选)。
            translated = 0 if is_hardsub_video(
                str(candidate.get("relative") or candidate.get("name") or "")) else 1
            return (
                translated,
                0 if managed_by_ab else 1,
                0 if directly_compatible else 1,
                -height,
                str(candidate.get("relative") or candidate.get("name") or "").casefold(),
            )

        candidates.sort(key=source_order)
        for index, candidate in enumerate(candidates):
            candidate["index"] = index
        return candidates

    _ALTERNATE_SOURCE_ENTRY_CAP = 8
    _MERGED_SOURCE_CAP = 24

    def _merge_same_subject_alternates(
        self, item: dict[str, Any], candidates: list[dict[str, Any]], episode: float, episode_kind: str,
    ) -> list[dict[str, Any]]:
        """把同一刮削条目(subject)下其他本地副本的候选并入可切换片源。

        「有几份副本就显示几个片源」: 兄弟条目(series_entries 中同 subject 的
        其他媒体条目)按各自条目基目录解析同一集/同一部影片的候选, 追加在本
        条目候选之后并带 copy_label(副本条目标题)——既有 file 索引与进度键
        保持稳定。播放候选本就只收 playable 行, 残缺副本不会混入; 同一路径
        不会因多副本登记而重复出现。
        """
        if not candidates:
            return candidates
        subject_id = (item.get("bangumi_tv") or {}).get("subject_id")
        if subject_id is None:
            return candidates
        own_id = item.get("id")
        seen_paths = {str(candidate["path"]) for candidate in candidates}
        merged = list(candidates)
        sibling_ids = [
            entry.get("id") for entry in (item.get("series_entries") or [])
            if entry.get("id") is not None and entry.get("id") != own_id
        ]
        for sibling_id in sibling_ids[: self._ALTERNATE_SOURCE_ENTRY_CAP]:
            if len(merged) >= self._MERGED_SOURCE_CAP:
                break
            try:
                sibling = self.status_item_by_id(sibling_id)
            except Exception:
                continue
            if not sibling:
                continue
            sibling_subject = (sibling.get("bangumi_tv") or {}).get("subject_id")
            if (sibling_subject != subject_id
                    or sibling.get("season", 1) != item.get("season", 1)
                    or sibling.get("installment_kind", "tv") != item.get("installment_kind", "tv")):
                continue
            for candidate in self.video_candidates_for_item(sibling, episode, episode_kind):
                path_key = str(candidate["path"])
                if path_key in seen_paths or len(merged) >= self._MERGED_SOURCE_CAP:
                    continue
                seen_paths.add(path_key)
                labeled = dict(candidate)
                labeled["copy_label"] = str(sibling.get("title") or sibling.get("raw_title") or "")
                merged.append(labeled)
        if len(merged) == len(candidates):
            return candidates
        for index, candidate in enumerate(merged):
            candidate["index"] = index
        return merged

    def ensure_media_file_path(self, target: Path) -> Path:
        self.execution.checkpoint()
        """Accept the primary download root and configured read-only media roots."""
        try:
            resolved = self._primary(target)
        except ValueError:
            if not self._valid(target):
                raise
            resolved = self._observe(lambda: self.files.resolve(target, strict=True))
        if not self._observe(lambda: self.files.is_file(resolved)):
            raise FileNotFoundError("媒体文件不存在")
        return resolved

    def video_payload(
        self, bangumi_id: int, episode: float, file_index: int = 0, episode_kind: str = "tv",
        *, source_version: str | None = None,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        if EXTERNAL_EXECUTION_CHECK.get() is None and self._foreground_activity is not None:
            self._foreground_activity()
        # Background jobs keep independent cancellation/lease ownership. Only
        # concurrent unbound foreground readers share a live inspection.
        if (self._share_selection and EXTERNAL_EXECUTION_CHECK.get() is None
                and self._selection_revision is not None):
            try:
                revision = self._observe(self._selection_revision)
                hash(revision)
            except InterruptedError:
                raise
            except Exception:
                # An unavailable revision must not extend older root policy.
                return self._video_payload(bangumi_id, episode, file_index, episode_kind, source_version)
            return self._selection_flights.run((bangumi_id, episode, episode_kind, file_index, (revision, source_version)),
                lambda: self._video_payload(bangumi_id, episode, file_index, episode_kind, source_version),
                self.execution.checkpoint)
        return self._video_payload(bangumi_id, episode, file_index, episode_kind, source_version)

    def background_video_payload(
        self, bangumi_id: int, episode: float, file_index: int, episode_kind: str, source_version: str | None,
    ) -> dict[str, Any]:
        """Reuse the complete selection policy without advertising a viewer or joining foreground flights."""
        return self._video_payload(bangumi_id, episode, file_index, episode_kind, source_version, refresh_missing=False)

    def video_payload_for_version(
        self, bangumi_id: int, episode: int | float, file_index: int, episode_kind: str, source_version: str,
    ) -> dict[str, Any]:
        return self.video_payload(bangumi_id, episode, file_index, episode_kind, source_version=source_version)

    def _video_payload(
        self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv",
        source_version: str | None = None, *, refresh_missing: bool = True,
    ) -> dict[str, Any]:
        self.execution.checkpoint()
        with playback_stage("catalog_item"):
            item = self.status_item_by_id(bangumi_id)
        if not item and refresh_missing:
            self.status_snapshot(refresh_now=True)
            item = self.status_item_by_id(bangumi_id)
        if not item:
            if source_version is not None:
                raise PlaybackSourceChanged()
            raise ValueError("状态缓存中找不到该番剧，请先刷新监控页面")
        with playback_stage("file_candidates"):
            candidates = self.video_candidates_for_item(item, episode, episode_kind)
        if not candidates and refresh_missing:
            self.status_snapshot(refresh_now=True)
            item = self.status_item_by_id(bangumi_id) or item
            candidates = self.video_candidates_for_item(item, episode, episode_kind)
        candidates = self._merge_same_subject_alternates(item, candidates, episode, episode_kind)
        selected = self._select_file(candidates, file_index, source_version)
        public_files = [
            {
                "index": int(candidate["index"]),
                "name": candidate["name"],
                "size": int(candidate["size"]),
                "manual_upload": bool(candidate.get("manual_upload")),
                "source_id": candidate.get("source_id")
                or "managed-"
                + hashlib.sha1(
                    f"{candidate['relative']}\0{candidate['size']}".encode("utf-8", errors="replace")
                ).hexdigest()[:16],
                "source_label": candidate.get("source_label") or "AniPlayer 订阅",
                "media_info": candidate.get("media_info") or {},
                **({"copy_label": candidate["copy_label"]} if candidate.get("copy_label") else {}),
                **({"source_version": media_version_token(candidate["_stream_version"])}
                   if candidate.get("_stream_version") is not None else {}),
            }
            for candidate in candidates
        ]
        episode_status = next(
            (ep for ep in item.get("episode_statuses") or []
             if (ep.get("episode") == episode == 0 or same_episode_number(ep.get("episode"), episode))
             and (episode_kind == "all" or str(ep.get("episode_kind") or "tv") == episode_kind)),
            None,
        )
        return {
            "ok": True,
            "item": item,
            "episode_status": episode_status,
            "episode": episode,
            "file": selected,
            "files": public_files,
        }

    @staticmethod
    def _select_file(
        candidates: list[dict[str, Any]], file_index: int, source_version: str | None,
    ) -> dict[str, Any]:
        hinted = candidates[file_index] if 0 <= file_index < len(candidates) else None
        if source_version is not None:
            # A file's current ordering is irrelevant once metadata identified
            # its version. Search only the already authorized episode sources.
            if hinted is not None:
                hinted_version = hinted.get("_stream_version")
                if hinted_version is not None and media_version_token(hinted_version) == source_version:
                    return hinted
            for candidate in candidates:
                observed = candidate.get("_stream_version")
                if observed is not None and media_version_token(observed) == source_version:
                    return candidate
            raise PlaybackSourceChanged()
        if not candidates:
            raise FileNotFoundError("这一集没有找到已完成落盘的视频文件")
        if hinted is None:
            raise ValueError("视频文件序号无效")
        return hinted
