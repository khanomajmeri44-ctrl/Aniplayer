"""Explicit new-domain graph; no inheritance, loading, or patching of old core."""
from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast

from ..capabilities.external import ContextExternalExecution
from ..catalog import build as _catalog_build
from ..catalog import episode_mapping as _catalog_mapping
from ..catalog import matching as _catalog_matching
from ..catalog import projection as _catalog_projection
from ..catalog import seeds as _catalog_seeds
from ..catalog.library_file_visibility import (
    BLOCKED_VIDEO_VERSIONS,
    blocked_library_videos,
    indexed_video_key,
    qb_index_source,
    qb_managed_root,
)
from ..catalog.projection import local_today, torrent_row_hash
from ..catalog.qb_readiness import catalog_media_root_paths
from ..catalog.scanning import scan_files
from ..catalog.snapshot import CatalogSnapshotService
from ..catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
from ..configuration.assembly import file_service
from ..configuration.sqlite import SqliteSettingsStore
from ..downloads import execution as _download_execution
from ..downloads import history as _replacement_records
from ..identity.sqlite import SqliteAuthStore
from ..integrations.model_client import OpenAICompatClient
from ..integrations.model_ports import ModelRoutesCallbacks, ModelTransport
from ..integrations.qb import QbClient
from ..jobs import BackgroundJobService
from ..jobs.legacy_bridge import submit_upload_finalize_job
from ..media_storage import MEDIA_STORAGE_GUARD
from ..notifications.assembly import services as notification_services
from ..outbound_proxy import build_purpose_opener, proxy_for
from ..persistence.cache import SqliteCacheAdapter
from ..persistence.clock import now_iso
from ..playback.embedded import EmbeddedMediaConfiguration as _EmbeddedMediaConfiguration
from ..playback.embedded import EmbeddedMediaService as _EmbeddedMediaService
from ..playback.fonts import FontCatalogService as _FontCatalogService
from ..playback.hardware_probe import NativeHardwareProbe
from ..playback.hardware_runtime import HardwareRuntime
from ..playback.inspection import PlaybackInspection as _PlaybackInspection
from ..playback.opensubtitles import OpenSubtitlesService as _OpenSubtitlesService
from ..playback.probe import MediaProbeService as _MediaProbeService
from ..playback.quality_activity import ForegroundPlaybackActivity
from ..playback.sources import PlaybackSourcesService as _PlaybackSourcesService
from ..playback.subtitle_mutations import GuardedSubtitleWrites
from ..playback.subtitle_providers import OpenSubtitlesProvider as _OpenSubtitlesProvider
from ..playback.subtitles import SubtitleService as _SubtitleService
from ..playback.transcode_clients import TranscodePlaybackService as _TranscodePlaybackService
from ..playback.transcode_mounts import TranscodeMounts
from ..playback.transcoding import TranscodeConfiguration as _TranscodeConfiguration
from ..playback.transcoding import TranscodeInputs as _TranscodeInputs
from ..playback.transcoding import TranscodeService as _TranscodeService
from ..repositories.media import MediaRepository
from ..repositories.state import StateRepository
from ..rules.paths import DownloadMounts, host_path_from_container, registered_download_mounts, save_path_matches
from ..services.media_library import MediaLibraryService
from ..services.smb_mounts import SMB_ROOT_DIR
from ..subscriptions import browse as _follow_browse
from ..subscriptions import engine as _subscription_engine
from ..subscriptions import queue as _follow_queue
from ..subscriptions import selection as _follow_selection
from ..subscriptions import service as _subscription_service
from ..subscriptions import store as _subscription_store
from ..subscriptions.calendar_rating_refresh import CalendarRatingRefresher as _CalendarRatingRefresher
from ..uploads import execution as _upload_execution
from ..uploads import finalization as _upload_finalization
from ..uploads import installation as _upload_installation
from ..uploads.conflicts import UploadConflictService as _UploadConflictService
from ..uploads.files import LocalUploadFiles
from ..uploads.mount_writes import UploadDirectories
from ..uploads.planning import UploadPlanningService as _UploadPlanningService
from .clients import build_clients, new_qb
from .execution import RuntimeExecution
from .ownership import fenced_write
from .provider_ports import CatalogQbOperations, RssOperations, UploadEntryOperations
from .quality import build_quality_runtime
from .settings import RuntimeSettings

