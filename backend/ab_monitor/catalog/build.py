"""Catalog aggregation and reconciliation over declared read/execution ports.

Filesystem scanning, upload records, replacement records and subtitle labels are
transitional ports. Their rules move in the corresponding later domain batches.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Protocol, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..configuration.environment import env_int
from ..persistence.clock import now_iso
from ..rules.installments import season_identity_from_title
from ..rules.media_formats import VIDEO_EXTENSIONS as VIDEO_EXTENSIONS
from ..rules.media_formats import video_extension
from ..rules.paths import DownloadMounts, host_path_from_container
from ..rules.sources import ab_filter_values, filter_matches_title, qb_media_is_processing_or_failed
from ..rules.torrent_deletion import qb_media_path
from ..rules.torrent_metadata import index_qb_tasks
from .episode_mapping import EpisodeMappingService
from .library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
    BLOCKED_VIDEO_VERSIONS,
    QB_INDEX_EVIDENCE,
    VideoVersion,
    VideoWriters,
    blocked_video_observations,
    blocked_video_writers,
    library_root_paths,
)
from .local_ownership import (
    catalog_save_path_key,
    catalog_save_path_matches,
    restrict_local_scan,
    selected_video_claims,
)
from .matching import SubjectMatchingService
from .projection import (
    ACTIVE_QB_STATES,
    CatalogProjectionService,
    compact_qb,
    compact_torrent,
    local_today,
    parse_date,
    state_counts,
    torrent_row_hash,
    unresolved_active_qb,
)
from .qb_readiness import (
    catalog_unready_torrent_directory,
    flat_torrent_needs_file_list,
    observe_unready_video,
    qb_file_blocks_aliases,
    qb_file_claim_order,
    qb_file_ready,
    verified_qb_file_entries,
)
from .qb_video_observations import (
    WriterMember,
    has_member_inventory,
    qb_member_index,
    qb_task_key,
    reconcile_video_observations,
)
from .seeds import CatalogSeedService

_T = TypeVar("_T")


class QbCatalogPort(Protocol):
    def torrents(self) -> list[dict[str, Any]]: ...
    def server_state(self) -> dict[str, Any]: ...
    def torrent_files(self, info_hash: str) -> list[dict[str, Any]]: ...
    def pause(self, info_hash: str) -> None: ...


class MetadataCatalogPort(Protocol):
    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None: ...
    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]: ...


class RssCatalogPort(Protocol):
    def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]: ...
    def collection_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]: ...
    def single_episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class CatalogBuildConfig:
    downloads_host: Path
    path_aliases: dict[str, str]
    fetch_subject_detail: bool
    fetch_episode_detail: bool
    media_roots: tuple[Path, ...] = ()
    downloader_path: str = ""
    media_download_mounts: DownloadMounts = field(default_factory=dict)


class CatalogBuildService:
    def __init__(
        self, *, seed: CatalogSeedService, matching: SubjectMatchingService,
        projection: CatalogProjectionService, mapping: EpisodeMappingService,
        config: Callable[[], CatalogBuildConfig], qb: Callable[[], QbCatalogPort | None],
        fresh_qb: Callable[[], QbCatalogPort], metadata: Callable[[], MetadataCatalogPort],
        rss: Callable[[], RssCatalogPort],
        scan: Callable[
            [Path | None, dict[str, dict[str, Any]], dict[str, Any], VideoWriters, Callable[[Path], Path | None]],
            dict[str, Any],
        ],
        manual_uploads: Callable[[], dict[str, Any]],
        replacement_sources: Callable[[dict[str, Any]], list[dict[str, Any]]],
        subtitle_info: Callable[[dict[str, Any]], dict[str, Any]],
        settings_payload: Callable[[], dict[str, Any]], version: str,
        today_fn: Callable[[], dt.date] = local_today,
        timestamp: Callable[[], str] = now_iso,
        workers: Callable[[], int] = lambda: env_int("AB_MONITOR_WORKERS", 5, 1, 16),
        execution: ExecutionControl | None = None,
        qb_observation_source: Callable[[], str] = lambda: "",
        previous_video_observations: Callable[[], Any] = lambda: None,
        index_source: Callable[[], str | None] = lambda: None,
        index_versions: Callable[[], list[str]] = list,
    ) -> None:
        self.seed, self.matching, self.projection, self.mapping = seed, matching, projection, mapping
        self.config, self.qb, self.fresh_qb, self.metadata, self.rss = config, qb, fresh_qb, metadata, rss
        self.scan, self.manual_uploads = scan, manual_uploads
        self.qb_observation_source = qb_observation_source
        self.previous_video_observations = previous_video_observations
        self.replacement_sources, self.subtitle_info = replacement_sources, subtitle_info
        self.settings_payload, self.version = settings_payload, version
        self.today_fn, self.timestamp, self.workers = today_fn, timestamp, workers
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.index_source, self.index_versions = index_source, index_versions

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            result = callback()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    def _submit(self, pool: ThreadPoolExecutor, callback: Callable[[], _T]) -> Future[_T]:
        # Each task receives its own context; reusing one Context concurrently
        # raises RuntimeError and dropping it loses cancellation/lease checks.
        return pool.submit(copy_context().run, self._observe, callback)

    def build(self, force_refresh: bool = False) -> dict[str, Any]:
        return self._observe(partial(self._build, force_refresh))

    def _inventory(
        self, qb: QbCatalogPort | None, source: str, index_source: str | None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if qb is None:
            # This branch may never vouch for a configured downloader's files.
            if source or index_source:
                raise OSError("qB connection changed during catalog refresh")
            return [], {"connection_status": "disabled"}
        # A configured but unavailable or malformed inventory is a failed
        # refresh. It may not replace the last confirmed snapshot.
        # File evidence and path ownership annotations belong to this build.
        qb_torrents = [dict(row) for row in self._observe(qb.torrents)]
        try:
            qb_server_state = self._observe(qb.server_state)
            qb_health = {
                "connection_status": qb_server_state.get("connection_status"),
                "dht_nodes": qb_server_state.get("dht_nodes"),
                "total_peer_connections": qb_server_state.get("total_peer_connections"),
                "download_speed": qb_server_state.get("dl_info_speed"),
                "upload_speed": qb_server_state.get("up_info_speed"),
                "use_alt_speed_limits": qb_server_state.get("use_alt_speed_limits"),
            }
        except InterruptedError:
            raise
        except Exception as exc:
            qb_health = {
                "connection_status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }
        return qb_torrents, qb_health

    def _build(self, force_refresh: bool = False) -> dict[str, Any]:
        qb_source = self._observe(self.qb_observation_source)
        config = self._observe(self.config)
        qb = self._observe(self.qb)
        metadata = self._observe(self.metadata)
        rss = self._observe(self.rss)
        bangumi_rows, rss_rows, torrent_rows = self._observe(self.seed.load_ab)
        overrides = self._observe(self.seed.overrides)
        # Capture indexed identities before observing qB. A scan completed
        # during or after the qB read needs its own subsequent observation.
        index_source = self._observe(self.index_source)
        index_versions = self._observe(self.index_versions) if index_source else []
        qb_torrents, qb_health = self._inventory(qb, qb_source, index_source)
        # Media root records are canonical, while a configured downloader
        # root or explicit mapping may still use its original spelling.
        mapping_roots = tuple(
            Path(path) for target in config.path_aliases.values()
            if (path := qb_media_path(target)) is not None and not path.is_relative_to("/downloads")
        )
        root_paths = library_root_paths((config.downloads_host, *config.media_roots), mapping_roots)
        subscriptions_by_path: dict[str, set[int]] = {}
        for subscription in bangumi_rows:
            directory = catalog_save_path_key(config, subscription.get("save_path"), root_paths.canonical_path)
            if directory:
                subscriptions_by_path.setdefault(directory, set()).add(int(subscription["id"]))

        shared_download_paths = {path for path, owners in subscriptions_by_path.items() if len(owners) > 1}
        catalog_paths = (*root_paths.roots, *(Path(value) for value in subscriptions_by_path))
        unready_directories = {
            id(torrent): content_root for torrent in qb_torrents
            if (content_root := catalog_unready_torrent_directory(config, torrent, catalog_paths)) is not None
        }
        detail_candidates = [
            torrent
            for torrent in qb_torrents
            if torrent.get("hash")
            and (id(torrent) in unready_directories
                 or torrent.get("state") in {"downloading", "forcedDL", "checkingDL", "allocating"})
            and not qb_file_ready(torrent)
            and Path(str(torrent.get("content_path") or "")).suffix.lower() not in VIDEO_EXTENSIONS
        ]
        detail_candidates.sort(
            key=lambda torrent: (
                int(torrent.get("dlspeed") or 0) > 0,
                torrent.get("state") == "forcedDL",
                int(torrent.get("dlspeed") or 0),
            ),
            reverse=True,
        )
        required_details = [torrent for torrent in qb_torrents if flat_torrent_needs_file_list(config, torrent, catalog_paths)]
        required_ids = {id(torrent) for torrent in required_details}
        optional_details = [torrent for torrent in detail_candidates if id(torrent) not in required_ids]
        selected_details = required_details + optional_details[:max(0, 16 - len(required_details))]
        # A completed bundle's directory alone does not identify its individual
        # files when several subscriptions share the destination.
        completed_shared_bundles = [
            torrent for torrent in qb_torrents
            if torrent.get("hash") and torrent.get("content_path")
            and id(torrent) not in required_ids
            and qb_file_ready(torrent)
            and Path(torrent["content_path"]).suffix.lower() not in VIDEO_EXTENSIONS
            and catalog_save_path_key(config, torrent.get("save_path"), root_paths.canonical_path) in shared_download_paths
        ]
        selected_details.extend(completed_shared_bundles[:16])
        checked_file_lists: set[int] = set()
        if selected_details:
            def load_qb_files(torrent: dict[str, Any]) -> list[dict[str, Any]]:
                client = self._observe(self.fresh_qb)
                files = self._observe(partial(client.torrent_files, str(torrent.get("hash") or "")))
                return verified_qb_file_entries(config, torrent, files, root_paths.canonical_path)

            with ThreadPoolExecutor(max_workers=min(4, len(selected_details))) as detail_pool:
                detail_futures = {self._submit(detail_pool, partial(load_qb_files, torrent)): torrent for torrent in selected_details}
                for detail_future in as_completed(detail_futures):
                    torrent = detail_futures[detail_future]
                    try:
                        torrent["_file_entries"] = detail_future.result()
                        checked_file_lists.add(id(torrent))
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        if id(torrent) in required_ids:
                            raise OSError("qB 平铺种子文件列表暂不可用，保留上次目录") from exc
                        torrent["_file_entries"] = []
        unresolved_paths = {path for task_id, path in unready_directories.items() if task_id not in checked_file_lists}
        unresolved_directories = frozenset(root_paths.canonical_path(path) for path in unresolved_paths)
        qb_by_hash = index_qb_tasks(qb_torrents)
        qb_by_host_path: dict[str, dict[str, Any]] = {}
        qb_file_claims: dict[Path, set[str]] = {}
        qb_folder_claims: dict[Path, set[str]] = {}
        video_paths: dict[str, set[Path]] = {}
        writer_claims: dict[Path, set[WriterMember]] = {}
        unknown_tasks: set[str] = set()
        moving_tasks: set[str] = set()

        def register_qb_path(path: Path, row: dict[str, Any], torrent_id: str, task_key: str) -> None:
            if torrent_id and video_extension(path) in VIDEO_EXTENSIONS and qb_file_blocks_aliases(row):
                member = qb_member_index(row)
                writer = (task_key, member) if member is not None else ("", -1)
                writer_claims.setdefault(path, set()).add(writer)
            key = str(root_paths.canonical_path(path))
            if torrent_id and video_extension(path) in VIDEO_EXTENSIONS:
                video_paths.setdefault(key, set()).add(path)
                previous = qb_by_host_path.get(key)
                if previous is not None and qb_file_claim_order(previous) > qb_file_claim_order(row):
                    return
            qb_by_host_path[key] = row

        for torrent in qb_torrents:
            torrent_id = str(torrent.get("hash") or "").lower()
            task_key = qb_task_key(qb_source, torrent)
            content_path = torrent.get("content_path")
            host_path = host_path_from_container(config, content_path)
            entries = torrent.get("_file_entries") or []
            direct_video = host_path is not None and video_extension(host_path) in VIDEO_EXTENSIONS
            if task_key and not qb_file_ready(torrent):
                if str(torrent.get("state") or "").lower() == "moving":
                    moving_tasks.add(task_key)
                if not direct_video and not has_member_inventory(entries):
                    unknown_tasks.add(task_key)
            if host_path:
                save_host_path = host_path_from_container(config, torrent.get("save_path"))
                claim_path = root_paths.canonical_path(host_path)
                torrent["_file_root"] = bool(
                    not direct_video and id(torrent) not in checked_file_lists and
                    (save_host_path is None or claim_path != root_paths.canonical_path(save_host_path))
                )
                # Once the manifest is verified, only its individual paths
                # name files owned by this task.
                if direct_video or id(torrent) not in checked_file_lists:
                    register_qb_path(host_path, torrent, torrent_id, task_key)
                if torrent_id and (torrent["_file_root"] or direct_video):
                    claims = qb_folder_claims if torrent["_file_root"] else qb_file_claims
                    claims.setdefault(claim_path, set()).add(torrent_id)
            for child in entries:
                child_host_path = child.get("_host_path")
                if child_host_path:
                    child_path = Path(child_host_path)
                    register_qb_path(child_path, child, torrent_id, task_key)
                    if torrent_id and qb_file_claim_order(child) > 0:
                        qb_file_claims.setdefault(root_paths.canonical_path(child_path), set()).add(torrent_id)

        observed_paths: dict[Path, VideoVersion] = {}
        if writer_claims:
            with ThreadPoolExecutor(max_workers=min(4, len(writer_claims))) as file_pool:
                observations = {self._submit(file_pool, partial(observe_unready_video, path, catalog_paths)): path
                                for path in writer_claims}
                observed_paths = {
                    observations[future]: version for future in as_completed(observations)
                    if (version := future.result()) is not None
                }
        previous = (
            blocked_video_observations(self._observe(self.previous_video_observations))
            if qb_source and (unknown_tasks or moving_tasks or writer_claims.keys() - observed_paths.keys())
            else frozenset()
        )
        blocked_versions = reconcile_video_observations(writer_claims, observed_paths, previous, unknown_tasks, moving_tasks)
        blocked_writers = blocked_video_writers(blocked_versions)

        torrents_by_bangumi: dict[int, list[dict[str, Any]]] = {}
        torrents_by_rss: dict[int, list[dict[str, Any]]] = {}
        for torrent in torrent_rows:
            if torrent.get("bangumi_id") is not None:
                torrents_by_bangumi.setdefault(int(torrent["bangumi_id"]), []).append(torrent)
            if torrent.get("rss_id") is not None:
                torrents_by_rss.setdefault(int(torrent["rss_id"]), []).append(torrent)

        rss_by_id = {int(r["id"]): r for r in rss_rows if r.get("id") is not None}
        rss_id_by_url = {r.get("url"): int(r["id"]) for r in rss_rows if r.get("id") is not None}

        subscriptions_by_rss: dict[int, set[int]] = {}
        for subscription in bangumi_rows:
            owner = int(subscription["id"])
            rss_id = rss_id_by_url.get(subscription.get("rss_link"))
            if rss_id is not None:
                subscriptions_by_rss.setdefault(rss_id, set()).add(owner)
        tasks_by_path: dict[str, list[dict[str, Any]]] = {}
        for task in qb_torrents:
            directory = catalog_save_path_key(config, task.get("save_path"), root_paths.canonical_path)
            if directory:
                tasks_by_path.setdefault(directory, []).append(task)
        def _owner_keys_for(digest: str) -> set[str]:
            registered_task = qb_by_hash.get(digest)
            return {digest, str(registered_task["hash"]).lower()} if registered_task else {digest}

        task_owners: dict[str, set[int]] = {}
        for row in torrent_rows:
            digest = torrent_row_hash(row)
            if not digest:
                continue
            for owner_key in _owner_keys_for(digest):
                owners = task_owners.setdefault(owner_key, set())
                if row.get("bangumi_id") is not None:
                    owners.add(int(row["bangumi_id"]))
                elif row.get("rss_id") is not None:
                    owners.update(subscriptions_by_rss.get(int(row["rss_id"]), set()))

        # Shared download directories need complete ownership evidence before
        # per-item scanning/association runs: backfill/retry/cloud-switch tasks
        # may exist in replacement history or in one subscription's own RSS
        # feed without a subscription_torrent row yet.
        prefetched_sources: dict[int, tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, list[dict[str, Any]]]] = {}
        if shared_download_paths:
            shared_subscriptions = [
                ab for ab in bangumi_rows
                if catalog_save_path_key(config, ab.get("save_path"), root_paths.canonical_path) in shared_download_paths
            ]

            def load_shared_sources(
                ab: dict[str, Any],
            ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, list[dict[str, Any]]]:
                item_rss: list[dict[str, Any]] = []
                item_collections: list[dict[str, Any]] = []
                item_rss_error: str | None = None
                try:
                    item_rss = self._observe(partial(rss.episode_sources, ab, force_refresh=force_refresh))
                    item_collections = self._observe(partial(rss.collection_sources, ab, force_refresh=False))
                except InterruptedError:
                    raise
                except Exception as exc:
                    item_rss_error = f"{type(exc).__name__}: {exc}"
                item_replacements = self._observe(partial(self.replacement_sources, ab))
                return item_rss, item_collections, item_rss_error, item_replacements

            if shared_subscriptions:
                pool_size = max(1, min(16, self._observe(self.workers), len(shared_subscriptions)))
                with ThreadPoolExecutor(max_workers=pool_size) as shared_pool:
                    shared_futures = {
                        self._submit(shared_pool, partial(load_shared_sources, ab)): ab
                        for ab in shared_subscriptions
                    }
                    for shared_future in as_completed(shared_futures):
                        ab = shared_futures[shared_future]
                        prefetched_sources[int(ab["id"])] = shared_future.result()

            rss_task_owners: dict[str, set[int]] = {}
            for ab in shared_subscriptions:
                ab_id = int(ab["id"])
                item_rss, item_collections, _item_rss_error, item_replacements = prefetched_sources[ab_id]
                for source in item_replacements:
                    digest = str(source.get("hash") or "").lower().strip()
                    if not digest:
                        continue
                    for owner_key in _owner_keys_for(digest):
                        task_owners.setdefault(owner_key, set()).add(ab_id)
                for source in (*item_rss, *item_collections):
                    digest = str(source.get("hash") or "").lower().strip()
                    if not digest:
                        continue
                    live_task = qb_by_hash.get(digest)
                    if live_task is None or not catalog_save_path_matches(
                        config, live_task.get("save_path"), ab.get("save_path"), root_paths.canonical_path,
                    ):
                        continue
                    for owner_key in _owner_keys_for(digest):
                        rss_task_owners.setdefault(owner_key, set()).add(ab_id)

            for owner_key, rss_owners in rss_task_owners.items():
                if owner_key in task_owners:
                    continue
                canonical_keys = _owner_keys_for(owner_key)
                if any(key in task_owners for key in canonical_keys):
                    continue
                task_owners[owner_key] = set(rss_owners)

        items = []
        errors = []
        def build_item(ab: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            ab_id = int(ab["id"])
            rss_id = rss_id_by_url.get(ab.get("rss_link"))
            related_torrents = list(torrents_by_bangumi.get(ab_id, []))
            if rss_id is not None and subscriptions_by_rss.get(rss_id) == {ab_id}:
                related_torrents.extend(
                    row for row in torrents_by_rss.get(rss_id, []) if row.get("bangumi_id") is None
                )
            ab_filters = ab_filter_values(ab.get("filter"))
            if ab_filters:
                related_torrents = [
                    row
                    for row in related_torrents
                    if not any(filter_matches_title(str(row.get("name") or ""), item_filter) for item_filter in ab_filters)
                ]
            if ab_id in prefetched_sources:
                rss_sources, rss_collection_sources, rss_error, replacement_sources = prefetched_sources[ab_id]
            else:
                rss_sources = []
                rss_collection_sources = []
                rss_error = None
                try:
                    rss_sources = self._observe(partial(rss.episode_sources, ab, force_refresh=force_refresh))
                    rss_collection_sources = self._observe(partial(rss.collection_sources, ab, force_refresh=False))
                except InterruptedError:
                    raise
                except Exception as exc:
                    rss_error = f"{type(exc).__name__}: {exc}"
                replacement_sources = self._observe(partial(self.replacement_sources, ab))
            all_episode_sources = rss_sources + replacement_sources

            subject_info = self._observe(partial(self.matching.choose_subject, ab, overrides, force_refresh))
            subject = None
            episodes = []
            bgm_error = None
            if subject_info and subject_info.get("subject"):
                subject_id = int(subject_info["subject"]["id"])
                subject = subject_info["subject"]
                try:
                    if config.fetch_subject_detail:
                        subject = self._observe(partial(metadata.subject, subject_id, force_refresh=force_refresh)) or subject
                    # Always ask the metadata owner for episodes. When external
                    # fetching is disabled it returns cached/stale details (or
                    # []), instead of the catalog silently dropping a cache that
                    # the detail/player endpoints still use. Forcing the refresh
                    # is only meaningful when fetching is enabled.
                    episodes = self._observe(partial(
                        metadata.episodes,
                        subject_id,
                        force_refresh=force_refresh and config.fetch_episode_detail,
                    ))
                except InterruptedError:
                    raise
                except Exception as exc:
                    # 保留已取得的层级: subject 详情成功而 episodes 失败时,
                    # 不能把 subject 重置回搜索行(丢 eps/rating/summary 等)。
                    bgm_error = f"{type(exc).__name__}: {exc}"
            elif subject_info and subject_info.get("error"):
                bgm_error = subject_info["error"]

            main_episodes = [ep for ep in episodes if int(ep.get("type") or 0) == 0]
            special_episodes = [ep for ep in episodes if int(ep.get("type") or 0) == 1]
            aired = []
            for ep in main_episodes:
                airdate = parse_date(ep.get("airdate"))
                if airdate and airdate <= self._observe(self.today_fn):
                    aired.append(ep)
            expected_count = self.projection.expected_count(subject, main_episodes, aired)
            if expected_count == 1 and not rss_sources:
                try:
                    rss_sources = self._observe(partial(rss.single_episode_sources, ab, force_refresh=False))
                except InterruptedError:
                    raise
                except Exception as exc:
                    if not rss_error:
                        rss_error = f"{type(exc).__name__}: {exc}"
            all_episode_sources = rss_sources + replacement_sources
            subject_title = (
                str((subject or {}).get("name_cn") or (subject or {}).get("name") or "").strip()
                if isinstance(subject, dict)
                else ""
            )
            subject_season = season_identity_from_title(subject_title)
            effective_title = str(ab.get("official_title") or "").strip()
            effective_season = int(ab.get("season") or 1)
            effective_season_raw = str(ab.get("season_raw") or "")
            if subject_season:
                effective_title = subject_title
                effective_season = int(subject_season["season"])
                effective_season_raw = str(subject_season["season_raw"])

            # 二级标题用原语言名: 订阅的 title_raw 常是中文译名(与 effective_title
            # 重复), Bangumi 原名(name)才是原语言标题。
            raw_title_value = str(ab.get("title_raw") or "").strip()
            original_name = str((subject or {}).get("name") or "").strip()
            if original_name and raw_title_value.casefold() == effective_title.casefold():
                raw_title_value = original_name

            save_path = host_path_from_container(config, ab.get("save_path"))
            manual_uploads = self._observe(self.manual_uploads)
            local = self._observe(partial(
                self.scan, save_path, qb_by_host_path, manual_uploads, blocked_writers, root_paths.scan_alias_target,
            ))
            selected_videos, excluded_videos = selected_video_claims(
                config, replacement_sources, qb_by_hash, task_owners, ab, root_paths.canonical_path,
            )
            local = restrict_local_scan(
                local, ab_id, subscriptions_by_path, qb_file_claims, qb_folder_claims, task_owners, manual_uploads,
                selected_videos=selected_videos, excluded_videos=excluded_videos, path_keys=root_paths.keys,
                canonical_path=root_paths.canonical_path, unresolved_directories=unresolved_directories,
            )
            self._observe(partial(self.mapping.resolve_low_confidence_episode_mappings, local, main_episodes, special_episodes, subject))

            source_hashes = {torrent_row_hash(row) for row in related_torrents}
            source_hashes.update(str(source.get("hash") or "").lower() for source in all_episode_sources)
            directory = catalog_save_path_key(config, ab.get("save_path"), root_paths.canonical_path)
            shared_directory = directory in shared_download_paths
            related_tasks: dict[str, dict[str, Any]] = {}

            def associate(task: dict[str, Any]) -> None:
                task_id = str(task.get("hash") or "").lower()
                if not task_id or task_id in related_tasks or qb_by_hash.get(task_id) is None:
                    return
                registered_owners = task_owners.get(task_id, set())
                if registered_owners and registered_owners != {ab_id}:
                    return
                if shared_directory and not registered_owners:
                    return
                if not catalog_save_path_matches(config, task.get("save_path"), ab.get("save_path"), root_paths.canonical_path):
                    return
                related_tasks[task_id] = task

            for hash_key in sorted(key for key in source_hashes if key):
                task = qb_by_hash.get(hash_key)
                if task is not None:
                    associate(task)
            for task in tasks_by_path.get(directory, []):
                associate(task)
            qb_related = list(related_tasks.values())
            compact_rows = related_torrents[-30:]
            row_tasks = {
                key: task
                for row in compact_rows
                if (key := torrent_row_hash(row))
                if (task := qb_by_hash.get(key)) is not None
                if str(task["hash"]).lower() in related_tasks
            }

            active = [q for q in qb_related if q.get("state") in ACTIVE_QB_STATES]
            complete_qb = [q for q in qb_related if (q.get("progress") or 0) >= 0.999
                           and not qb_media_is_processing_or_failed(q.get("state"))]
            missing_qb = [q for q in qb_related if q.get("state") == "missingFiles"]
            progress_size = sum(int(q.get("size") or 0) for q in qb_related)
            progress_done = sum(int(q.get("completed") or 0) for q in qb_related)
            progress_ratio = progress_done / progress_size if progress_size else None
            episode_statuses, numbering = self.projection.episodes(
                expected_count,
                main_episodes,
                local,
                qb_related,
                related_torrents,
                all_episode_sources,
                rss_collection_sources,
                season=effective_season,
            )
            special_episode_statuses = self.projection.specials(
                special_episodes,
                local,
                qb_related,
                related_torrents,
                all_episode_sources,
            )
            effective_active = unresolved_active_qb(active, episode_statuses)
            effective_active_hashes = {
                str(task.get("hash") or "").lower() for task in effective_active if task.get("hash")
            }
            pause_qb_hashes = sorted(
                {
                    str(task.get("hash") or "").lower()
                    for task in active
                    if task.get("hash")
                    and str(task.get("hash") or "").lower() not in effective_active_hashes
                }
            )
            episode_counts = state_counts(episode_statuses)
            display_expected_count = (
                int(numbering.get("tracked_count") or 0)
                if numbering.get("global")
                else expected_count
            )
            display_landed_count = int(episode_counts.get("complete", 0))
            if any(s.get("episode_end") or s.get("episode") == 0 for s in episode_statuses):
                covered = set()
                for s in episode_statuses:
                    if s["status"] != "complete":
                        continue
                    covered.add(s["episode"])
                    if s.get("episode_end"):
                        covered.update(range(int(s["episode"]), int(s["episode_end"]) + 1))
                if not any(ep.get("sort", ep.get("ep")) == 0 for ep in main_episodes):
                    covered.discard(0)
                display_landed_count = len(covered)
            display_missing_count = int(episode_counts.get("missing", 0))

            landed_count = display_landed_count
            if display_expected_count and landed_count >= display_expected_count and not display_missing_count:
                status = "ok"
            elif display_missing_count:
                status = "missing"
            elif effective_active:
                status = "downloading"
            elif local["completed_video_count"] > 0:
                status = "partial"
            else:
                status = "unknown"

            item = {
                "id": ab_id,
                "title": effective_title,
                "raw_title": raw_title_value,
                "season": effective_season,
                "season_raw": effective_season_raw,
                "group_name": ab.get("group_name"),
                "rss_link": ab.get("rss_link"),
                "save_path": ab.get("save_path"),
                "host_save_path": str(save_path) if save_path else None,
                "rss": rss_by_id.get(rss_id) if rss_id else None,
                "subtitle_info": self._observe(partial(self.subtitle_info, ab)),
                "status": status,
                "bangumi_tv": {
                    "match": subject_info,
                    "subject": subject,
                    "error": bgm_error,
                    "rss_error": rss_error,
                    "main_episode_count": len(main_episodes),
                    "special_episode_count": len(special_episodes),
                    "aired_count": len(aired),
                    "expected_count": expected_count,
                    "latest_aired": aired[-1] if aired else None,
                },
                "local": local,
                "qb": {
                    "related_count": len(qb_related),
                    "complete_count": len(complete_qb),
                    "active_count": len(effective_active),
                    "missing_files_count": len(missing_qb),
                    "progress_ratio": progress_ratio,
                    "download_speed": sum(int(q.get("dlspeed") or 0) for q in qb_related),
                    "upload_speed": sum(int(q.get("upspeed") or 0) for q in qb_related),
                    "states": state_counts(qb_related),
                    "active": [compact_qb(q) for q in effective_active[:20]],
                    "missing_files": [compact_qb(q) for q in missing_qb[:20]],
                },
                "torrents": {
                    "ab_count": len(related_torrents),
                    "rss_source_count": len(rss_sources),
                    "replacement_source_count": len(replacement_sources),
                    "downloaded_marked": sum(1 for row in related_torrents if row.get("downloaded")),
                    "rows": [compact_torrent(row, row_tasks) for row in compact_rows],
                },
                "episode_statuses": episode_statuses,
                "special_episode_statuses": special_episode_statuses,
                "numbering": numbering,
                "summary": {
                    "expected_count": display_expected_count,
                    "bangumi_expected_count": expected_count,
                    "landed_count": landed_count,
                    "local_completed_video_count": local["completed_video_count"],
                    "local_completed_episode_count": local["completed_episode_count"],
                    "local_video_count": local["video_count"],
                    "missing_count_estimate": display_missing_count,
                },
                "_pause_qb_hashes": pause_qb_hashes,
            }
            if bgm_error or rss_error:
                return item, {"id": ab_id, "title": ab.get("official_title"), "error": bgm_error or rss_error}
            return item, None

        with ThreadPoolExecutor(max_workers=max(1, min(16, self._observe(self.workers)))) as pool:
            futures = {self._submit(pool, partial(build_item, ab)): int(ab["id"]) for ab in bangumi_rows}
            for future in as_completed(futures):
                try:
                    item, err = future.result()
                    items.append(item)
                    if err:
                        errors.append(err)
                except InterruptedError:
                    raise
                except Exception as exc:
                    errors.append({"id": futures[future], "title": None, "error": f"{type(exc).__name__}: {exc}"})
        pause_hashes = {
            torrent_hash
            for item in items
            for torrent_hash in item.pop("_pause_qb_hashes", [])
            if torrent_hash
        }
        if self._observe(self.qb_observation_source) != qb_source:
            raise OSError("qB connection changed during catalog refresh")
        if self._observe(self.config) != config:
            raise OSError("媒体目录映射已变化，等待重新确认文件状态")
        for torrent_hash in sorted(pause_hashes):
            if qb is None:
                raise OSError("cannot reconcile a task without its downloader")
            try:
                self.execution.commit(partial(self._observe, partial(qb.pause, torrent_hash)))
            except InterruptedError:
                raise
            except Exception as exc:
                logging.getLogger("ab_monitor.qb_reconcile").warning(
                    "failed to pause locally satisfied qB task %s: %s",
                    torrent_hash,
                    exc,
                )
        self.projection.annotate_series(items)
        items.sort(key=lambda item: item["id"])
        blocked = {
            key for identity, paths in video_paths.items() if not qb_file_ready(qb_by_host_path[identity])
            for path in paths for key in root_paths.keys(path)
        }
        for item in items:
            blocked.update(item["local"].pop(BLOCKED_LIBRARY_VIDEO_KEYS, ()))
        blocked_directories = {key for path in unresolved_paths for key in root_paths.keys(path)}
        if index_source != self._observe(self.index_source):
            raise OSError("qB 连接配置已变化，等待重新确认文件状态")

        totals = {
            "items": len(items),
            "ok": sum(1 for item in items if item["status"] == "ok"),
            "downloading": sum(1 for item in items if item["status"] == "downloading"),
            "missing": sum(1 for item in items if item["status"] == "missing"),
            "partial": sum(1 for item in items if item["status"] == "partial"),
            "unknown": sum(1 for item in items if item["status"] == "unknown"),
            "qb_total": len(qb_torrents),
        }
        return {
            "version": self.version,
            "generated_at": self._observe(self.timestamp),
            "settings": self._observe(self.settings_payload),
            "totals": totals,
            "qb_health": qb_health,
            "errors": errors,
            "items": items,
            **({BLOCKED_LIBRARY_VIDEO_KEYS: sorted(blocked)} if blocked else {}),
            **({BLOCKED_LIBRARY_DIRECTORY_KEYS: sorted(blocked_directories)} if blocked_directories else {}),
            **({BLOCKED_VIDEO_VERSIONS: sorted(blocked_versions)} if blocked_versions else {}),
            **({QB_INDEX_EVIDENCE: {"source": index_source, "versions": index_versions}} if index_source else {}),
        }
