from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import suppress
from contextvars import ContextVar
from datetime import date as calendar_date
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, ParamSpec, TypeVar

from ..capabilities.external import external_execution
from ..capabilities.media import MediaCatalogCapabilities, MediaRuntime
from ..catalog import scan_delta
from ..catalog.library_file_visibility import LibraryVideoVisibility
from ..catalog.media_projection import MediaCatalogProjection
from ..catalog.nfo_hints import read_nfo_hints
from ..catalog.root_scan import (
    ScanStorage,
    discover_video_stats,
    discover_videos,
    regular_scan_file,
    scan_file_fingerprint,
    scan_file_stamp,
    scan_listing_fingerprint,
    scan_mount_key,
)
from ..catalog.scan_layout import resolve_scan_layout
from ..catalog.scan_queue import plan_media_scan
from ..catalog.scan_submounts import ScanSubmounts, unavailable_mount_stamps
from ..integrations.tmdb import TmdbClient
from ..jobs import InsertOp, JobActor, JobOp, UpdateOp, resolve_job_capabilities
from ..jobs.contracts import now_iso
from ..jobs.execution import ExecutionCanceled, ExecutionLost, JobExecutionContext, StopSignal, check_stop
from ..jobs.ports import MediaJobCapabilities
from ..matroska_text import may_have_unwritten_data, path_container_is_truncated
from ..media_storage import MediaStorageBusy, MediaStorageHang
from ..playback.files import GuardedMediaFiles
from ..playback.ports import MediaFiles
from ..repositories.media import SCAN_WRITER, MediaRepository, MediaScanScopeChanged, MediaScanWriter
from ..rules.episode_evidence import directory_number, directory_numbers
from ..rules.folder_identity import (
    REAL_PERSON_TITLE_PATTERN as REAL_PERSON_TITLE_PATTERN,
)
from ..rules.folder_identity import (
    _filename_season_evidence as _filename_season_evidence,
)
from ..rules.folder_identity import (
    _folder_provider_tag_hints as _folder_provider_tag_hints,
)
from ..rules.folder_identity import (
    _refine_item_identity as _refine_item_identity,
)
from ..rules.folder_identity import (
    chinese_ordinal_number as chinese_ordinal_number,
)
from ..rules.folder_identity import (
    classify_scanned_media_episode as classify_scanned_media_episode,
)
from ..rules.folder_identity import (
    clean_media_folder_title as clean_media_folder_title,
)
from ..rules.folder_identity import (
    directory_installment_identity as directory_installment_identity,
)
from ..rules.folder_identity import (
    is_spinoff_subdir as is_spinoff_subdir,
)
from ..rules.folder_identity import mixed_tv_pack
from ..rules.folder_identity import (
    parse_folder_identity as parse_folder_identity,
)
from ..rules.folder_identity import (
    parse_media_episode as parse_media_episode,
)
from ..rules.folder_identity import (
    strip_franchise_markers as strip_franchise_markers,
)
from ..rules.media_catalog import (
    MEDIA_ID_OFFSET as MEDIA_ID_OFFSET,
)
from ..rules.media_catalog import SCAN_PROVIDER_HINTS, effective_provider_hints
from ..rules.media_catalog import (
    common_prefix_length as common_prefix_length,
)
from ..rules.media_catalog import (
    franchise_folder_name as franchise_folder_name,
)
from ..rules.media_catalog import (
    franchise_pair_key as franchise_pair_key,
)
from ..rules.media_catalog import (
    legacy_series_digest as legacy_series_digest,
)
from ..rules.media_catalog import (
    normalize_title as normalize_title,
)
from ..rules.media_catalog import (
    repair_dangling_year_paren as repair_dangling_year_paren,
)
from ..rules.media_formats import VIDEO_EXTENSIONS as VIDEO_EXTENSIONS
from ..rules.media_formats import video_extension
from ..rules.movie_bundle import movie_bundle
from ..rules.provider_ranking import MIN_REVIEW_TITLE_SIMILARITY, title_similarity
from ..rules.review_titles import (
    scrape_review_display_title as scrape_review_display_title,
)
from ..rules.scrape_evidence import (
    incompatible_candidate,
    movie_marker_free_title,
    source_identity,
    stale_binding_reset_payload,
)
from ..rules.smb_locations import read_linux_mount_table
from .media_bangumi import bangumi_candidates
from .media_bulk_rescrape import rescrape_items
from .media_manual_metadata import (
    apply_manual_metadata as apply_manual_metadata_impl,
)
from .media_manual_metadata import (
    apply_manual_overrides,
    resolve_review_candidate,
    save_manual_cover,
    sync_scrape_sidecar,
)
from .media_provider_binding import bind_provider_metadata, tmdb_media_type_order
from .media_root_diagnostics import check_media_root
from .media_root_validation import validate_media_root_values
from .movie_search import rank_candidates, recover_movie, validate_movie_detail

LOG = logging.getLogger("ab_monitor.media_library")
_SCAN_STOP: ContextVar[StopSignal | None] = ContextVar("media_scan_stop", default=None)
_PROJECTION_INIT_LOCK = threading.Lock()
_T = TypeVar("_T")
_P = ParamSpec("_P")

PSEUDO_FS_TYPES = {
    "proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "securityfs", "debugfs",
    "tracefs", "pstore", "configfs", "mqueue", "hugetlbfs", "fusectl", "rpc_pipefs",
}
SERIES_DECISION_TTL_SECONDS = 365 * 24 * 60 * 60
SERIES_REVIEW_SYNC_INTERVAL = 20.0
SERIES_RELATIONS_SYNC_INTERVAL = 30.0
SERIES_RELATIONS_BATCH = 30
SERIES_RELATIONS_TIME_BUDGET = 20.0
SERIES_RELATIONS_RETRY_SECONDS = 6 * 60 * 60
SERIES_REVIEW_RETRY_DELAY = 90.0
# waiting_input(转人工)卡的 AI 重试冷却: 瞬时 AI 故障不应把卡片永久固化在人工确认。
SERIES_REVIEW_MANUAL_RETRY_DELAY = 30 * 60.0
# AI 判定的自动重试上限: 超过后永久转人工(AI 对个别标题对可能持续无法判断,
# 无上限会陷入「重排→占槽→僵尸过期→再重排」的循环, 2026-10-13 生产实锤)。
SERIES_REVIEW_MAX_RETRIES = 3
PENDING_SCRAPE_INTERVAL_SECONDS = 15.0
# 画面识别(截帧判断番剧): 仅当标题匹配置信度低于该阈值时才值得动用视觉调用。
FRAME_IDENTIFY_SCORE_THRESHOLD = 0.6
# 视觉模型判断的采用线: 达到即免人工确认直接匹配, 否则回落人工确认。
FRAME_IDENTIFY_ACCEPT_SCORE = 0.85
FRAME_IDENTIFY_MAX_FRAMES = 3
FRAME_IDENTIFY_CACHE_TTL_SECONDS = 14 * 24 * 60 * 60
FRAME_IDENTIFY_FRAME_WIDTH = 640


def media_item_needs_scrape(item: dict[str, Any], *, full: bool, now: float | None = None) -> bool:
    if full or item.get("scrape_state") in {"pending", "unmatched", "review"}:
        return True
    if item.get("scrape_state") != "matched":
        return False
    if source_identity(item) is not item:
        return True
    age = float(now or time.time()) - float(item.get("last_scraped_at") or 0)
    ttl = 30 * 24 * 60 * 60 if (item.get("metadata") or {}).get("official_completed") else 24 * 60 * 60
    return age >= ttl