# Preserve the catalog's historical API version independently of package version.
CATALOG_VERSION = "0.1.1"

class ServiceGraph:
    """Composition-only graph. Domains receive fixed callbacks, never this graph."""
    catalog_snapshot: CatalogSnapshotService
    subscription_service: _subscription_service.SubscriptionService
    follow_queue: _follow_queue.SmartFollowQueueService

    def __init__(self, settings: RuntimeSettings, store: SqliteSettingsStore, cache: SqliteCacheAdapter,
                 repository: StateRepository, auth: SqliteAuthStore, jobs: BackgroundJobService,
                 root: Path,
                 forwarder: Callable[[str, dict[str, Any]], None], *,
                 execution: RuntimeExecution | None = None,
                 finish_upload_session: Callable[[str, str, Path, tuple[int, int, int, int], dict[str, Any]], None] | None = None,
                 ) -> None:
        self.settings, self.app_settings, self.cache = settings, store, cache
        self.repository, self.root = repository, root
        self.media_library_service: MediaLibraryService | None = None
        settings.media_download_mounts_provider = self._media_download_mounts
        self.media_path_validator: Callable[[Path], bool] | None = None
        self.execution = execution = execution if execution is not None else RuntimeExecution()
        self.playback_activity = ForegroundPlaybackActivity(root / 'playback-foreground.activity', execution=execution)
        self.hardware = HardwareRuntime(store, state_root=root / 'hardware', probe=NativeHardwareProbe(
            ffmpeg=lambda: str(settings.ffmpeg_path), directory=root / 'hardware' / 'probe',
            playback_active=self.playback_activity.active))
        self.font_catalog = _FontCatalogService(configuration=lambda: settings, cache=cache,
            select_family=store.select_subtitle_font_family, execution=execution)
        self.configuration_service = file_service(settings, store, cache,
            self.font_catalog.subtitle_font_entries, self.rebuild_clients, execution=execution,
            qb_default_configured=settings.qb_endpoint_configured_in_environment)
        self.configuration_service.apply_service_settings()
        self.clients = build_clients(settings, cache, execution)
        self._metadata_owners = [self.clients.metadata]
        self.subscription_store = _subscription_store.SqliteSubscriptionStore(repository, execution=execution)
        self.catalog_seed = _catalog_seeds.CatalogSeedService(
            self.subscription_store,
            _catalog_seeds.FileSubjectOverrides(lambda: self.settings.overrides_path),
            execution=execution)
        self.catalog_matching = _catalog_matching.SubjectMatchingService(
            lambda value, force: self.clients.metadata.subject(value, force_refresh=force),
            self._search_subject_with_types(),
            lambda value, force: self.clients.catalog.detail(value, force_refresh=force), execution=execution)
        self.catalog_projection = _catalog_projection.CatalogProjectionService(
            today_fn=lambda: local_today(), execution=execution,
            auto_refresh_download=lambda: bool(
                (self.app_settings.private_payload().get("services") or {}).get("auto_refresh_download", True)
            ))
        self.episode_mapping = _catalog_mapping.EpisodeMappingService(
            self.cache, lambda: self.app_settings.private_payload().get("ai") or {},
            lambda: self.ai_client(),
            execution=execution)
        self.replacement_records = _replacement_records.ReplacementHistoryService(
            _replacement_records.CacheReplacementHistoryStore(self.cache),
            timestamp=lambda: now_iso(), execution=execution)
        self.upload_finalization = _upload_finalization.UploadFinalizationService(
            qb=lambda: self.clients.qb, monotonic=lambda: time.monotonic(), execution=execution,
            downloads_root=lambda: self.settings.downloads_host,
            host_path=lambda path: host_path_from_container(self.settings, path),
            save_paths_match=lambda actual, expected: save_path_matches(self.settings, actual, expected))
        persist_upload_job = fenced_write(execution, lambda receipt: submit_upload_finalize_job(
            jobs, receipt["torrent_hashes"], receipt["user"], receipt["title"],
            save_path=receipt["save_path"], reannounce=receipt["reannounce"],
            upload_session_id=receipt["id"], expected_tasks=receipt["expected_tasks"],
        ))
        def submit_uploaded_media(receipt: dict[str, Any]) -> dict[str, Any]:
            job = persist_upload_job(receipt)
            if job.get("background") and (tag := receipt.get("source_tag")):
                self.upload_execution.clear_source_tag(tag)
            return job

        self.upload_installation = _upload_installation.UploadInstallationService(
            cache=self.cache, root=lambda: self.settings.downloads_host,
            files=LocalUploadFiles(UploadDirectories(
                MediaRepository(repository).list_roots, lambda: self.settings.downloads_host, SMB_ROOT_DIR,
            )),
            timestamp=lambda: now_iso(), clock=lambda: time.time(), execution=execution,
            verify_publication_tasks=self.upload_finalization.require_tasks_paused_for_publication,
            submit_finalization=submit_uploaded_media,
            register_source=lambda *args: self.upload_execution.register_publication_source(*args),
            finish_upload_session=fenced_write(execution, finish_upload_session) if finish_upload_session is not None else None)
        self.catalog_builder = _catalog_build.CatalogBuildService(
            seed=self.catalog_seed, matching=self.catalog_matching, projection=self.catalog_projection,
            mapping=self.episode_mapping,
            config=self._catalog_build_config,
            qb=self._catalog_qb, fresh_qb=lambda: self.new_qb(),
            metadata=lambda: self.clients.metadata, rss=lambda: self.clients.rss,
            scan=scan_files, manual_uploads=self.upload_installation.manual_uploads,
            replacement_sources=self.replacement_records.replacement_history_sources,
            subtitle_info=self.replacement_records.subtitle_info_for,
            qb_observation_source=self.configuration_service.qb_inventory_url,
            previous_video_observations=lambda: (self.repository.load_status()[0] or {}).get(BLOCKED_VIDEO_VERSIONS),
            settings_payload=lambda: self.configuration_service.runtime_payload(), version=CATALOG_VERSION,
            today_fn=lambda: local_today(), timestamp=lambda: now_iso(), execution=execution,
            index_source=self.catalog_qb_index_source, index_versions=self._catalog_index_versions)
        self.subscription_selection = _follow_selection.SubscriptionSelectionService(
            requirements=lambda: self.app_settings.private_payload().get("follow"),
            prompt=lambda: (self.app_settings.private_payload().get("ai") or {}).get("follow_group_prompt"),
            filters=_follow_selection.FileRssFilterReader(self.app_settings.private_payload).read,
            rss_rows=self.subscription_store.rss_items, bangumi_rows=self.subscription_store.bangumi_items,
            feed=lambda url, **options: self.clients.rss.feed_items(url, **options),
            model=lambda: self.ai_client(),
            clock=lambda: time.time(), execution=execution)
        self.calendar_rating_refresh = _CalendarRatingRefresher(
            calendar=lambda: self.clients.catalog.calendar(force_refresh=False, allow_stale=True),
            cache=self.cache,
            refresh_subject=lambda subject_id: self.clients.metadata.subject(subject_id, force_refresh=True),
            apply_subject=self.clients.catalog.apply_subject_to_detail,
            execution=execution)
        self.subscription_browse = _follow_browse.SubscriptionBrowseService(
            catalog=lambda: self.clients.catalog, cache=self.cache, selection=self.subscription_selection,
            feed=lambda url, **options: self.clients.rss.feed_items(url, **options),
            execution=execution, rating_refresh=self.calendar_rating_refresh)
        def record_submitted_torrent(
            ab: dict[str, Any],
            source: dict[str, Any],
            episode: int | float,
            info_hash: str,
            save_path: str,
        ) -> None:
            bangumi_id = int(ab.get("id") or 0)
            if bangumi_id <= 0 or not info_hash:
                return
            for existing in self.subscription_store.torrent_items():
                if int(existing.get("bangumi_id") or 0) != bangumi_id:
                    continue
                if torrent_row_hash(existing) == info_hash:
                    return
            rss_link = str(ab.get("rss_link") or "")
            rss_matches = self.subscription_store.rss_by_url(rss_link) if rss_link else []
            rss_id = int(rss_matches[0]["id"]) if rss_matches and rss_matches[0].get("id") is not None else None
            episode_kind = "sp" if str(source.get("episode_kind") or "tv") == "sp" else "tv"
            ep_value = float(episode)
            row_id = _subscription_engine.allocate_engine_ids(self.repository, 1)[0]
            row = {
                "id": int(row_id),
                "bangumi_id": bangumi_id,
                "rss_id": rss_id,
                "episode": ep_value,
                "episode_kind": episode_kind,
                "episode_label": f"SP {ep_value:g}" if episode_kind == "sp" else f"{ep_value:g}",
                "hash": info_hash,
                "name": source.get("name") or source.get("title") or "",
                "url": source.get("url") or "",
                "magnet": source.get("magnet") or "",
                "save_path": save_path,
                "added": True,
                "deleted": False,
                "engine": True,
                "created_at": int(time.time()),
            }
            execution.commit(lambda: self.subscription_store.upsert_torrent(row))

        self.download_service = _download_execution.DownloadExecutionService(
            qb=lambda: self.clients.qb, rss=lambda: RssOperations(self.clients.rss), read_model=self.subscription_store,
            detail=self.subscription_browse.mikan_detail_payload, filters=self.subscription_selection.default_rss_filters,
            history_sources=self.replacement_records.replacement_history_sources,
            record_history=self.replacement_records.record_replacement_history,
            cached_status=lambda: self.catalog_snapshot.cached_snapshot(),
            refresh=lambda **options: self.catalog_snapshot.request_background_refresh(**options),
            downloader_path=self.configuration_service.default_downloader_path,
            begin_commit=lambda: self.subscription_service.begin_domain_commit(), execution=execution,
            status_item=lambda bangumi_id: self.catalog_snapshot.status_item_by_id(bangumi_id),
            save_paths_match=lambda actual, expected: save_path_matches(self.settings, actual, expected),
            record_torrent=record_submitted_torrent)
        self.subscription_engine = _subscription_engine.SubscriptionEngine(
            store=self.subscription_store,
            feed=lambda url, **options: self.clients.rss.feed_items(url, **options),
            add_source=self.download_service.add_download_source_to_qb,
            settings=lambda: self.app_settings.private_payload().get("services") or {},
            cache=self.cache, torrents=lambda: self.download_service.qb.torrents(),
            save_paths_match=self.download_service.qb_save_paths_match,
            confirm_submission=self.download_service.confirm_qb_submission,
            clock=lambda: time.time(), execution=execution)
        self.subscription_service = _subscription_service.SubscriptionService(
            model=lambda: self.ai_client(),
            prompt=lambda: (self.app_settings.private_payload().get("ai") or {}).get("follow_translate_prompt"),
            downloader_path=self.configuration_service.default_downloader_path,
            browse=self.subscription_browse, selection=self.subscription_selection,
            feed=lambda url, **options: self.clients.rss.feed_items(url, **options),
            waiting=lambda *args, **options: self.follow_queue.waiting_follow_response(*args, **options),
            initial_downloads=self.download_service.ensure_initial_downloads,
            refresh=lambda **options: self.catalog_snapshot.request_background_refresh(**options),
            local_submit=partial(_subscription_engine.save_local_subscription, self.subscription_store),
            execution=execution)
        self.follow_queue = _follow_queue.SmartFollowQueueService(
            _follow_queue.CacheSmartFollowStore(self.cache),
            subscribe=self.subscription_service.subscribe_mikan_payload,
            requirements=self.subscription_selection.follow_requirements_default, filters=self.subscription_selection.default_rss_filters,
            begin_commit=self.subscription_service.begin_domain_commit, timestamp=lambda: now_iso(), clock=lambda: time.time(),
            execution=execution)
        self._build_catalog_snapshot_service()
        self.media_path_validator = None
        self.playback_sources = _PlaybackSourcesService(
            configuration=lambda: self.settings, status=self.catalog_snapshot.status_item_by_id,
            refresh=self.catalog_snapshot.status_snapshot,
            validator=lambda target: bool(self.media_path_validator and self.media_path_validator(target)),
            execution=execution, share_selection=type(execution) is RuntimeExecution,
            foreground_activity=self.playback_activity.touch,
            foreground_stream=self.playback_activity.streaming,
            pending_video_writers=self.catalog_snapshot.pending_video_writers,
            smb_root_validator=lambda root_id, base: bool(
                self.media_library_service and self.media_library_service.smb_playback_mount_key(root_id, base)),
            selection_revision=lambda: (
                round(float(self.catalog_snapshot.latest_status_ts or 0), 3), str(self.settings.downloads_host),
                self.repository.media_revision(),
                tuple((row["id"], row["updated_at"], row["enabled"], row["host_path"]) for row in
                    (self.media_library_service.repository.list_roots() if self.media_library_service else []))))
        inspection = _PlaybackInspection()
        self.media_probe = _MediaProbeService(
            configuration=lambda: self.settings, cache=self.cache, probe=MEDIA_STORAGE_GUARD,
            execution=execution, inspection=inspection)
        self.embedded_media = _EmbeddedMediaService(
            configuration=lambda: _EmbeddedMediaConfiguration(self.settings.downloads_host, self.settings.static_dir,
                self.settings.transcode_dir, str(self.settings.ffprobe_path), str(self.settings.ffmpeg_path)),
            cache=self.cache, ensure_media_file_path=self.playback_sources.ensure_media_file_path,
            timestamp=lambda: now_iso(), execution=execution, inspection=inspection)
        subtitle_directories = UploadDirectories(MediaRepository(repository).list_roots, None, SMB_ROOT_DIR)
        self.subtitles = _SubtitleService(
            configuration=lambda: self.settings, cache=self.cache,
            ensure_media_file_path=self.playback_sources.ensure_media_file_path,
            extraction_lock=self.embedded_media.subtitle_extraction_lock,
            timestamp=lambda: now_iso(), execution=execution,
            video=self.playback_sources.video_payload, embedded_streams=self.embedded_media.embedded_subtitle_streams,
            writes=GuardedSubtitleWrites(directory=subtitle_directories.directory),
            require_stable_write_source=subtitle_directories.require_stable_source,
            preferences=lambda: self.app_settings.private_payload().get("subtitles") or {})
        self.opensubtitles_service = _OpenSubtitlesService(
            configuration=lambda: self.app_settings.private_payload().get("subtitles") or {},
            timeout=lambda: self.settings.bgm_timeout_seconds,
            validate_base_url=self.app_settings.validate_opensubtitles_base_url,
            provider=_OpenSubtitlesProvider(
                transport=lambda: build_purpose_opener(self.settings, "opensubtitles"), execution=execution),
            video=self.playback_sources.video_payload, save_subtitle=self.subtitles.store_external_subtitle,
            execution=execution, clock=lambda: time.perf_counter())
        self.upload_conflicts = _UploadConflictService(jobs.find, execution=execution)
        self.upload_planning = _UploadPlanningService(
            configuration=lambda: self.settings, model=self.ai_client,
            qb=lambda: self.clients.qb, rss=lambda: RssOperations(self.clients.rss),
            status=self.catalog_snapshot.status_item_by_id,
            torrent_context=self.download_service.torrent_context, rss_context=self.download_service.rss_source_context,
            ensure_targets=self.upload_conflicts.ensure_available,
            candidates=self.playback_sources.video_candidates_for_item,
            execution=execution)
        self.upload_execution = _upload_execution.UploadExecutionService(
            configuration=lambda: self.settings, qb=lambda: UploadEntryOperations(self.clients.qb), rss=lambda: RssOperations(self.clients.rss),
            planning=self.upload_planning, installation=self.upload_installation,
            finalization=self.upload_finalization, conflicts=self.upload_conflicts,
            status=self.catalog_snapshot.status_item_by_id, ab_row=self.download_service.ab_bangumi_row,
            candidates=self.playback_sources.video_candidates_for_item,
            execution=execution)
        self.follow_service, self.notification_service = notification_services(
            cache, auth.list_users, forwarder, self.catalog_snapshot.status_item_by_id, execution=execution)
        self.quality_jobs = build_quality_runtime(root=root, settings=settings, cache=cache,
                                                jobs=jobs.domain_ports(frozenset({'quality_analysis'})),
                                                sources=self.playback_sources, activity=self.playback_activity,
                                                hardware=self.hardware)
        self._build_transcode_service()

    def _search_subject_with_types(self) -> Callable[..., dict[str, Any] | None]:
        def search(query: str, force: bool = False, types: list[int] | None = None) -> dict[str, Any] | None:
            return self.clients.metadata.search_subject(query, force_refresh=force, types=types)
        return search
    def rebuild_clients(self) -> None:
        # Build first, then publish under the lifetime fence. Closing must never
        # miss a newly published owner or let a stopped refresh replace clients.
        self.execution.checkpoint()
        candidate = build_clients(self.settings, self.cache, self.execution)

        def publish() -> None:
            self._metadata_owners.append(candidate.metadata)
            self.clients = candidate

        try:
            self.execution.commit(publish)
        except BaseException as error:
            try:
                candidate.metadata.close()
            except BaseException as cleanup_error:
                error.add_note(f"unpublished metadata cleanup failed: {type(cleanup_error).__name__}")
            raise

    def close_metadata(self) -> None:
        errors: list[BaseException] = []
        for owner in self._metadata_owners:
            try:
                owner.close()
            except BaseException as error:
                errors.append(error)
        self._metadata_owners.clear()
        if errors:
            raise errors[0]

    def new_qb(self) -> QbClient:
        return new_qb(self.settings, self.execution)

    def ai_client(self) -> OpenAICompatClient:
        routes = ModelRoutesCallbacks(
            lambda base, enabled: proxy_for(self.settings, "ai_model", base, ai_proxy_enabled=enabled),
            lambda enabled: cast(ModelTransport, build_purpose_opener(self.settings, "ai_model", ai_proxy_enabled=enabled)))
        return OpenAICompatClient(self.app_settings.private_payload(), routes=routes, execution=self.execution)

    def _build_catalog_snapshot_service(self) -> None:
        self.catalog_snapshot = CatalogSnapshotService(
            SqliteSnapshotStore(self.repository), lambda: int(self.settings.refresh_interval_seconds),
            self.configuration_service.runtime_payload, lambda force: self.catalog_builder.build(force_refresh=force),
            self.follow_queue.process_smart_follow_queue, self.follow_queue.public_smart_follow_queue,
            lambda payload: self.notification_service.sweep_episode_release_notifications(payload), CATALOG_VERSION,
            media=lambda: self.media_library_service, media_revision=self.repository.media_revision,
            coordinator=SqliteRefreshCoordinator(self.repository), execution=self.execution)

    def _catalog_build_config(self) -> _catalog_build.CatalogBuildConfig:
        library = self.media_library_service
        roots = library.repository.list_roots() if library is not None else []
        return _catalog_build.CatalogBuildConfig(
            self.settings.downloads_host, dict(self.settings.path_aliases), self.settings.fetch_subject_detail,
            self.settings.fetch_episode_detail, catalog_media_root_paths(roots),
            downloader_path=self.settings.downloader_path, media_download_mounts=registered_download_mounts(roots),
        )

    def _catalog_qb(self) -> CatalogQbOperations | None:
        if self.configuration_service.qb_inventory_url():
            return CatalogQbOperations(self.clients.qb)
        # Removing a connection does not confirm that pending writes finished.
        # Retain the last publication until their owner can verify them again.
        previous, _ = self.repository.load_status()
        blocked = blocked_library_videos(previous or {})
        if blocked.files or blocked.directories or blocked.versions:
            raise OSError("上次片库记录仍有未确认的文件，请恢复下载器连接后刷新。")
        return None

    def catalog_qb_index_source(self) -> str | None:
        return qb_index_source(self.configuration_service.qb_inventory_url())

    def _media_download_mounts(self) -> DownloadMounts:
        library = self.media_library_service
        return registered_download_mounts(library.repository.list_roots()) if library is not None else {}

    def _catalog_index_versions(self) -> list[str]:
        library = self.media_library_service
        if library is None:
            return []
        return sorted({
            indexed_video_key(Path(host) / item / file, fingerprint, downloader)
            for host, downloader, primary, item, file, fingerprint in library.repository.indexed_video_versions()
            if qb_managed_root(downloader, primary)
        })

    def _transcode_coordination_path(self) -> Path:
        return self.root / "transcode-lifecycle.lock"

    def _transcode_configuration(self) -> _TranscodeConfiguration:
        return _TranscodeConfiguration(
            transcode_dir=Path(self.settings.transcode_dir), static_dir=Path(self.settings.static_dir),
            ffmpeg_path=self.settings.ffmpeg_path, transcode_max_active=self.settings.transcode_max_active,
            transcode_segment_seconds=self.settings.transcode_segment_seconds, transcode_preset=self.settings.transcode_preset,
            transcode_threads=self.settings.transcode_threads, transcode_readrate=self.settings.transcode_readrate,
            transcode_multi_variant=self.settings.transcode_multi_variant)


    def _build_transcode_service(self) -> None:
        # TranscodeLifecycle has its own fence and uncanceled cleanup context.
        execution = ContextExternalExecution()
        self.transcode_service = _TranscodeService(
            configuration=self._transcode_configuration,
            inputs=_TranscodeInputs(
                video=self.playback_sources.video_payload, metadata=self.media_probe.video_metadata,
                duration=self.media_probe.video_duration_seconds, resolve_subtitle=self.subtitles.resolve_subtitle_for_transcode,
                subtitle_streams=self.embedded_media.embedded_subtitle_streams,
                font_bundle=self.embedded_media.ensure_subtitle_font_bundle,
                quality_recipe=self.quality_jobs.read_source_recipe,
                software_recipe=self.quality_jobs.read_software_source_recipe, hardware=self.hardware,
                versioned_video=self.playback_sources.video_payload_for_version,
                selected_video_subtitle=self.subtitles.resolve_subtitle_for_selected_video),
            execution=execution, coordination_path=self._transcode_coordination_path,
            hls_mounts=TranscodeMounts(
                lambda: self.media_library_service.repository.list_roots() if self.media_library_service else [],
                lambda root_id, base: self.media_library_service.smb_playback_mount_key(root_id, base, resolve_base=False)
                if self.media_library_service else None,
            ))
        self.transcode_playback = _TranscodePlaybackService(self.transcode_service, execution=execution,
                                                          foreground_activity=self.playback_activity.touch)
        self.transcode_sessions = self.transcode_service.sessions