def _macos_mount_paths() -> list[dict[str, str]]:
    """Parse `mount` output on macOS where /proc/self/mountinfo is absent."""
    import subprocess

    try:
        output = subprocess.run(
            ["/sbin/mount"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    mounts: dict[str, dict[str, str]] = {}
    for line in output.splitlines():
        # /dev/disk3s1s1 on / (apfs, local, journaled)
        match = re.match(r"^.+? on (.+?) \(([^,\s]+)", line)
        if not match:
            continue
        mount_path, fs_type = match.group(1), match.group(2)
        if mount_path.startswith(("/System/Volumes", "/private/var", "/dev")):
            continue
        resolved = str(Path(mount_path).resolve())
        mounts[resolved] = {"path": resolved, "filesystem": fs_type, "source": line.split(" on ", 1)[0]}
    return sorted(mounts.values(), key=lambda row: (len(row["path"]), row["path"]))


def _safe_mount_paths(*, include_mount_identity: bool = False, only: Path | None = None) -> list[dict[str, str]]:
    mounts: dict[str, dict[str, str]] = {}
    endpoint = str(only) if only is not None else None
    for mount_path, mount in (read_linux_mount_table() or {}).items():
        if mount.filesystem in PSEUDO_FS_TYPES or mount_path.startswith(("/proc", "/sys", "/dev", "/run/credentials")):
            continue
        if endpoint is not None and mount_path != endpoint:
            continue
        resolved = mount_path if endpoint is not None else str(Path(mount_path).resolve())
        mounts[resolved] = {"path": resolved, "filesystem": mount.filesystem, "source": mount.source}
        if include_mount_identity:
            mounts[resolved]["mount_id"] = mount.mount_id
            mounts[resolved]["mount_root"] = mount.mount_root
    if not mounts and sys.platform == "darwin":
        for row in _macos_mount_paths():
            mounts[row["path"]] = row
    if not mounts and os.name == "nt":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            path = Path(f"{letter}:\\")
            if path.exists():
                mounts[str(path.resolve())] = {"path": str(path.resolve()), "filesystem": "windows", "source": letter}
    if endpoint is not None:
        return [mounts[endpoint]] if endpoint in mounts else []
    return sorted(mounts.values(), key=lambda row: (len(row["path"]), row["path"]))


class MediaLibraryService:
    def __init__(self, runtime: MediaRuntime, *, files: MediaFiles | None = None,
                 qb_index_source: Callable[[], str | None] = lambda: None):
        self.runtime = runtime
        self.files = files if files is not None else GuardedMediaFiles()
        self.qb_index_source = qb_index_source
        self.repository = MediaRepository(runtime.repository)
        self._jobs: MediaJobCapabilities | None = None
        # 富化结果缓存: 以(基础快照版本, 媒体扫描修订)为键, 5 秒 TTL。
        self._projection: MediaCatalogProjection | None = None
        self._series_review_synced_at = 0.0
        self._series_relations_synced_at = 0.0
        self._series_relation_failures: dict[int, float] = {}
        self._pending_scrape_checked_at = 0.0
        self.tmdb = TmdbClient(runtime.tmdb, self._scan_control)
        self.repository.migrate_legacy_root(
            str(self.capabilities.roots.host_path().resolve()),
            self.capabilities.roots.downloader_path(),
        )

    def _catalog_projection(self) -> MediaCatalogProjection:
        with _PROJECTION_INIT_LOCK:
            projection = getattr(self, "_projection", None)
            if projection is None:
                cached_related = getattr(self.capabilities.bangumi, "cached_related_subjects", None)
                projection = MediaCatalogProjection(
                    self.repository,
                    self.capabilities.provider_identity,
                    self._sync_series_review_jobs_throttled,
                    cached_related if callable(cached_related) else None,
                    qb_index_source=getattr(self, "qb_index_source", lambda: None),
                )
                self._projection = projection
        return projection

    @property
    def capabilities(self) -> MediaCatalogCapabilities:
        return self.runtime.media_catalog

    @staticmethod
    def _scan_control() -> JobExecutionContext | None:
        stop = _SCAN_STOP.get()
        return stop if isinstance(stop, JobExecutionContext) else None

    @staticmethod
    def _scan_checkpoint() -> None:
        stop = _SCAN_STOP.get()
        if isinstance(stop, JobExecutionContext):
            stop.checkpoint()
        else:
            check_stop(stop)

    def _scan_external(self, operation: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        self._scan_checkpoint()
        control = self._scan_control()
        with external_execution(self._scan_checkpoint, control.commit if control is not None else None):
            result = operation(*args, **kwargs)
        self._scan_checkpoint()
        return result

    def _scan_commit(self, operation: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        self._scan_checkpoint()
        stop = _SCAN_STOP.get()
        return stop.commit(lambda: operation(*args, **kwargs)) if isinstance(stop, JobExecutionContext) else operation(*args, **kwargs)

    def mounts(self) -> list[dict[str, str]]:
        return _safe_mount_paths()

    def scan_mounts(self) -> list[dict[str, str]]:
        return _safe_mount_paths(include_mount_identity=True)

    def _mount_for(self, path: Path) -> Path | None:
        resolved = path.resolve()
        matches = []
        for row in self.mounts():
            mount = Path(row["path"])
            try:
                resolved.relative_to(mount)
                matches.append(mount)
            except ValueError:
                continue
        return max(matches, key=lambda value: len(str(value)), default=None)

    def canonical_directory(self, value: str, *, must_exist: bool = True) -> Path:
        if "\x00" in value:
            raise ValueError("目录路径无效")
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("目录必须是绝对路径")
        try:
            resolved = path.resolve(strict=must_exist)
        except OSError as exc:
            raise ValueError(f"无法访问目录: {exc}") from exc
        if must_exist and not resolved.is_dir():
            raise ValueError("所选路径不是目录")
        if self._mount_for(resolved) is None:
            raise ValueError("该路径不在允许浏览的挂载文件系统中")
        return resolved

    def browse(self, raw_path: str | None) -> dict[str, Any]:
        mounts = self.mounts()
        if not raw_path:
            return {"ok": True, "path": "", "parent": None, "directories": mounts, "mounts": mounts}
        path = self.canonical_directory(raw_path)
        mount = self._mount_for(path)
        if mount is None:
            raise ValueError("目录不在可浏览挂载中")
        rows: list[dict[str, Any]] = []
        try:
            children = list(path.iterdir())
        except OSError as exc:
            raise ValueError(f"无法读取目录: {exc}") from exc
        for child in sorted(children, key=lambda value: value.name.casefold()):
            try:
                if child.is_symlink() or not child.is_dir():
                    continue
                resolved = child.resolve(strict=True)
                resolved.relative_to(mount)
            except (OSError, ValueError):
                continue
            rows.append({"name": child.name, "path": str(resolved)})
            if len(rows) >= 500:
                break
        parent = str(path.parent) if path != mount else None
        return {"ok": True, "path": str(path), "parent": parent, "directories": rows, "mount": str(mount)}

    def validate_root_values(
        self, values: dict[str, Any], *, exclude_id: int | None = None, retiring_id: int | None = None,
        smb_writable: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        roots = [root for root in self.repository.list_roots() if root["id"] != retiring_id]
        return validate_media_root_values(
            values, roots, root_id=exclude_id, canonical_directory=self.canonical_directory,
            smb_mount_key=self._managed_smb_mount_key, smb_writable=smb_writable,
        )

    def validate_root(self, root_id: int) -> dict[str, bool]:
        root = self.repository.get_root(root_id)
        if not root:
            raise KeyError(root_id)
        return check_media_root(
            root, smb_mount_key=partial(self.smb_playback_mount_key, root_id, resolve_base=False),
            sync_ready=self.capabilities.roots.ab_sync_ready,
        )

    @staticmethod
    def _titled_installment_folder(parent_name: str, child_name: str) -> bool:
        """Franchise 目录下的「标题型子目录」是否应独立成条目。

        多季合集常把每季/外传/剧场版放在带名字的子目录里
        (生产: 刀剑神域/刀剑神域 第二季, 间谍过anky/第一季, 虹咲…/四格漫)。
        子目录自身带季/年份/类型证据, 或与父目录名共享前缀时, 视为独立
        installment 目录下钻; 纯数据目录(不满足任一条件)仍并入父条目。
        仅凭前缀下钻还要求清洗出的标题不带残留括号标签——发行组的多层
        标签目录([DBD-Raws][标题][集数][规格]…)要靠括号残渣回退取得干净
        标题后才下钻(同季重复条目在系列卡层按落地集数去重)。
        """
        child_identity = parse_folder_identity(child_name)
        if (
            mixed_tv_pack(child_name)
            or int(child_identity.get("season") or 1) > 1
            or str(child_identity.get("installment_kind") or "tv") != "tv"
            or child_identity.get("year")
        ):
            return True
        parent_normalized = normalize_title(parse_folder_identity(parent_name)["title"])
        child_title = str(child_identity.get("title") or "")
        child_normalized = normalize_title(child_title)
        if not parent_normalized or not child_normalized:
            return False
        if "[" in child_title or "【" in child_title:
            return False
        if len(child_normalized) >= 4 and child_normalized.startswith(parent_normalized):
            return True
        if len(parent_normalized) >= 4 and parent_normalized.startswith(child_normalized):
            return True
        return common_prefix_length(parent_normalized, child_normalized) >= 4

    @staticmethod
    def _item_folder(root: Path, path: Path, mode: str) -> Path:
        relative = path.relative_to(root)
        if len(relative.parts) == 1:
            return root
        parts = list(relative.parts[:-1])
        if not parts:
            return root
        if mode == "single":
            return root / parts[0] if directory_installment_identity(parts[0]) else root
        if directory_installment_identity(parts[0]):
            return root / parts[0]
        work = root / parts[0]
        if len(parts) >= 2 and (
            directory_installment_identity(parts[1])
            or MediaLibraryService._titled_installment_folder(parts[0], parts[1])
        ):
            return work / parts[1]
        return work

    @staticmethod
    def _item_identity(root: Path, item_dir: Path) -> dict[str, Any]:
        segment = directory_installment_identity(item_dir.name)
        if segment:
            parent = item_dir.parent
            title_source = root.name if parent == root else parent.name
            identity = parse_folder_identity(title_source)
            parent_has_season = bool(re.search(
                r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*[季期]|"
                r"\b(?:season\s*0*\d{1,2}|s0*\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season)\b",
                title_source,
                re.IGNORECASE,
            )) or (
                # 「标题 2/Season 1」: 父目录的裸序号同样是季号证据, 不能被
                # 子目录的 "Season 1" 覆盖, 否则续作会被并进第一季。
                int(identity.get("season") or 1) > 1
                and str(identity.get("title") or "") != clean_media_folder_title(title_source)
            )
            if parent_has_season and segment.get("installment_kind") == "tv":
                segment = {**segment, "season": identity["season"]}
            if segment.get("installment_kind") == "tv":
                # "Season N" 这类纯季目录不带类型证据: 父目录的 OVA/剧场版
                # 判定不该被季目录的默认 tv 覆盖(生产: 出包王女第一季OVA/Season 1)。
                segment.pop("installment_kind", None)
            identity.update(segment)
            return identity
        return parse_folder_identity(item_dir.name if item_dir != root else root.name)

    @staticmethod
    def _nfo_hints(item_dir: Path) -> dict[str, Any]:
        return read_nfo_hints(item_dir)

    def scan_root(
        self,
        root_id: int,
        *,
        full: bool = False,
        job_id: str = "",
        stop_event: StopSignal | None = None,
        root_config: dict[str, Any] | None = None,
        work_dirs: list[str] | None = None,
    ) -> dict[str, Any]:
        config = self.repository.get_root(root_id) if root_config is None else root_config
        if not config or not config.get("enabled"):
            raise ValueError("媒体目录不存在或已停用")
        root = Path(str(config["host_path"]))
        scan_started_at = time.time()
        binding = _SCAN_STOP.set(stop_event)
        writer_binding = SCAN_WRITER.set(None)

        def canceled() -> bool:
            return bool(
                (stop_event is not None and stop_event.is_set())
                or (job_id and self.jobs.execution.cancel_requested(job_id))
            )
        try:
            token = self._scan_commit(self.repository.begin_root_scan, root_id, config)
            storage: ScanStorage | None = None
            submounts: ScanSubmounts | None = None
            write_path = root

            def verify_storage() -> None:
                if storage is not None:
                    storage.require_same_root(root)
                if submounts is not None and submounts.storage:
                    submounts.require_same_path(write_path)

            SCAN_WRITER.set(MediaScanWriter(root_id, token, verify_storage))
            root = self.canonical_directory(str(root))
            smb = config.get("mount_type") == "smb"
            smb_config = (str(config.get("smb_server") or ""), str(config.get("smb_share") or ""))
            mounts = self.scan_mounts()
            storage = ScanStorage.capture(root, smb, mounts, smb_config=smb_config)
            previous_mount = self.repository.root_scan_mount_key(root_id)
            # A configured SMB source has an explicit binding. A legacy hash
            # may have been recorded while the endpoint mounted the wrong share.
            if previous_mount and storage.mount_key != previous_mount and not (smb and any(smb_config)):
                raise OSError("媒体挂载与上次成功扫描不一致")
            depth = int(config.get("recursive_depth") or 5)
            patterns = list(config.get("ignore_patterns") or [])
            previous_submounts, previous_layout = self.repository.root_scan_submounts(root_id)
            submounts = ScanSubmounts.capture(root, mounts, previous_submounts, depth, patterns)

            def verify_mount_table() -> None:
                current = self.scan_mounts()
                if (ScanStorage.capture(root, smb, current, smb_config=smb_config) != storage
                        or ScanSubmounts.capture(root, current, previous_submounts, depth, patterns) != submounts):
                    raise OSError("扫描期间媒体挂载已变更")

            unavailable: frozenset[Path] = frozenset()
            mode_hint = str(config.get("layout_mode") or "auto")
            starts = scan_delta.import_dirs(root, work_dirs or [], previous_layout if mode_hint == "auto" else mode_hint,
                                            depth, patterns) if not full and not submounts.storage and previous_mount == storage.mount_key and previous_mount else []
            if starts:
                videos = [p for start in starts for p, _ in discover_video_stats(root, depth, patterns, canceled, start=start)]
            elif submounts.storage:
                observed, unavailable = submounts.discover(root, depth, patterns, canceled)
                videos = [path for path, _ in observed]
            else:
                videos = discover_videos(root, depth, patterns, canceled)
            verify_mount_table()
            grouped: dict[Path, list[Path]] = defaultdict(list)
            mode, remembered_layout = resolve_scan_layout(
                root, videos, str(config.get("layout_mode") or "auto"), previous_layout,
                self._item_folder, partial(self.repository.scan_file_owners, root_id), partial=bool(unavailable),
            )
            for path in videos:
                grouped[self._item_folder(root, path, mode)].append(path)
            seen_item_ids: set[int] = set()
            seen_file_ids: set[int] = set()
            listing_stamps = list(unavailable_mount_stamps(root, unavailable))
            folders = [p.relative_to(root).as_posix() for p in grouped] if starts else []
            index = self.repository.scan_index(root_id, folders) if grouped else {}
            counts = dict(added=0, modified=0, reused=0, probe_pending=0)
            changed_files = 0
            frame_identified = 0
            total = max(1, len(videos))
            processed = 0
            for item_dir, item_videos in sorted(grouped.items(), key=lambda pair: str(pair[0]).casefold()):
                self._scan_checkpoint()
                write_path = item_dir
                if submounts.storage:
                    submounts.require_same_path(item_dir)
                identity = self._item_identity(root, item_dir)
                identity = _refine_item_identity(identity, [path.name for path in item_videos])
                provider_hints = self._nfo_hints(item_dir)
                for key, value in _folder_provider_tag_hints(item_dir.name).items():
                    provider_hints.setdefault(key, value)
                relative_item = "." if item_dir == root else item_dir.relative_to(root).as_posix()
                relatives = [path.relative_to(item_dir).as_posix() for path in item_videos]
                batch_numbers = directory_numbers(relatives)
                bundle = movie_bundle(relatives) if identity["installment_kind"] in {"tv", "movie"} else None
                if bundle:
                    identity = bundle.refine(identity, item_dir.name)
                parsed: dict[str, tuple[float | None, int, str]] = {}
                for video in item_videos:
                    self._scan_checkpoint()
                    rel = video.relative_to(item_dir).as_posix()
                    if bundle and rel in (bundle.feature, bundle.companion):
                        parsed[rel] = (1.0, 1, "tv") if rel == bundle.feature else (None, 1, "sp")
                        continue
                    number, file_season, kind = classify_scanned_media_episode(
                        video.name, rel.rpartition("/")[0], str(identity.get("installment_kind") or "tv"),
                        int(identity["season"]),
                    )
                    number = directory_number(rel, number, kind, batch_numbers)
                    parsed[rel] = (number, file_season, kind)
                item = self._scan_commit(self.repository.upsert_item,
                    root_id,
                    relative_item,
                    {
                        "folder_name": item_dir.name,
                        "scrape_state": "pending",
                        "metadata": {
                            SCAN_PROVIDER_HINTS: provider_hints,
                            "scan_movie_title": bundle.title if bundle else "",
                            "scan_file_count": len(item_videos),
                            "scan_episode_count": len({n for n, _, k in parsed.values() if n is not None and k == "tv"}),
                        },
                        **identity,
                    },
                )
                seen_item_ids.add(int(item["id"]))
                for path in sorted(item_videos):
                    if job_id and processed and processed % min(32, max(4, total // 64)) == 0:
                        self.jobs.execution.progress(
                            job_id,
                            token=stop_event.token if isinstance(stop_event, JobExecutionContext) else "",
                            percent=min(72, 8 + int(processed / total * 64)),
                            message=f"已检查 {processed}/{len(videos)}，新增 {counts['added']}，变化 {counts['modified']}，复用 {counts['reused']}。",
                        )
                    if canceled():
                        self._scan_checkpoint()
                        raise InterruptedError("扫描已取消")
                    try:
                        write_path = path
                        if submounts.storage:
                            submounts.require_same_path(path)
                        stat = regular_scan_file(path, root)
                        if stat is None:
                            continue
                        rel = path.relative_to(item_dir).as_posix()
                        fingerprint = scan_file_fingerprint(rel, stat)
                        episode, season, episode_kind = parsed[rel]
                        old = index.get((relative_item, rel), {})
                        if not full and scan_delta.reusable(old, fingerprint, parsed[rel], scan_started_at):
                            # A cached codec and duration do not prove that a preallocated
                            # download was ever filled. Recheck suspect old versions only.
                            info = old["media_info"] or {}
                            if (info and not info.get("truncated") and may_have_unwritten_data(stat)
                                    and self._scan_external(path_container_is_truncated, path, require_hole=True)):
                                current = regular_scan_file(path, root)
                                if current is not None and scan_file_fingerprint(rel, current) == fingerprint:
                                    changed_files += int(self._scan_commit(
                                        self.repository.save_file_probe, int(old["id"]), fingerprint,
                                        {**info, "truncated": True},
                                    ))
                            seen_file_ids.add(int(old["id"]))
                            listing_stamps.append(scan_file_stamp(path.relative_to(root).as_posix(), stat))
                            counts["reused"] += 1
                            counts["probe_pending"] += int(not old["media_info"])
                            processed += 1
                            continue
                        counts["added"] += int(not old)
                        counts["modified"] += int(bool(old) and old["fingerprint"] != fingerprint)
                        existing, changed = self._scan_commit(self.repository.upsert_file,
                            int(item["id"]),
                            rel,
                            {
                                "filename": path.name,
                                "size": stat.st_size,
                                "mtime_ns": stat.st_mtime_ns,
                                "fingerprint": fingerprint,
                                "episode": episode,
                                "season": season,
                                "episode_kind": episode_kind,
                            },
                        )
                        existing_info = existing.get("media_info") or {}
                        if changed or full or not existing_info:
                            media_info = self._scan_external(self.capabilities.video_metadata, path)
                            current = regular_scan_file(path, root)
                            if current is None:
                                continue
                            counts["probe_pending"] += int(not media_info)
                            if not media_info and scan_file_fingerprint(rel, current) == fingerprint:
                                self._scan_commit(self.repository.state.set_cache, "scan_probe_failure",
                                                  str(existing["id"]), fingerprint, expires_at=time.time() + 3600)
                            if media_info and scan_file_fingerprint(rel, current) == fingerprint:
                                if self._scan_external(path_container_is_truncated, path):
                                    media_info = {**media_info, "truncated": True}
                                saved: bool = self._scan_commit(
                                    self.repository.save_file_probe, int(existing["id"]), fingerprint, media_info,
                                )
                                changed_files += int(saved)
                        elif not existing_info.get("truncated") and self._scan_external(path_container_is_truncated, path):
                            current = regular_scan_file(path, root)
                            if current is not None and scan_file_fingerprint(rel, current) == fingerprint:
                                saved_trunc: bool = self._scan_commit(
                                    self.repository.save_file_probe,
                                    int(existing["id"]),
                                    fingerprint,
                                    {**existing_info, "truncated": True},
                                )
                                changed_files += int(saved_trunc)
                        seen_file_ids.add(int(existing["id"]))
                        listing_stamps.append(scan_file_stamp(path.relative_to(root).as_posix(), stat))
                    except FileNotFoundError:
                        # 文件在枚举后被并发取回/移动改名(.part 替换)而消失: 跳过该
                        # 文件, 保留其余入库成果, 下轮扫描再收录新文件(生产实锤:
                        # 网盘取回与增量扫描并发时整轮扫描曾因此 FileNotFoundError 崩溃)。
                        LOG.info("scan skip vanished file path=%s", path)
                        continue
                    processed += 1
                if media_item_needs_scrape(item, full=full):
                    try:
                        write_path = item_dir
                        outcome = self.scrape_item(int(item["id"]), force=full)
                        if isinstance(outcome, dict) and outcome.get("frame_identify") == "auto":
                            frame_identified += 1
                    except (InterruptedError, MediaScanScopeChanged):
                        raise
                    except Exception as exc:
                        # 单条目刮削失败(如刮削候选唯一键冲突)只跳过该条目,
                        # 不让整轮扫描失败丢掉其余条目的入库成果。
                        LOG.warning("scrape_item failed item=%s type=%s: %s",
                                    item.get("id"), type(exc).__name__, exc)
            if Path(str(config["host_path"])).resolve(strict=True) != root:
                raise OSError("扫描期间媒体挂载已变更")
            verify_mount_table()
            if starts:
                # A partial import has no authority over missing files, mount baseline or periodic due time.
                self._scan_commit(self.repository.update_root_scan_state, root_id, status="online", error="",
                                  scope=config, scan_started_at=scan_started_at)
                self._scan_commit(self.sync_review_jobs)
                return {"root_id":root_id,"items":len(grouped),"files":len(videos),"changed_files":changed_files,
                        "frame_identified":frame_identified,"targeted":True,**counts}
            self._scan_commit(
                self.repository.mark_missing_after_scan, root_id, seen_item_ids, seen_file_ids,
                scope=config, scan_started_at=scan_started_at, mount_key=storage.mount_key,
                listing_fingerprint=scan_listing_fingerprint(listing_stamps),
                submounts=submounts.known, layout=remembered_layout,
                unavailable_mounts=frozenset(PurePosixPath(path.relative_to(root)) for path in unavailable),
            )
            self._scan_commit(self.sync_review_jobs)
            return {
                "root_id": root_id,
                "items": len(grouped),
                "files": len(videos),
                "changed_files": changed_files,
                **counts,
                "frame_identified": frame_identified,
                **({"unavailable_mounts": len(unavailable)} if unavailable else {}),
            }
        except InterruptedError:
            if not isinstance(stop_event, JobExecutionContext):
                with suppress(MediaScanScopeChanged):
                    self.repository.update_root_scan_state(
                        root_id, status="online", error="扫描已取消", scope=config, scan_started_at=scan_started_at,
                    )
            raise
        except MediaScanScopeChanged:
            raise
        except Exception as exc:
            with suppress(MediaScanScopeChanged):
                self._scan_commit(
                    self.repository.update_root_scan_state, root_id, status="offline",
                    error=f"{type(exc).__name__}: {exc}", scope=config, scan_started_at=scan_started_at,
                )
            raise
        finally:
            SCAN_WRITER.reset(writer_binding)
            _SCAN_STOP.reset(binding)

    def _bangumi_candidates(self, item: dict[str, Any], force: bool = False) -> list[dict[str, Any]]:
        return bangumi_candidates(self, source_identity(item), force)

    def _tmdb_candidates(self, item: dict[str, Any], force: bool = False) -> list[dict[str, Any]]:
        item = source_identity(item)
        root = self.repository.get_root(int(item["root_id"]))
        if not root:
            raise FileNotFoundError("媒体目录不存在")
        query = clean_media_folder_title(str(item.get("title") or item.get("folder_name") or ""))
        if not query:
            # 与 _bangumi_candidates 同规则: 类型词目录(「剧场版」)清洗后为空,
            # 用系列基名兜底, 否则 TMDB 源对这类条目永远空手。
            query = franchise_folder_name(str(item.get("relative_path") or ""))
            if not query:
                return []
        kind = str(item.get("installment_kind") or "tv")
        search_query = movie_marker_free_title(query) or query if kind == "movie" else query
        rows = self._scan_external(self.tmdb.search,
            search_query,
            language=str(root["metadata_language"]),
            year=item.get("year"),
            force=force,
        )
        candidates: list[dict[str, Any]] = []
        for row in rows[:12]:
            title = str(row.get("name") or row.get("title") or row.get("original_name") or row.get("original_title") or "")
            date = str(row.get("first_air_date") or row.get("release_date") or "")
            year = int(date[:4]) if re.match(r"^\d{4}", date) else None
            lexical_score = max(title_similarity(query, title), title_similarity(search_query, title))
            if lexical_score < MIN_REVIEW_TITLE_SIMILARITY:
                continue
            score = lexical_score
            if item.get("year") and year:
                score += 0.08 if int(item["year"]) == year else -min(0.16, abs(int(item["year"]) - year) * 0.04)
            media_type = str(row.get("media_type") or "tv").casefold()
            if kind == "movie":
                score += 0.08 if media_type == "movie" else -0.25
            elif kind == "tv" and media_type == "movie":
                score -= 0.18
            candidate: dict[str, Any] = {
                "provider": "tmdb", "provider_id": str(row.get("id")), "title": title,
                "year": year, "score": round(max(0, min(1, score)), 4), "payload": row,
                "candidate_kind": "movie" if media_type == "movie" else "tv",
            }
            if incompatible_candidate(item, candidate) and not effective_provider_hints(item.get("metadata")):
                candidate["score"] = min(0.86, float(candidate["score"]))
                candidate["structural_conflict"] = True
            candidates.append(candidate)
        return sorted(candidates, key=lambda row: -float(row["score"]))

    def _metadata_from_candidate(self, candidate: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        provider = candidate["provider"]
        refresh = bool(item.get("_force_refresh"))
        # A scheduled scan must not replace previously published details or
        # pending choices with a partial response after a provider outage.
        keep_existing = refresh or item.get("scrape_state") in {"matched", "review"}
        if provider == "bangumi":
            subject = candidate.get("payload") if candidate.get("detail_loaded") else self._scan_external(
                self.capabilities.bangumi.subject, int(candidate["provider_id"]), force_refresh=refresh,
            )
            subject = subject or candidate.get("payload") or {}
            if subject.get("id") is not None and str(subject["id"]) != str(candidate["provider_id"]):
                raise ValueError("条目详情与所选条目不一致")
            validate_movie_detail(candidate, subject)
            images = subject.get("images") if isinstance(subject.get("images"), dict) else {}
            rating = subject.get("rating") if isinstance(subject.get("rating"), dict) else {}
            date = str(subject.get("date") or "")
            episode_metadata: list[dict[str, Any]] = []
            try:
                episodes = self._scan_external(
                    self.capabilities.bangumi.episodes, int(candidate["provider_id"]), force_refresh=refresh,
                ) or []
            except InterruptedError:
                raise
            except Exception as exc:
                if keep_existing:
                    raise
                LOG.info("Bangumi episode metadata unavailable subject=%s: %s", candidate["provider_id"], exc)
                episodes = []
            for episode in episodes:
                if episode.get("subject_id") is not None and str(episode["subject_id"]) != str(candidate["provider_id"]):
                    raise ValueError("分集详情与所选条目不一致")
                number = episode.get("sort") if episode.get("sort") is not None else episode.get("ep")
                if number is None:
                    continue
                try:
                    number = float(number)
                except (TypeError, ValueError):
                    continue
                episode_metadata.append({
                    "episode": number,
                    "title": str(episode.get("name_cn") or episode.get("name") or ""),
                    "original_title": str(episode.get("name") or ""),
                    "airdate": str(episode.get("airdate") or ""),
                    "provider_id": episode.get("id"),
                    "image": "",
                })
            if (not episode_metadata and (item.get("metadata") or {}).get("episodes")
                    and str(item.get("bangumi_subject_id")) == str(candidate["provider_id"])):
                raise ValueError("未取得已有条目的分集详情")
            expected_episodes = int(subject.get("eps") or subject.get("total_episodes") or 0)
            dated_episodes = [row["airdate"] for row in episode_metadata if re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["airdate"])]
            platform = str(subject.get("platform") or "").strip().lower()
            movie_platform = platform in {"剧场版", "劇場版"} or "movie" in platform
            if movie_platform and expected_episodes <= 1:
                # 剧场版 Bangumi 条目的分集行缺失或 airdate 无效(Bangumi 数据
                # 波动): 单集本体就是作品, 条目放送日已过即视为官方完结。不能
                # 套 TV 的分集行数判定, 否则永远判「放送中」把合并系列卡拖成
                # 「等待更新」。
                official_completed = bool(
                    date and re.match(r"^\d{4}-\d{2}-\d{2}", date)
                    and date <= calendar_date.today().isoformat()
                )
            else:
                official_completed = bool(
                    expected_episodes
                    and len(episode_metadata) >= expected_episodes
                    and dated_episodes
                    and max(dated_episodes) <= calendar_date.today().isoformat()
                )
            metadata = {
                "title": str(subject.get("name_cn") or subject.get("name") or item["title"]),
                "original_title": str(subject.get("name") or ""),
                "normalized_title": normalize_title(str(subject.get("name_cn") or subject.get("name") or item["title"])),
                "year": int(date[:4]) if re.match(r"^\d{4}", date) else item.get("year"),
                "bangumi_subject_id": int(subject.get("id") or candidate["provider_id"]),
                "metadata": {
                    "summary": subject.get("summary") or "", "images": images, "rating": rating,
                    "eps": expected_episodes,
                    "air_date": date, "platform": subject.get("platform") or "",
                    "source": "bangumi", "episodes": episode_metadata,
                    "official_completed": official_completed,
                },
            }
            # 类型以「平台 + 目录显式标记」为准, 可纠正存量误判:
            # 剧场版平台 -> movie; 目录 SP/OVA/剧场版/新编集 -> 对应类型;
            # 平台是 TV 而条目误存 movie 时纠回 tv。
            folder_kind = str(parse_folder_identity(clean_media_folder_title(
                str(item.get("title") or item.get("folder_name") or "")
            )).get("installment_kind") or "tv")
            if candidate.get("scan_season"):
                metadata["season"] = candidate["scan_season"]
            if movie_platform:
                metadata["installment_kind"] = "movie"
            elif candidate.get("scan_kind"):
                metadata["installment_kind"] = candidate["scan_kind"]
            elif folder_kind in {"movie", "ova", "sp", "recap", "reedit"}:
                metadata["installment_kind"] = folder_kind
            elif folder_kind == "tv" and str(item.get("installment_kind") or "tv") == "movie":
                metadata["installment_kind"] = "tv"
            return metadata
        media_type = str((candidate.get("payload") or {}).get("media_type") or "tv")
        root = self.repository.get_root(int(item["root_id"]))
        if not root:
            raise FileNotFoundError("媒体目录不存在")
        detail = self._scan_external(self.tmdb.detail, media_type, int(candidate["provider_id"]), language=str(root["metadata_language"]), force=refresh)
        if detail.get("id") is not None and str(detail["id"]) != str(candidate["provider_id"]):
            raise ValueError("条目详情与所选条目不一致")
        raw_external = detail.get("external_ids")
        external: dict[str, Any] = raw_external if isinstance(raw_external, dict) else {}
        title = str(detail.get("name") or detail.get("title") or candidate["title"])
        date = str(detail.get("first_air_date") or detail.get("release_date") or "")
        season_number = int(item.get("season") or 1)
        tmdb_episode_metadata: list[dict[str, Any]] = []
        if media_type == "tv":
            try:
                season_payload = self._scan_external(self.tmdb.season,
                    int(candidate["provider_id"]),
                    season_number,
                    language=str(root["metadata_language"]), force=refresh,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                if keep_existing:
                    raise
                LOG.info("TMDB episode metadata unavailable item=%s: %s", item.get("id"), exc)
            else:
                if season_payload.get("season_number") is not None and int(season_payload["season_number"]) != season_number:
                    raise ValueError("季度详情与所选季度不一致")
                for episode in season_payload.get("episodes") or []:
                    if ((episode.get("show_id") is not None and str(episode["show_id"]) != str(candidate["provider_id"]))
                            or (episode.get("season_number") is not None and int(episode["season_number"]) != season_number)):
                        raise ValueError("分集详情与所选条目或季度不一致")
                    try:
                        number = float(episode.get("episode_number"))
                    except (TypeError, ValueError):
                        continue
                    still = str(episode.get("still_path") or "")
                    tmdb_episode_metadata.append({
                        "episode": number,
                        "title": str(episode.get("name") or ""),
                        "original_title": str(episode.get("name") or ""),
                        "airdate": str(episode.get("air_date") or ""),
                        "provider_id": episode.get("id"),
                        "image": f"https://image.tmdb.org/t/p/w780{still}" if still else "",
                    })
        if (media_type == "tv" and not tmdb_episode_metadata
                and (item.get("metadata") or {}).get("episodes")
                and str(item.get("tmdb_id")) == str(candidate["provider_id"])):
            raise ValueError("未取得已有季度的分集详情")
        tmdb_eps = 1 if media_type == "movie" else len(tmdb_episode_metadata)
        if media_type == "tv" and not tmdb_eps:
            for season_row in detail.get("seasons") or []:
                if isinstance(season_row, dict) and int(season_row.get("season_number") or 0) == season_number:
                    tmdb_eps = int(season_row.get("episode_count") or 0)
                    break
            if not tmdb_eps:
                tmdb_eps = int(detail.get("number_of_episodes") or 0)
        today = calendar_date.today().isoformat()
        movie_released = bool(date and date <= today)
        tmdb_result: dict[str, Any] = {
            "title": title, "original_title": str(detail.get("original_name") or detail.get("original_title") or ""),
            "normalized_title": normalize_title(title),
            "year": int(date[:4]) if re.match(r"^\d{4}", date) else item.get("year"),
            "tmdb_id": int(candidate["provider_id"]), "tmdb_media_type": media_type,
            "imdb_id": str(external.get("imdb_id") or ""),
            "metadata": {
                "summary": detail.get("overview") or "", "rating": {"score": detail.get("vote_average"), "total": detail.get("vote_count")},
                "images": {
                    "large": f"https://image.tmdb.org/t/p/w780{detail.get('poster_path')}" if detail.get("poster_path") else "",
                    "backdrop": f"https://image.tmdb.org/t/p/w1280{detail.get('backdrop_path')}" if detail.get("backdrop_path") else "",
                },
                "eps": tmdb_eps,
                "air_date": date, "source": "tmdb", "external_ids": external,
                "episodes": tmdb_episode_metadata,
                "official_completed": bool(
                    (media_type == "movie" and movie_released)
                    or str(detail.get("status") or "").casefold() in {"ended", "canceled", "cancelled"}
                ),
            },
        }
        if media_type == "movie":
            tmdb_result["installment_kind"] = "movie"
        return tmdb_result

    def _hint_candidates(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        hints = effective_provider_hints(item.get("metadata"))
        confirmed = (item.get("metadata") or {}).get("binding_confirmed")
        if confirmed and confirmed == item.get("bangumi_subject_id"):
            hints["bangumi_subject_id"] = confirmed
        rows: list[dict[str, Any]] = []
        if hints.get("bangumi_subject_id"):
            try:
                subject = self._scan_external(self.capabilities.bangumi.subject, int(hints["bangumi_subject_id"])) or {}
                if subject:
                    rows.append({
                        "provider": "bangumi", "provider_id": str(subject["id"]),
                        "title": subject.get("name_cn") or subject.get("name") or item["title"],
                        "year": item.get("year"), "score": 1.0, "payload": subject,
                        "hinted": True,
                    })
            except InterruptedError:
                raise
            except Exception as exc:
                LOG.warning("Bangumi NFO hint failed item=%s: %s", item.get("id"), exc)
        if hints.get("tmdb_id") and self._scan_external(self.tmdb.enabled):
            root = self.repository.get_root(int(item.get("root_id") or 0)) or {}
            language = str(root.get("metadata_language") or "zh-CN")
            for media_type in tmdb_media_type_order(item, hints):
                try:
                    detail = self._scan_external(
                        self.tmdb.detail, media_type, int(hints["tmdb_id"]), language=language,
                    )
                except InterruptedError:
                    raise
                except Exception:
                    continue
                if detail.get("id"):
                    rows.append({
                        "provider": "tmdb", "provider_id": str(detail["id"]),
                        "title": detail.get("name") or detail.get("title") or item["title"],
                        "year": item.get("year"), "score": 1.0,
                        "payload": {**detail, "media_type": media_type}, "hinted": True,
                    })
                    break
        return rows

    @staticmethod
    def _fill_missing_metadata(primary: dict[str, Any], supplemental: dict[str, Any]) -> dict[str, Any]:
        merged = copy.deepcopy(primary)
        current = merged.setdefault("metadata", {})
        extra = supplemental.get("metadata") or {}
        for key in ("summary", "eps", "air_date", "platform", "external_ids", "episodes", "official_completed"):
            if not current.get(key) and extra.get(key):
                current[key] = extra[key]
        current_images = current.setdefault("images", {})
        for key, value in (extra.get("images") or {}).items():
            if value and not current_images.get(key):
                current_images[key] = value
        if not current.get("rating") and extra.get("rating"):
            current["rating"] = extra["rating"]
        for key in ("tmdb_id", "tmdb_media_type", "imdb_id", "bangumi_subject_id"):
            if not merged.get(key) and supplemental.get(key):
                merged[key] = supplemental[key]
        return merged

    def _supplement_metadata(self, selected: dict[str, Any], item: dict[str, Any], primary: dict[str, Any]) -> dict[str, Any]:
        if selected.get("provider") == "bangumi" and self._scan_external(self.tmdb.enabled):
            try:
                rows = self._tmdb_candidates({**item, "title": primary.get("title") or item.get("title")}, force=bool(item.get("_force_refresh")))
                if rows and float(rows[0].get("score") or 0) >= 0.78:
                    return self._fill_missing_metadata(primary, self._metadata_from_candidate(rows[0], item))
            except InterruptedError:
                raise
            except Exception as exc:
                LOG.info("TMDB supplemental metadata unavailable item=%s: %s", item.get("id"), exc)
        elif selected.get("provider") == "tmdb":
            try:
                rows = self._bangumi_candidates({**item, "title": primary.get("title") or item.get("title")}, force=bool(item.get("_force_refresh")))
                if rows and float(rows[0].get("score") or 0) >= 0.78:
                    return self._fill_missing_metadata(primary, self._metadata_from_candidate(rows[0], item))
            except InterruptedError:
                raise
            except Exception as exc:
                LOG.info("Bangumi supplemental metadata unavailable item=%s: %s", item.get("id"), exc)
        return primary

    def _frame_identify_enabled(self) -> bool:
        """AI 设置开关: 低置信度时允许截帧画面识别。"""
        try:
            ai = self.capabilities.configuration.private_payload().get("ai")
        except Exception:
            return False
        return bool(isinstance(ai, dict) and ai.get("scrape_frame_identify"))

    def _extract_video_frames(self, path: Path, count: int = FRAME_IDENTIFY_MAX_FRAMES) -> list[bytes]:
        """Seek-based JPEG frame grabs; empty list when ffmpeg or duration unavailable."""
        duration = 0.0
        with suppress(Exception):
            meta = self._scan_external(self.capabilities.video_metadata, path) or {}
            duration = float(meta.get("duration") or 0)
        self._scan_checkpoint()
        if duration <= 0:
            return []
        fractions = (0.12, 0.5, 0.85)
        frames: list[bytes] = []
        ffmpeg = self._scan_external(self.capabilities.ffmpeg_path)
        for fraction in fractions[: max(1, count)]:
            try:
                result = self._scan_external(subprocess.run,
                    [
                        ffmpeg, "-hide_banner", "-loglevel", "error",
                        "-ss", f"{max(0.0, duration * fraction):.2f}",
                        "-i", str(path),
                        "-frames:v", "1",
                        "-vf", f"scale='min({FRAME_IDENTIFY_FRAME_WIDTH},iw)':-2",
                        "-q:v", "5",
                        "-f", "image2", "pipe:1",
                    ],
                    capture_output=True, timeout=25, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                break
            if result.returncode != 0 or not result.stdout:
                continue
            frames.append(result.stdout)
        return frames

    def _identify_by_frames(self, item: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
        """截帧交给视觉模型在候选中辨认番剧。

        拿到视觉回答时返回 {"row": 候选行或 None, "confidence": float,
        "explanation": str} -- row 为 None 或置信度未达采用线都表示"无法确定",
        由调用方回落人工确认并把 explanation 带给确认者; None 仅表示
        前置条件不满足或调用失败(无 AI/无视频/无帧/缓存判定不可用)。
        """
        if not candidates:
            return None
        client = self._scan_external(self.capabilities.model)
        if not client.available():
            return None
        usable = [
            row for row in candidates
            if row.get("provider") and row.get("provider_id")
        ][:10]
        if not usable:
            return None
        files = self.repository.files_for_item(int(item["id"]), include_path=True) if item.get("id") is not None else []
        videos = [
            row for row in files
            if video_extension(Path(str(row.get("relative_path") or ""))) in VIDEO_EXTENSIONS
        ]
        if not videos:
            return None
        biggest = max(videos, key=lambda row: int(row.get("size") or 0))
        root = self.repository.get_root(int(item["root_id"])) or {}
        item_directory = Path(str(root.get("host_path") or "")) / str(item.get("relative_path") or ".")
        video_path = item_directory / str(biggest.get("relative_path") or "")
        if not video_path.is_file():
            return None
        cache_key = hashlib.sha256(json.dumps({
            "context_version": 2,
            "file": biggest.get("fingerprint") or f"{biggest.get('relative_path')}:{biggest.get('size')}:{biggest.get('mtime_ns')}",
            "title": item.get("title"), "season": item.get("season"), "kind": item.get("installment_kind"),
            "candidates": [(row.get("provider"), row.get("provider_id")) for row in usable],
        }, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        cached = self._scan_external(self.capabilities.cache.get, "media_scrape_frame", cache_key, FRAME_IDENTIFY_CACHE_TTL_SECONDS)
        if isinstance(cached, dict):
            return self._frame_match_from_payload(cached, usable)
        frames = self._extract_video_frames(video_path)
        if not frames:
            return None
        public_candidates = [
            {"provider": row.get("provider"), "provider_id": row.get("provider_id"),
             "title": row.get("title"), "year": row.get("year")}
            for row in usable
        ]
        content: list[dict[str, Any]] = [
            {"type": "text", "text": json.dumps({
                "媒体目录名": item.get("title") or item.get("folder_name"),
                "类型": item.get("installment_kind"),
                "季": None if item.get("installment_kind") == "movie" else item.get("season"),
                "候选": public_candidates,
            }, ensure_ascii=False)},
        ]
        for frame in frames[:FRAME_IDENTIFY_MAX_FRAMES]:
            content.append({
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(frame).decode("ascii")},
            })
        try:
            response = self._scan_external(client.chat_json, [
                {"role": "system", "content": (
                    "你是番剧画面辨认器。根据截图画面从候选中选出与画面一致的番剧，"
                    "只能选择给定候选里的 provider+provider_id，或回答 unknown；禁止编造新 ID。"
                    "注意区分同系列不同季/篇章的候选，结合候选标题与画面风格判断。"
                    "输出 JSON：{\"provider\":string,\"provider_id\":string,\"confidence\":number,\"explanation\":string}。"
                    "画面与候选都不足以确定时 provider 填 unknown 且 confidence 低于 0.5。"
                )},
                {"role": "user", "content": content},
            ], max_tokens=500)
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.info("frame identify call failed item=%s type=%s", item.get("id"), type(exc).__name__)
            return None
        provider = str(response.get("provider") or "")
        provider_id = str(response.get("provider_id") or "")
        try:
            confidence = max(0.0, min(1.0, float(response.get("confidence") or 0)))
        except (TypeError, ValueError):
            confidence = 0.0
        explanation = str(response.get("explanation") or "")[:1000]
        payload = {"provider": provider, "provider_id": provider_id, "confidence": confidence, "explanation": explanation}
        self._scan_commit(self.capabilities.cache.set, "media_scrape_frame", cache_key, payload)
        return self._frame_match_from_payload(payload, usable)

    def _frame_match_from_payload(self, payload: dict[str, Any], usable: list[dict[str, Any]]) -> dict[str, Any]:
        provider = str(payload.get("provider") or "")
        provider_id = str(payload.get("provider_id") or "")
        try:
            confidence = max(0.0, min(1.0, float(payload.get("confidence") or 0)))
        except (TypeError, ValueError):
            confidence = 0.0
        explanation = str(payload.get("explanation") or "")[:1000]
        row = next((r for r in usable if r.get("provider") == provider and str(r.get("provider_id")) == provider_id), None)
        if row is None or confidence < FRAME_IDENTIFY_ACCEPT_SCORE:
            return {"row": None, "confidence": confidence, "explanation": explanation}
        return {"row": row, "confidence": confidence, "explanation": explanation}

    def _llm_rank_candidates(self, item: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return rank_candidates(self, item, candidates)

    @staticmethod
    def _apply_manual_overrides(metadata: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        """Keep user-edited title/year/cover across provider rescrapes."""
        return apply_manual_overrides(metadata, item)

    def scrape_item(self, item_id: int, *, force: bool = False) -> dict[str, Any]:
        item = self.repository.get_item(item_id)
        if not item:
            raise KeyError(item_id)
        root = self.repository.get_root(int(item["root_id"])) or {}
        item = {**item, "_force_refresh": force}
        candidates: list[dict[str, Any]] = self._hint_candidates(item)
        stored = item.get("metadata") or {}
        pin = (stored.get("provider_hints") or {}).get("bangumi_subject_id") or stored.get("binding_confirmed")
        # Older scans have no file evidence snapshot. Support direct rescrape without a filesystem walk.
        if (not pin and "scan_movie_title" not in stored and item.get("installment_kind") == "tv"
                and item.get("scrape_state") == "matched" and not stored.get("manual")):
            bundle = movie_bundle([row["relative_path"] for row in self.repository.files_for_item(item_id)])
            if bundle:
                item = {**item, "metadata": {**stored, "scan_movie_title": bundle.title}}
        effective_item = item if pin else source_identity(item)
        if pin:
            candidates = [c for c in candidates if c["provider"] == "bangumi" and str(c["provider_id"]) == str(pin)]
            if not candidates:
                raise ValueError("人工绑定的条目暂时不可用，已保留原元数据")
        errors: list[str] = []
        priorities = root.get("source_priority") or ["bangumi", "tmdb"]
        by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for source in ([] if pin else priorities):
            try:
                if source == "bangumi":
                    rows = self._bangumi_candidates(effective_item, force)
                    rows = recover_movie(self, effective_item, rows, assist=bool(root.get("llm_assist")),
                                         old_id=item.get("bangumi_subject_id"))
                elif source == "tmdb" and self._scan_external(self.tmdb.enabled):
                    rows = self._tmdb_candidates(effective_item, force)
                else:
                    rows = []
                for row in rows:
                    row["priority"] = priorities.index(source)
                by_source[source].extend(rows)
                candidates.extend(rows)
            except (InterruptedError, MediaScanScopeChanged):
                raise
            except Exception as exc:
                errors.append(f"{source}: {type(exc).__name__}: {exc}")
        candidates.sort(key=lambda row: (-float(row.get("score") or 0), int(row.get("priority") or 0)))
        top = candidates[0] if candidates else None
        selected = next((row for row in candidates if row.get("hinted")), None)
        if selected is None:
            for source in priorities:
                source_rows = sorted(by_source.get(source) or [], key=lambda row: float(row.get("score") or 0), reverse=True)
                if source_rows and float(source_rows[0].get("score") or 0) >= 0.88:
                    selected = source_rows[0]
                    break
        if selected is not None:
            try:
                metadata = self._metadata_from_candidate(selected, effective_item)
                metadata = self._supplement_metadata(selected, effective_item, metadata)
                metadata = self._apply_manual_overrides(metadata, item)
                result = self._scan_commit(self.repository.apply_item_metadata, item_id, metadata, state="matched", confidence=float(selected["score"]))
                self._sync_scrape_sidecar(item_id)
                return result
            except (InterruptedError, MediaScanScopeChanged):
                raise
            except Exception as exc:
                errors.append(f"{selected.get('provider')}: {type(exc).__name__}: {exc}")
                LOG.info("selected metadata unavailable item=%s: %s", item_id, exc)
        frame_identify_note = ""
        frame_identified = False
        if (
            selected is None
            and candidates
            and not any(row.get("structural_conflict") for row in candidates)
            and top is not None
            and float(top.get("score") or 0) < FRAME_IDENTIFY_SCORE_THRESHOLD
            and self._frame_identify_enabled()
        ):
            try:
                frame_match = self._identify_by_frames(effective_item, candidates)
            except (InterruptedError, MediaScanScopeChanged):
                raise
            except Exception as exc:
                LOG.info("frame identify unavailable item=%s type=%s", item_id, type(exc).__name__)
                frame_match = None
            if frame_match is not None and frame_match.get("row") is not None:
                frame_row = frame_match["row"]
                frame_confidence = float(frame_match.get("confidence") or 0)
                frame_explanation = str(frame_match.get("explanation") or "")
                try:
                    metadata = self._metadata_from_candidate(frame_row, effective_item)
                    metadata = self._supplement_metadata(frame_row, effective_item, metadata)
                    metadata = self._apply_manual_overrides(metadata, item)
                    metadata.setdefault("metadata", {})["frame_identify"] = {
                        "confidence": round(frame_confidence, 3),
                        "explanation": frame_explanation,
                        "identified_at": int(time.time()),
                        "auto_applied": True,
                    }
                    LOG.info(
                        "frame identify auto-matched item=%s provider=%s id=%s confidence=%.2f",
                        item_id, frame_row.get("provider"), frame_row.get("provider_id"), frame_confidence,
                    )
                    applied = self._scan_commit(self.repository.apply_item_metadata,
                        item_id, metadata, state="matched", confidence=frame_confidence,
                    )
                    self._sync_scrape_sidecar(item_id)
                    return {**dict(applied or {}), "frame_identify": "auto"}
                except (InterruptedError, MediaScanScopeChanged):
                    raise
                except Exception as exc:
                    errors.append(f"{frame_row.get('provider')}: {type(exc).__name__}: {exc}")
                    LOG.info("frame match metadata unavailable item=%s: %s", item_id, exc)
            if frame_match is not None:
                # 拿到了视觉判断但不确定: 把 AI 的解释带给人工确认者。
                hint_confidence = round(float(frame_match.get("confidence") or 0), 2)
                hint = str(frame_match.get("explanation") or "").strip()[:200]
                frame_identify_note = (
                    f"画面识别无法确定（置信度 {hint_confidence:.0%}"
                    + (f"，AI 判断：{hint}" if hint else "")
                    + "），请人工确认刮削结果。"
                )
                frame_identified = True
            else:
                frame_identify_note = "已尝试画面识别仍无法确定，请人工确认刮削结果。"
                frame_identified = True
        # A temporary failure cannot erase an existing choice. When local
        # evidence independently disproves it, still reset the stale binding.
        if (
            errors
            and effective_item is item
            and item.get("scrape_state") in {"matched", "review"}
            and (selected is not None or not candidates)
        ):
            preserved_metadata = dict(item.get("metadata") or {})
            preserved_metadata["scrape_errors"] = errors[-4:]
            return self._scan_commit(
                self.repository.apply_item_metadata,
                item_id,
                {"metadata": preserved_metadata},
                state=item["scrape_state"],
                confidence=float(item.get("match_confidence") or 0.0),
            )
        if root.get("llm_assist"):
            candidates = self._llm_rank_candidates(effective_item, candidates)
        stored_candidates = self._scan_commit(self.repository.replace_candidates, item_id, candidates[:12])
        metadata = dict(item.get("metadata") or {})
        metadata.pop("scrape_errors", None)
        if errors:
            metadata["scrape_errors"] = errors[-4:]
        if frame_identify_note:
            metadata["frame_identify"] = {
                "auto_applied": False,
                "note": frame_identify_note,
                "identified_at": int(time.time()),
            }
        review_payload = (
            stale_binding_reset_payload(effective_item, metadata)
            if effective_item is not item
            else {"title": item.get("title") or item.get("folder_name"), "metadata": metadata}
        )
        review_result = self._scan_commit(self.repository.apply_item_metadata,
            item_id,
            review_payload,
            state="review" if stored_candidates else "unmatched",
            confidence=float(top.get("score") or 0) if top else 0,
        )
        if frame_identified:
            return {**dict(review_result or {}), "frame_identify": "attempted"}
        return review_result

    def apply_manual_metadata(self, library_key: str, patch: dict[str, Any], cover: tuple[str, bytes] | None = None) -> dict[str, Any]:
        """手动刮削覆盖(薄门面, 规则见 services/media_manual_metadata.py)。"""
        return apply_manual_metadata_impl(
            library_key,
            patch,
            repository=self.repository,
            save_cover=self._save_manual_cover,
            scrape_item=lambda item_id: self.scrape_item(item_id, force=True),
            sync_review_jobs=self.sync_review_jobs,
            sync_sidecar=self._sync_scrape_sidecar,
            cover=cover,
        )

    def _sync_scrape_sidecar(self, item_id: int) -> None:
        """按媒体根开关把刮削产物写入番剧目录(薄门面)。"""
        sync_scrape_sidecar(
            item_id,
            repository=self.repository,
            static_dir=Path(self.capabilities.static_dir()),
            images_provider=getattr(self.runtime, "images_provider", None),
        )

    def _save_manual_cover(self, library_key: str, filename: str, content: bytes) -> str:
        return save_manual_cover(Path(self.capabilities.static_dir()), library_key, filename, content)

    def resolve_candidate(self, candidate_id: int, *, expected_item_id: int | None = None) -> dict[str, Any]:
        return resolve_review_candidate(
            candidate_id,
            repository=self.repository,
            metadata_from_candidate=self._metadata_from_candidate,
            supplement_metadata=self._supplement_metadata,
            sync_sidecar=self._sync_scrape_sidecar,
            expected_item_id=expected_item_id,
        )

    def metadata_provider_status(self) -> dict[str, dict[str, Any]]:
        tmdb_enabled = self.tmdb.enabled()
        return {
            "bangumi": {
                "enabled": True,
                "label": "Bangumi",
                "reason": "",
            },
            "tmdb": {
                "enabled": tmdb_enabled,
                "label": "TMDB",
                "reason": "" if tmdb_enabled else "TMDB 尚未配置，请先在“我的 > 元数据”中启用 TMDB 并保存 Bearer Token。",
            },
        }

    def resolve_provider_id(
        self, item_id: int, provider: str, provider_id: str, *, expected_review_revision: float | None = None,
    ) -> dict[str, Any]:
        return bind_provider_metadata(
            item_id, provider, provider_id, repository=self.repository, bangumi=self.capabilities.bangumi,
            tmdb=self.tmdb, metadata_from_candidate=self._metadata_from_candidate,
            supplement_metadata=self._supplement_metadata,
            sync_sidecar=self._sync_scrape_sidecar,
            expected_review_revision=expected_review_revision,
        )

    @property
    def jobs(self) -> MediaJobCapabilities:
        """Job domain service (resolved lazily; tests may never touch it)."""
        if self._jobs is None:
            self._jobs = resolve_job_capabilities(self.runtime).media
        return self._jobs

    def enqueue_scan(
        self,
        root_ids: list[int],
        *,
        full: bool,
        owner: dict[str, Any] | None,
        system_task: bool = False,
        rescrape_only: bool = False,
        queue_after_active: bool = False,
        work_dirs: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        valid = []
        for root_id in dict.fromkeys(int(value) for value in root_ids):
            root = self.repository.get_root(root_id)
            if root and root.get("enabled"):
                valid.append(root_id)
        if not valid:
            raise ValueError("没有可扫描的媒体目录")
        actor = JobActor.system() if system_task else JobActor.from_user(owner or {})
        planner = partial(
            plan_media_scan, root_ids=valid, actor=actor, full=full, system_task=system_task,
            rescrape_only=rescrape_only, queue_after_active=queue_after_active, work_dirs=work_dirs,
        )
        result = self.jobs.submission.submit_atomic("media_scan", planner)
        return dict(self.jobs.queries.public_projection(result.job))

    def run_scan_job(self, job_id: str, stop_event: StopSignal | None = None) -> bool:
        """Return whether this job recorded a completed file scan for any root."""
        claim = self.jobs.execution.claim(job_id, "media_scan", initial={"percent": 4, "message": "正在读取媒体目录..."})
        if not claim.ok:
            return False
        assert claim.job is not None
        token = claim.token
        context = self.jobs.execution.execution_context(job_id, token, stop_event)
        roots = [int(value) for value in claim.job.get("root_ids") or []]
        full = bool(claim.job.get("full"))
        rescrape_only = bool(claim.job.get("rescrape_only"))
        results = []
        partial_results = []
        root_errors: dict[int, str] = {}
        current_root: dict[str, Any] | None = None

        def restore_root_after_cancel() -> None:
            if current_root:
                with suppress(MediaScanScopeChanged):
                    self.repository.update_root_scan_state(
                        int(current_root["id"]), status="online", error="扫描已取消", scope=current_root,
                    )

        def acknowledge_cancel() -> None:
            self.jobs.execution.finish_canceled(job_id, token=token, commit=restore_root_after_cancel)

        try:
            if rescrape_only:
                binding = _SCAN_STOP.set(context)
                try:
                    result = rescrape_items(
                        self.repository, roots, self.scrape_item, context.checkpoint,
                        lambda percent, message: self.jobs.execution.progress(
                            job_id, token=token, percent=percent, message=message),
                    )
                    self._scan_commit(self.sync_review_jobs)
                finally:
                    _SCAN_STOP.reset(binding)
                message = (f"重新刮削：匹配 {result['matched']}，待确认 {result['review']}，"
                           f"未匹配 {result['unmatched']}，跳过 {result['skipped']}，失败 {result['failed']}。")
                if result["failed"]:
                    completion = self.jobs.execution.fail(
                        job_id, token=token, error="部分作品重新刮削失败", message=message, extra={"result": result})
                else:
                    completion = self.jobs.execution.complete(job_id, token=token, message=message, result=result)
                if not completion.ok:
                    context.checkpoint()
                return False
            for index, root_id in enumerate(roots):
                context.checkpoint()
                current_root = self.repository.get_root(root_id) or {}
                self.jobs.execution.progress(
                    job_id,
                    token=token,
                    percent=max(4, int(index / max(1, len(roots)) * 80)),
                    message=f"正在扫描 {current_root.get('name') or root_id}...",
                )
                try:
                    scanned = self.scan_root(
                        root_id, full=full, job_id=job_id, stop_event=context, root_config=current_root,
                        **({"work_dirs": claim.job["work_dirs"].get(str(root_id))} if claim.job.get("work_dirs") else {}),
                    )
                    if scanned.get("unavailable_mounts"):
                        partial_results.append(scanned)
                        root_errors[root_id] = f"{scanned['unavailable_mounts']} 个媒体子挂载不可用，已保留其索引。"
                    else:
                        results.append(scanned)
                except InterruptedError:
                    raise
                except (OSError, ValueError) as exc:
                    context.checkpoint()
                    root_errors[root_id] = f"{type(exc).__name__}: {exc}"
                    LOG.warning("media scan failed root_id=%s: %s", root_id, exc)
                context.checkpoint()
            if root_errors:
                if partial_results:
                    message = (
                        f"扫描部分完成：{len(results)} 个目录成功，{len(partial_results)} 个目录跳过不可用挂载，"
                        f"{len(root_errors) - len(partial_results)} 个目录失败。"
                    )
                elif results:
                    message = f"扫描部分完成：{len(results)} 个目录成功，{len(root_errors)} 个目录失败。"
                else:
                    message = "媒体扫描失败，已保留此前片库数据。"
                failure = self.jobs.execution.fail(
                    job_id, token=token, error=next(iter(root_errors.values())),
                    message=message,
                    extra={"result": {"roots": results, "failed_root_ids": list(root_errors),
                                      **({"partial_roots": partial_results} if partial_results else {})}},
                )
                if not failure.ok:
                    context.checkpoint()
                return failure.ok and bool(results or partial_results)
            frame_total = sum(int(row.get("frame_identified") or 0) for row in results)
            completion = self.jobs.execution.complete(
                job_id,
                token=token,
                message=(
                    scan_delta.summary(results)
                    + (f"其中 {frame_total} 部由画面识别自动匹配，可在片库查看标注。" if frame_total else "")
                ),
                result={"roots": results},
            )
            if not completion.ok:
                context.checkpoint()
            return completion.ok
        except ExecutionLost:
            return False
        except InterruptedError:
            acknowledge_cancel()
        except Exception as exc:
            if context.is_set():
                acknowledge_cancel()
                return False
            LOG.exception("media scan job failed root_ids=%s", roots)
            self.jobs.execution.fail(job_id, token=token, error=f"{type(exc).__name__}: {exc}", message="媒体扫描失败，已保留此前片库数据。")
        return False

    def sync_review_jobs(self) -> None:
        reviews = self.repository.list_reviews()
        active_ids = {int(group["item"]["id"]) for group in reviews}

        def plan(snapshot: Mapping[str, Mapping[str, Any]]) -> list[JobOp]:
            existing = {
                int(job.get("media_item_id") or 0): (job_id, job)
                for job_id, job in snapshot.items()
                if isinstance(job, dict) and job.get("type") == "scrape_review"
            }
            ops: list[JobOp] = []
            for group in reviews:
                item = group["item"]
                item_id = int(item["id"])
                display_title = group.get("display_title") or scrape_review_display_title(item)
                expected_title = f"确认刮削结果：{display_title}"
                expected_message = (
                    "自动匹配失败且没有候选：可在确认弹窗按来源 ID 指定，或交给小寻核对。"
                    if str(item.get("scrape_state") or "") == "unmatched"
                    else "匹配置信度不足，需要管理员确认后才会采用元数据。"
                )
                if item_id in existing and existing[item_id][1].get("status") == "waiting_input":
                    job_id, job = existing[item_id]
                    updates: dict[str, Any] = {}
                    if job.get("title") != expected_title:
                        updates["title"] = expected_title
                    if job.get("message") != expected_message:
                        updates["message"] = expected_message
                    if updates:
                        ops.append(UpdateOp(job_id, updates))
                    continue
                job_id = f"scrape-{item_id}"
                ops.append(InsertOp({
                    "id": job_id, "type": "scrape_review", "status": "waiting_input", "percent": 100,
                    "title": expected_title,
                    "message": expected_message,
                    "owner_id": "system", "owner_name": "系统", "system_task": True,
                    "media_item_id": item_id, "cancelable": False,
                }))
            for item_id, (job_id, job) in existing.items():
                if item_id not in active_ids and job.get("status") == "waiting_input":
                    ops.append(UpdateOp(job_id, {"status": "succeeded", "message": "刮削候选已处理。", "completed_at": now_iso()}))
            return ops

        self.jobs.coordination.reconcile("scrape_review", JobActor.system(), plan, cleanup_first=True)

    def smb_playback_mount_key(self, root_id: int, base: Path, *, resolve_base: bool = True) -> str | None:
        root = self.repository.get_root(root_id)
        if not root or not root["enabled"]:
            return None
        return self._managed_smb_mount_key(root, base, resolve_base=resolve_base)

    def _managed_smb_mount_key(
        self, root: dict[str, Any], base: Path | None = None, *, resolve_base: bool = True,
    ) -> str | None:
        if root.get("mount_type") != "smb":
            return None
        host = Path(str(root["host_path"]))
        base = host if base is None else base
        if not host.is_absolute() or not base.is_relative_to(host) or ".." in base.parts:
            return None
        smb_config = (str(root.get("smb_server") or ""), str(root.get("smb_share") or ""))
        try:
            directory = self.files.resolve(host, strict=True)
            if resolve_base and base != host and not self.files.resolve(base, strict=True).is_relative_to(directory):
                return None
            mounts = _safe_mount_paths(include_mount_identity=True, only=directory)
            storage = ScanStorage.capture(directory, True, mounts, smb_config=smb_config)
        except (OSError, MediaStorageHang, MediaStorageBusy):
            return None
        if not any(smb_config) and storage.mount_key != self.repository.root_scan_mount_key(int(root["id"])):
            return None
        return scan_mount_key(mounts[0], include_bind_root=True)

    def is_trusted_media_path(self, target: Path) -> bool:
        try:
            resolved = self.files.resolve(target, strict=True)
        except OSError:
            return False
        for root in self.repository.list_roots(enabled_only=True):
            try:
                resolved.relative_to(self.files.resolve(Path(str(root["host_path"])), strict=True))
                return self.files.is_file(resolved)
            except (OSError, ValueError):
                continue
        return False

    def downloader_path_for_host(self, target: Path) -> str:
        """Translate with the most specific enabled host prefix."""
        if "\x00" in str(target) or not target.is_absolute():
            raise ValueError("媒体路径无效")
        resolved = target.resolve(strict=False)
        matches: list[tuple[int, str]] = []
        for root in self.repository.list_roots(enabled_only=True):
            downloader = str(root.get("downloader_path") or "").strip()
            if not downloader.startswith("/"):
                continue
            host = Path(str(root["host_path"])).resolve(strict=False)
            try:
                relative = resolved.relative_to(host)
            except ValueError:
                continue
            mapped = PurePosixPath(downloader).joinpath(*relative.parts).as_posix()
            matches.append((len(host.parts), mapped))
        if not matches:
            raise ValueError("媒体路径未配置 qB 容器映射")
        return max(matches, key=lambda row: row[0])[1]

    def host_path_from_root_file(self, item: dict[str, Any], media_file: dict[str, Any]) -> Path:
        root = self.repository.get_root(int(item["root_id"]))
        if not root or not root["enabled"]:
            raise FileNotFoundError("媒体目录不存在或已停用")
        item_base = Path(str(root["host_path"])) if item.get("relative_path") == "." else Path(str(root["host_path"])) / str(item["relative_path"])
        target = (item_base / str(media_file["relative_path"])).resolve(strict=True)
        root_path = Path(str(root["host_path"])).resolve(strict=True)
        target.relative_to(root_path)
        if not target.is_file() or video_extension(target) not in VIDEO_EXTENSIONS:
            raise FileNotFoundError("媒体文件不存在")
        return target

    def lookup_virtual_item(self, synthetic_id: int, *,
                            video_visibility: LibraryVideoVisibility = LibraryVideoVisibility()) -> dict[str, Any] | None:
        item_id = int(synthetic_id) - MEDIA_ID_OFFSET
        if item_id <= 0:
            return None
        item = self.repository.get_item(item_id)
        if not item or not item.get("available"):
            return None
        root = self.repository.get_root(int(item["root_id"]))
        if not root or not root["enabled"]:
            return None
        return self._catalog_projection()._virtual_item(item, root=root, video_visibility=video_visibility)

    def series_review_maintenance(self) -> None:
        """Worker heartbeat hook: requeue cooled-down failed series_review jobs.

        Catalog enrichment only runs when a snapshot is rebuilt, which can be
        minutes apart; the retry loop here keeps LLM decisions flowing at the
        cool-down pace without rebuilding anything.
        """
        try:
            self.auto_scrape_pending_item()
        except Exception:
            LOG.info("pending media scrape maintenance postponed", exc_info=True)
        try:
            self._sync_series_review_jobs([])
        except Exception:
            LOG.info("series review maintenance postponed", exc_info=True)

    def series_relations_maintenance(self) -> None:
        """Warm the Bangumi relation cache in bounded batches.

        Catalog grouping must never call Bangumi synchronously; this worker
        lane fills the persistent metadata cache for existing and newly scanned
        subjects, and the projection reads the cache only. A large library is
        covered over successive ticks instead of blocking a scan or a rebuild.
        """
        now = time.monotonic()
        if now - self._series_relations_synced_at < SERIES_RELATIONS_SYNC_INTERVAL:
            return
        self._series_relations_synced_at = now
        source = self.capabilities.bangumi
        cached = getattr(source, "cached_related_subjects", None)
        fetch = getattr(source, "related_subjects", None)
        if not callable(cached) or not callable(fetch):
            return
        try:
            items = self.repository.list_items(available_only=True, include_path=False)
        except Exception:
            LOG.info("series relations item listing postponed", exc_info=True)
            return
        subject_ids: list[int] = []
        for item in items:
            try:
                subject_id = int(item.get("bangumi_subject_id") or 0)
            except (TypeError, ValueError):
                continue
            if subject_id > 0:
                subject_ids.append(subject_id)
        pending: list[int] = []
        for subject_id in sorted(set(subject_ids)):
            try:
                if cached(subject_id) is not None:
                    continue
            except Exception:
                pass
            if self._series_relation_failures.get(subject_id, 0.0) > now:
                continue
            pending.append(subject_id)
        started = time.monotonic()
        fetched = 0
        for subject_id in pending[:SERIES_RELATIONS_BATCH]:
            if time.monotonic() - started >= SERIES_RELATIONS_TIME_BUDGET:
                break
            try:
                fetch(subject_id)
            except InterruptedError:
                raise
            except Exception:
                self._series_relation_failures[subject_id] = time.monotonic() + SERIES_RELATIONS_RETRY_SECONDS
                LOG.info("series relation fetch postponed subject=%s", subject_id, exc_info=True)
            else:
                self._series_relation_failures.pop(subject_id, None)
                fetched += 1
        if fetched:
            LOG.info("series relations fetched=%s pending=%s", fetched, max(0, len(pending) - fetched))

    def auto_scrape_pending_item(self, *, now: float | None = None) -> dict[str, Any] | None:
        """Scrape one newly discovered item without waiting for another root scan.

        Normal scans scrape each item inline.  This maintenance path closes the
        recovery gap when a worker stops after discovery but before metadata
        lookup.  It deliberately handles only ``pending`` items: low-confidence
        review and unmatched results have already been scraped and must retain
        their existing review/retry policy.
        """
        current = time.time() if now is None else float(now)
        if current - self._pending_scrape_checked_at < PENDING_SCRAPE_INTERVAL_SECONDS:
            return None
        self._pending_scrape_checked_at = current
        roots = {int(row["id"]): row for row in self.repository.list_roots()}
        pending = sorted(
            (
                item
                for item in self.repository.list_items()
                if str(item.get("scrape_state") or "").casefold() == "pending"
                and (root := roots.get(int(item.get("root_id") or 0))) is not None
                and root.get("enabled")
                and root.get("status") != "scanning"
            ),
            key=lambda item: (float(item.get("first_seen_at") or 0), int(item.get("id") or 0)),
        )
        if not pending:
            return None
        result = self.scrape_item(int(pending[0]["id"]))
        self.sync_review_jobs()
        return result

    def _sync_series_review_jobs_throttled(self, pairs: list[dict[str, Any]]) -> None:
        if not pairs:
            return
        now = time.time()
        if now - self._series_review_synced_at < SERIES_REVIEW_SYNC_INTERVAL:
            return
        self._series_review_synced_at = now
        try:
            self._sync_series_review_jobs(pairs)
        except Exception:
            LOG.info("series review job sync postponed", exc_info=True)

    def _apply_franchise_decisions(
        self, groups: dict[str, list[dict[str, Any]]]
    ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], list[dict[str, Any]]]:
        return self._catalog_projection()._apply_franchise_decisions(groups)

    def _sync_series_review_jobs(self, pairs: list[dict[str, Any]]) -> None:
        """Queue LLM resolution (or manual confirmation tasks) for undecided pairs."""
        unknown = [
            pair for pair in pairs
            if not self.repository.state.get_cache_entry("series_franchise", pair["key"])
        ]
        try:
            llm_ready = bool(self.capabilities.model().available())
        except Exception:
            llm_ready = False

        def plan(snapshot: Mapping[str, Mapping[str, Any]]) -> list[JobOp]:
            active_llm_job = any(
                isinstance(job, dict) and (
                    str(job.get("status")) in {"queued", "running"}
                    or (job.get("type") == "series_review" and str(job.get("status")) in {"failed", "waiting_input"} and float(job.get("retry_not_before") or 0) > time.time())
                )
                for job in snapshot.values()
                if isinstance(job, dict) and job.get("type") == "series_review"
            )
            ops: list[JobOp] = []
            if llm_ready:
                # AI rate limits are per-minute; serialize LLM decisions and
                # retry one failed undecided pair after a cool-down.
                now_ts = time.time()
                for job_id, job in sorted(snapshot.items(), key=lambda item: str(item[1].get("updated_at") or "")):
                    if not isinstance(job, dict) or job.get("type") != "series_review" or job.get("status") not in {"failed", "waiting_input"}:
                        continue
                    raw_pair = job.get("series_pair")
                    pair: dict[str, Any] = raw_pair if isinstance(raw_pair, dict) else {}
                    if not pair.get("key") or self.repository.state.get_cache_entry("series_franchise", str(pair["key"])):
                        continue
                    retry_count = int(job.get("series_review_retry_count") or 0)
                    if retry_count >= SERIES_REVIEW_MAX_RETRIES:
                        if job.get("status") == "failed":
                            ops.append(UpdateOp(job_id, {
                                "status": "waiting_input", "percent": 100,
                                "message": "AI 多次无法可靠判断，已转人工确认。",
                                "retry_not_before": now_ts + SERIES_REVIEW_MANUAL_RETRY_DELAY,
                            }, expect_status_in=frozenset({"failed"})))
                        continue
                    if float(job.get("retry_not_before") or 0) > now_ts:
                        # A cooled-down pair must not starve other due failures.
                        continue
                    if active_llm_job:
                        break
                    ops.append(UpdateOp(job_id, {
                        "status": "queued", "percent": 0,
                        "message": f"重试 AI 系列判断（第 {retry_count + 1}/{SERIES_REVIEW_MAX_RETRIES} 次）。",
                        "series_review_retry_count": retry_count + 1,
                        "error": "",
                    }, expect_status_in=frozenset({"failed", "waiting_input"})))
                    active_llm_job = True
                    break
            for pair in unknown:
                job_id = f"series-review-{pair['key'][:16]}"
                existing = snapshot.get(job_id)
                if isinstance(existing, dict) and str(existing.get("status")) in {"queued", "running", "waiting_input"}:
                    continue
                if isinstance(existing, dict) and float(existing.get("retry_not_before") or 0) > time.time():
                    continue
                if isinstance(existing, dict) and int(existing.get("series_review_retry_count") or 0) >= SERIES_REVIEW_MAX_RETRIES:
                    continue
                if isinstance(existing, dict) and self.repository.state.get_cache_entry("series_franchise", pair["key"]):
                    continue
                if llm_ready and active_llm_job:
                    continue
                display = f"《{pair['left_title']}》 / 《{pair['right_title']}》"
                ops.append(InsertOp({
                    "id": job_id,
                    "type": "series_review",
                    "status": "queued" if llm_ready else "waiting_input",
                    "percent": 0 if llm_ready else 100,
                    "title": f"确认系列归组：{display}",
                    "message": (
                        "将使用 AI 判断这两部作品是否属于同一系列。"
                        if llm_ready
                        else "未配置 AI，请手动确认这两部作品是否属于同一系列。"
                    ),
                    "owner_id": "system", "owner_name": "系统", "system_task": True,
                    "cancelable": False,
                    "series_pair": {
                        "key": pair["key"],
                        "left_title": pair["left_title"],
                        "right_title": pair["right_title"],
                    },
                }))
                if llm_ready:
                    active_llm_job = True
            return ops

        self.jobs.coordination.reconcile("series_review", JobActor.system(), plan)

    def _decide_series_pair(self, pair: dict[str, Any], same_series: bool, source: str) -> None:
        def persist_decision() -> None:
            self.repository.state.set_cache(
                "series_franchise", str(pair["key"]),
                {"same_series": bool(same_series), "source": source, "left_title": pair.get("left_title"), "right_title": pair.get("right_title"), "decided_at": time.time()},
                expires_at=time.time() + SERIES_DECISION_TTL_SECONDS,
            )
        self.jobs.coordination.resolve_series_review(
            f"series-review-{str(pair['key'])[:16]}", commit=persist_decision,
            message=("已确认属于同一系列。" if same_series else "已确认不属于同一系列。") + f"（{source}）",
        )

    def _llm_same_series(self, pair: dict[str, Any]) -> bool | None:
        client = self.capabilities.model()
        response = client.chat_json([
            {"role": "system", "content": (
                "你是番剧系列判断器。判断两个标题是否属于同一部作品的季度/剧场版/续作系列（同一 franchise）。"
                "重制版、不同原作、仅名字相近的不同作品必须判为不属于。"
                "输出 JSON：{\"same_series\":boolean,\"confidence\":number,\"explanation\":string}。"
                "无法可靠判断时 confidence 必须低于 0.7。"
            )},
            {"role": "user", "content": json.dumps(
                {"left": pair.get("left_title"), "right": pair.get("right_title")}, ensure_ascii=False
            )},
        ], max_tokens=300)
        same = bool(response.get("same_series"))
        try:
            confidence = float(response.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        return same if confidence >= 0.7 else None

    def run_series_review_job(self, job_id: str) -> None:
        """Worker entry: persist an LLM decision only under the current claim."""
        claim = self.jobs.execution.claim(job_id, "series_review", initial={"percent": 20})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        context = self.jobs.execution.execution_context(job_id, token)
        raw_pair = claim.job.get("series_pair")
        pair: dict[str, Any] = raw_pair if isinstance(raw_pair, dict) else {}
        try:
            context.checkpoint()
            if not pair.get("key"):
                self.jobs.execution.fail(job_id, token=token, error="任务缺少系列对信息")
                return
            client = self.capabilities.model()
            if not client.available():
                self.jobs.execution.progress(job_id, token=token, percent=100, message="未配置 AI，请手动确认这两部作品是否属于同一系列。", extra={"status": "waiting_input", "retry_not_before": time.time() + SERIES_REVIEW_MANUAL_RETRY_DELAY})
                return
            context.checkpoint()
            with external_execution(context.checkpoint, context.commit):
                decision = self._llm_same_series(pair)
            context.checkpoint()
            if decision is None:
                self.jobs.execution.progress(job_id, token=token, percent=100, message="AI 无法可靠判断，请手动确认这两部作品是否属于同一系列。", extra={"status": "waiting_input", "retry_not_before": time.time() + SERIES_REVIEW_MANUAL_RETRY_DELAY})
                return
            def persist_decision() -> None:
                self.repository.state.set_cache(
                    "series_franchise", str(pair["key"]),
                    {"same_series": bool(decision), "source": "llm", "left_title": pair.get("left_title"), "right_title": pair.get("right_title"), "decided_at": time.time()},
                    expires_at=time.time() + SERIES_DECISION_TTL_SECONDS,
                )
            self.jobs.execution.commit_execution(
                job_id, token=token, commit=persist_decision,
                updates={"status": "succeeded", "percent": 100, "message": ("已确认属于同一系列。" if decision else "已确认不属于同一系列。") + "（llm）", "completed_at": now_iso()},
            )
        except ExecutionCanceled:
            self.jobs.execution.finish_canceled(job_id, token=token)
        except ExecutionLost:
            return
        except Exception as exc:
            self.jobs.execution.fail(job_id, token=token, error=f"{type(exc).__name__}: {exc}", extra={"retry_not_before": time.time() + SERIES_REVIEW_RETRY_DELAY})

    def resolve_series_review(self, pair_key: str, same_series: bool) -> dict[str, Any]:
        if not str(pair_key or "").strip():
            raise KeyError(pair_key)
        entries = self.repository.state.cache_entries("series_franchise", [str(pair_key)])
        existing = entries.get(str(pair_key)) or {}
        raw_value = existing.get("value")
        value: dict[str, Any] = raw_value if isinstance(raw_value, dict) else {}
        pair = {"key": str(pair_key), "left_title": value.get("left_title"), "right_title": value.get("right_title")}
        self._decide_series_pair(pair, bool(same_series), "user")
        return {"ok": True, "same_series": bool(same_series)}

    def _merge_series_groups(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self._catalog_projection()._merge_series_groups(items)

    def enrich_cached(self, payload: dict[str, Any], revision: Any) -> dict[str, Any]:
        return self._catalog_projection().cached(payload, revision)

    def enrich_cached_item(self, payload: Callable[[], dict[str, Any]], revision: Any, identifier: int) -> dict[str, Any] | None:
        return self._catalog_projection().cached_item(payload, revision, identifier)

    def enrich_catalog(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._catalog_projection().enrich_catalog(payload)

    def apply_primary_to_runtime(self, *, sync_external: bool = True) -> dict[str, Any]:
        primary = next((row for row in self.repository.list_roots(enabled_only=True) if row.get("is_primary")), None)
        if not primary:
            raise ValueError("没有可用的主媒体目录")
        self.capabilities.roots.apply(str(primary["host_path"]), str(primary["downloader_path"]),
                                     sync_external=sync_external)
        return primary
