"""Independent runtime factory using explicit modern domain ownership."""
from __future__ import annotations

import copy
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast

from ..api.compatibility_server import CompatibilityServer
from ..capabilities.agent import (
    AgentCoverCapabilities,
    AgentDownloadCapabilities,
    AgentDownloadOperations,
    AgentMetadataCapabilities,
    AgentModel,
    AgentResearchCapabilities,
    AgentTrialOperations,
    SourceSelectionCapabilities,
    SubscriptionCapabilities,
)
from ..capabilities.bgm_progress import BgmProgressCapabilities
from ..capabilities.cache import MetadataCacheView
from ..capabilities.configuration import AgentSettingsCapabilities, AIAdministrationCapabilities
from ..capabilities.credits import CreditsCapabilities
from ..capabilities.download_maintenance import DuplicateCapabilities, SeededCapabilities
from ..capabilities.episode_queue import EpisodeQueueCapabilities
from ..capabilities.maintenance import JobExecutionCapabilities, WorkerMaintenanceCapabilities
from ..capabilities.media import MediaCatalogCapabilities, MediaModel
from ..capabilities.metadata import TmdbCapabilities
from ..capabilities.netdisk import NetdiskResponse, PikPakCapabilities, QuarkCapabilities, primary_media_root_host_path
from ..capabilities.playback import DanmakuCapabilities
from ..capabilities.qr_login import QrLoginCapabilities
from ..capabilities.transcodes import TranscodeCapabilities
from ..capabilities.web import (
    BonusAccess,
    DownloadStatusCapabilities,
    WebAuthCapabilities,
    WebCatalogCapabilities,
    WebNotificationCapabilities,
    WebPlaybackCapabilities,
    WebPushCapabilities,
)
from ..catalog.projection import local_today
from ..config import AppConfig
from ..configuration.secrets import read_openlist_admin_password
from ..configuration.sqlite import SqliteSettingsStore
from ..identity.sqlite import SqliteAuthStore
from ..images import ImageAssetService
from ..integrations.capabilities import (
    LegacyAccountManagementAdapter,
    LegacyAgentIdentityAdapter,
    LegacyBgmProgressNetwork,
    LegacyCatalogAdapter,
    LegacyConfigurationAdapter,
    LegacyCoverSource,
    LegacyCreditsSource,
    LegacyDuplicateAdapter,
    LegacyMediaMetadataAdapter,
    LegacyMediaRootAdapter,
    LegacyModelAdapter,
    LegacyNetworkAdapter,
    LegacyQueueAdapter,
    LegacySeededAdapter,
    LegacySeededPaths,
    LegacyStatusRefreshAdapter,
    LegacyWebNetworkAdapter,
    ProxyConfigurationView,
)
from ..integrations.model_client import OpenAICompatClient
from ..integrations.model_ports import ModelRoutesCallbacks, ModelTransport
from ..integrations.model_trace import current_model_trace
from ..jobs import BackgroundJobService, LegacyJobExecutionAdapter, LifetimeJobStore, SqliteJobStore
from ..jobs.legacy_execution import LegacyExecutionCallbacks
from ..media_storage import MEDIA_STORAGE_GUARD
from ..outbound_proxy import AsyncPurposeClient, build_direct_first_opener, build_purpose_opener, config_for, proxy_for
from ..persistence.cache import SqliteCacheAdapter
from ..playback.thumbnails import PlaybackThumbnailService, ThumbnailConfiguration
from ..repositories.media import MediaRepository
from ..repositories.state import StateRepository
from ..rules import episodes as episode_rules
from ..rules import installments as installment_rules
from ..rules import paths as path_rules
from ..rules import sources as source_rules
from ..services.media_library import MediaLibraryService
from ..services.qb_queue_policy import QbQueuePolicyService
from ..services.smb_mounts import SMB_ROOT_DIR
from ..services.transcodes import TranscodeSupervisor
from ..services.uploads import ResumableUploadService
from ..uploads.mount_writes import UploadDirectories
from .assembly import ServiceGraph
from .clients import DynamicImageTransport, ProviderConfiguration
from .compatibility import bind_compatibility
from .contracts import Runtime
from .execution import RuntimeExecution
from .lifecycle import RuntimeLifecycle
from .model import _call_external, _model_execution_scope, _model_port, _probe_ai_client
from .netdisk import GuardedNetdiskTransport
from .ownership import fenced_write
from .settings import RuntimeSettings


def build_runtime(config: AppConfig, *, compatibility: bool, recover_jobs: bool = False) -> Runtime:
    """Build the independent Web/Worker runtime from fixed domain capabilities."""
    from ..backup.service import BackupService

    config.ensure_directories()
    BackupService(config.state_db, config.root_dir / "secrets", config.state_db.parent / "backups").recover_pending()
    repository = StateRepository(config.state_db)
    repository.initialize()
    cache_adapter = SqliteCacheAdapter(repository)
    settings_store = SqliteSettingsStore(repository, config.root_dir / "app-settings.json",
                                         lock_path=config.root_dir / "settings.lock")
    auth = SqliteAuthStore(repository, config.root_dir / "auth.json", lock_path=config.root_dir / "auth.lock")
    auth.public_https = config.public_https
    settings = RuntimeSettings.from_env()
    default_root = Path("/opt/ab-bangumi-monitor")
    for field_name, relative_name in (
        ("cache_path", "cache.json"), ("status_cache_path", "status-cache.json"),
        ("overrides_path", "overrides.json"), ("auth_path", "auth.json"),
        ("app_settings_path", "app-settings.json"), ("static_dir", "static"),
        ("transcode_dir", "transcode-cache")):
        if Path(getattr(settings, field_name)) == default_root / relative_name:
            setattr(settings, field_name, config.root_dir / relative_name)
    execution = RuntimeExecution()
    jobs_store = LifetimeJobStore(SqliteJobStore(repository, config.root_dir / "background-jobs.lock"),
                                 execution.write_scope)
    jobs_service = BackgroundJobService(
        jobs_store,
        lease_alive=lambda job_id: (
            repository.lease_active(f"job-run:{job_id}")
            or repository.lease_active(f"media-scan:{job_id}")
            or repository.lease_active(f"acoustic-scan:{job_id}")
        ),
    )
    def forwarder(user_id: str, entry: dict[str, Any]) -> None:
        def enrich_episode_details() -> None:
            """给转发条目补单集名称/篇章(邮件模板消费); 任何失败静默跳过,
            厂商推送与邮件的既有字段不受影响。"""
            try:
                item = graph.catalog_snapshot.status_item_by_id(int(entry.get("bangumi_id") or 0))
                if not isinstance(item, dict):
                    return
                entry.setdefault("installment_label", str(item.get("installment_label") or ""))
                subject = (item.get("bangumi_tv") or {}).get("subject") if isinstance(item.get("bangumi_tv"), dict) else {}
                subject_id = int((subject or {}).get("id") or 0)
                if not subject_id:
                    return
                episodes = graph.clients.metadata.episodes(subject_id)
                wanted: set[float] = set()
                for n in entry.get("episodes") or []:
                    try:
                        wanted.add(float(n))
                    except (TypeError, ValueError):
                        continue
                details: list[dict[str, float | str]] = []
                for ep in episodes or []:
                    raw_number = ep.get("sort")
                    if raw_number is None:
                        raw_number = ep.get("ep")
                    if raw_number is None:
                        continue
                    try:
                        number = float(raw_number)
                    except (TypeError, ValueError):
                        continue
                    if number in wanted:
                        details.append({"episode": number, "title": str(ep.get("name_cn") or ep.get("name") or "")})
                details.sort(key=lambda row: float(row["episode"]))
                entry["episode_details"] = details
            except Exception:
                pass

        enrich_episode_details()
        from ..services.vendor_push import forward_feed_entries
        forward_feed_entries(settings_store, cache_adapter, [entry], user_id)
        try:
            from ..services.email_push import forward_feed_email
            from ..services.emailer import email_config_from, send_email
            forward_feed_email(auth, settings_store, cache_adapter, [entry], user_id, send_email, email_config_from)
        except Exception:
            pass
    try:
        upload_sessions = ResumableUploadService(repository, config.upload_dir)
        graph = ServiceGraph(settings, settings_store, cache_adapter, repository, auth,
                             jobs_service, config.root_dir, forwarder, execution=execution,
                             finish_upload_session=upload_sessions.complete_recovered_publication)
    except BaseException:
        repository.engine.dispose()
        raise
    job_execution = LegacyJobExecutionAdapter(LegacyExecutionCallbacks(
        background_jobs=jobs_service, subscribe_mikan_payload=graph.subscription_service.subscribe_mikan_payload,
        finalize_uploaded_qb_media=graph.upload_finalization.finalize_uploaded_qb_media,
        start_background_refresh=graph.catalog_snapshot.start_background_refresh,
        record_user_mikan_follow=graph.follow_service.record_user_mikan_follow,
        summarize_background_job_error=graph.subscription_service.summarize_background_job_error,
        remove_user_mikan_follow_if_job=graph.follow_service.remove_user_mikan_follow_if_job))
    compatibility_server: CompatibilityServer | None = None
    stop_acoustic: Callable[[], None] | None = None

    def close_acoustic() -> None:
        if stop_acoustic is not None:
            stop_acoustic()

    def close_transport() -> None:
        if compatibility_server is not None:
            compatibility_server.close()

    def compatibility_url() -> str:
        if compatibility_server is None:
            raise RuntimeError("compatibility server is not running")
        return compatibility_server.url

    lifecycle = RuntimeLifecycle(graph.transcode_playback, close_acoustic, close_transport, graph.subscription_browse.close,
                                 graph.catalog_snapshot.close, graph.close_metadata, graph.quality_jobs.close, graph.hardware.close, repository.engine.dispose,
                                 begin_shutdown=graph.execution.begin_shutdown)
    try:
        graph.upload_installation.recover_interrupted_media_uploads()
        jobs_service.recover_after_restart(requeue=recover_jobs)
        settings.transcode_multi_variant = bool(config.transcode_multi_variant)
        metadata_cache = MetadataCacheView(cache_adapter.get, cache_adapter.get_any,
                                          fenced_write(graph.execution, cache_adapter.set))
        configuration = LegacyConfigurationAdapter(settings_store.private_payload,
            fenced_write(graph.execution, settings_store.patch_services))
        def scoped(operation: Callable[..., Any]) -> Any:
            return partial(_call_external, _model_execution_scope, operation)

        def model_port() -> LegacyModelAdapter:
            graph.execution.checkpoint()
            routes = ModelRoutesCallbacks(
                lambda base, enabled: proxy_for(settings, "ai_model", base, ai_proxy_enabled=enabled),
                lambda enabled: cast(ModelTransport, build_purpose_opener(settings, "ai_model", ai_proxy_enabled=enabled)),
            )
            return _model_port(OpenAICompatClient(settings_store.private_payload(), routes=routes, execution=graph.execution), _model_execution_scope)

        netdisk_transport = GuardedNetdiskTransport(
            lambda request, timeout: cast(NetdiskResponse, build_purpose_opener(settings, "pikpak").open(request, timeout=timeout)),
            graph.execution)
        media_roots = MediaRepository(repository)
        netdisk_directories = UploadDirectories(media_roots.list_roots, lambda: settings.downloads_host, SMB_ROOT_DIR)

        def netdisk_output_root() -> str:
            return primary_media_root_host_path(media_roots.list_roots()) or str(settings.downloads_host)

        def validate_and_apply_ai(values: dict[str, Any]) -> dict[str, Any]:
            candidate = OpenAICompatClient({"ai": copy.deepcopy(values)}, proxy=settings.outbound_proxy, execution=graph.execution)
            report = _probe_ai_client(candidate)
            if report["success"]:
                graph.configuration_service.update_app_settings_payload({"ai": copy.deepcopy(values)})
            return report

        refresh_proxy = graph.configuration_service.refresh_proxy_configuration
        network = LegacyNetworkAdapter(ProxyConfigurationView(lambda: copy.deepcopy(config_for(settings))),
                                       lambda: float(settings.bgm_timeout_seconds), refresh_proxy)
        # qB clients can be rebuilt when routes/configuration change. Resolve each
        # declared operation at call time without exposing a core/client provider.
        def qb_configured() -> bool:
            return bool(graph.configuration_service.qb_inventory_url())

        # The watcher and completion tracker share this read-only queue view.
        # Never substitute an empty list in validated mutation/recovery adapters.
        queue = LegacyQueueAdapter(lambda: graph.clients.qb.torrents() if qb_configured() else [],
                                   lambda value: graph.clients.qb.top_priority(value))


        def apply_media_root(host: str, downloader: str, sync_external: bool) -> None:
            settings.downloads_host = Path(host)
            settings.downloader_path = downloader.rstrip("/")
            services = settings_store.private_payload().get("services") or {}
            # Local Windows roots remain usable in memory without persisting an
            # invalid container path into the compatibility settings.
            if host.startswith("/") and (
                services.get("downloads_host") != host or services.get("downloader_path") != downloader
            ):
                settings_store.update_from_payload({"services": {"downloads_host": host, "downloader_path": downloader}})

        from ..services.vendor_push import (
            push_config,
            register_registration,
            registrations_for,
            unregister_registration,
        )

        def read_web_push_config() -> dict[str, Any]:
            settings_store.refresh()
            return copy.deepcopy(push_config(settings_store))

        # Web 侧图片域服务: 三条图片路径的规则归 ImageAssetService 所有。封面
        # 路径与 HTML 请求共用当前 Mikan 客户端的节流门/opener(经 provider 动态
        # 解析, refresh_runtime_clients 重建后不留旧快照), 通用图片走公网取图
        # 能力, bgm 代理走 Web 网络能力的异步客户端。
        from ..agents.network import fetch_public_bytes

        web_network_adapter = LegacyWebNetworkAdapter(lambda: copy.deepcopy(config_for(settings)))
        web_image_service = ImageAssetService(
            configuration=ProviderConfiguration(settings),
            execution=graph.execution,
            transport=DynamicImageTransport(lambda: graph.clients.mikan_transport),
            gate_provider=lambda: graph.clients.gate,
            public_fetcher=fetch_public_bytes,
            proxy_provider=web_network_adapter.proxy,
            bgm_client_factory=web_network_adapter.client,
        )

        def prefetch_calendar_assets() -> None:
            graph.clients.catalog.prefetch_calendar_assets(day=None, include_details=False)

        catalog_snapshot = graph.catalog_snapshot
        # lambda 闭包引用尚未完成赋值的 runtime(构造完成后才被调用):
        # 前置声明让 mypy 能解析这些延迟求值点的类型(2026-11-30 审查 E-1)。
        runtime: Runtime
        runtime = Runtime(
            config, repository, _close=lambda: lifecycle.close(),
            quality_jobs=graph.quality_jobs,
            _compatibility_url=compatibility_url,
            _compatibility_ready=lambda: compatibility_server is not None and compatibility_server.ready(),
            web_auth=WebAuthCapabilities(
                auth.COOKIE_NAME, auth.GUEST_DEVICE_COOKIE, auth.SESSION_SECONDS, auth.verify_session, auth.has_permission, auth.is_admin,
                auth.public_state, auth.make_session, auth.session_cookie, auth.clear_cookie, auth.has_users,
                fenced_write(graph.execution, auth.create_first_user), auth.authenticate,
                fenced_write(graph.execution, auth.bump_session_epoch), auth.safe_user,
                fenced_write(graph.execution, auth.delete_user),
                auth.list_users, auth.user_by_id, auth.user_email_taken,
                fenced_write(graph.execution, auth.set_user_email), fenced_write(graph.execution, auth.clear_user_email),
                fenced_write(graph.execution, auth.set_user_email_push), auth.user_by_email,
                fenced_write(graph.execution, auth.create_user),
                auth.make_guest_session, auth.guest_device_cookie, auth.resolve_guest_device,
                auth.guest_access_enabled, fenced_write(graph.execution, auth.set_guest_access), auth.guest_user),
            catalog_snapshot=catalog_snapshot,
            catalog_matching=graph.catalog_matching,
            catalog_seed=graph.catalog_seed,
            catalog_projection=graph.catalog_projection,
            episode_mapping=graph.episode_mapping,
            catalog_builder=graph.catalog_builder,
            replacement_records=graph.replacement_records,
            upload_installation=graph.upload_installation,
            upload_finalization=graph.upload_finalization,
            upload_planning=graph.upload_planning,
            playback_sources=graph.playback_sources,
            media_probe=graph.media_probe,
            font_catalog=graph.font_catalog,
            thumbnails=PlaybackThumbnailService(
                configuration=lambda: ThumbnailConfiguration(config.root_dir / "static" / "episode-thumbnails", runtime.web_playback.ffmpeg_path()),
                video=cast("Callable[[int, float, int, str], dict[str, Any]]", lambda item, episode, index, kind="tv": runtime.web_playback.video(item, episode, index, kind)),
                trusted_path=lambda path: runtime.web_playback.trusted_path(path),
                storage=lambda: runtime.web_playback.storage, execution=graph.execution),
            embedded_media=graph.embedded_media,
            subtitles=graph.subtitles,
            opensubtitles=graph.opensubtitles_service,
            upload_execution=graph.upload_execution,
            upload_conflicts=graph.upload_conflicts,
            follow_queue=graph.follow_queue,
            subscription_selection=graph.subscription_selection,
            subscription_browse=graph.subscription_browse,
            subscription_service=graph.subscription_service,
            subscription_engine=graph.subscription_engine,
            download_service=graph.download_service,
            subscription_store=graph.subscription_store,
            web_catalog=WebCatalogCapabilities(
                LegacyCatalogAdapter(lambda refresh, force: catalog_snapshot.status_snapshot(refresh_now=refresh, force_refresh=force)),
                lambda: float(catalog_snapshot.latest_status_ts or 0),
                lambda payload, user: graph.follow_service.annotate_user_follows(payload, user),
                fenced_write(graph.execution, lambda owner: cache_adapter.delete("user_follows", owner))),
            download_status=DownloadStatusCapabilities(
                lambda: graph.clients.qb.torrents(), lambda value: graph.clients.qb.torrent_files(value),
                lambda live, files: path_rules.qb_file_entries(settings, live, files),
                source_rules.aggregate_qb_progress, episode_rules.same_episode_number,
                lambda left, right: path_rules.save_path_matches(settings, left, right),
                lambda details: episode_rules.episode_numbering_plan(details, [])[1]),
            web_playback=WebPlaybackCapabilities(
                graph.playback_sources.video_payload,
                graph.playback_sources.video_candidates_for_item, graph.playback_sources.is_trusted_path,
                lambda remote: graph.clients.covers.cached_cover_url(remote, fetch_missing=False),
                lambda subject: graph.clients.metadata.episodes(subject), graph.font_catalog.subtitle_font_entries,
                lambda: Path(settings.static_dir), lambda: str(settings.ffmpeg_path), storage=MEDIA_STORAGE_GUARD,
                bonus=BonusAccess(graph.playback_sources.bonus_material, auth.traffic_remaining_bytes,
                                  fenced_write(graph.execution, auth.record_traffic), graph.playback_sources.streaming_activity)),
            notifications=WebNotificationCapabilities(
                lambda user: graph.notification_service.notifications_payload(user), lambda payload, user: graph.notification_service.mark_notifications_read(payload, user)),
            web_push=WebPushCapabilities(read_web_push_config, fenced_write(graph.execution, settings_store.patch_push),
                lambda owner: registrations_for(cache_adapter, owner),
                fenced_write(graph.execution, lambda owner, provider, registration: register_registration(cache_adapter, owner, provider, registration)),
                fenced_write(graph.execution, lambda owner: unregister_registration(cache_adapter, owner))),
            web_network=web_network_adapter,
            images_provider=lambda: web_image_service,
            research=AgentResearchCapabilities(
                AgentMetadataCapabilities(
                    scoped(lambda query: graph.clients.metadata.search_subject(query)),
                    scoped(lambda value, refresh: graph.clients.metadata.subject(value, force_refresh=refresh)),
                    scoped(lambda value: graph.clients.metadata.related_subjects(value)), scoped(lambda: graph.clients.metadata.calendar()),
                    scoped(lambda query, tags, first, last: graph.clients.metadata.search_subjects_by_tag(query, tags, first, last)),
                    scoped(lambda query: graph.clients.metadata.search_persons(query)), scoped(lambda value: graph.clients.metadata.person_subjects(value)),
                    scoped(lambda query: graph.clients.catalog.search(query))),
                LegacyCatalogAdapter(lambda refresh, force: catalog_snapshot.status_snapshot(refresh_now=refresh, force_refresh=force)),
                lambda: cast(AgentModel, model_port()), lambda: proxy_for(settings, "agent_web"),
                AgentCoverCapabilities(scoped(lambda remote: graph.clients.covers.prefetch_cover(remote)),
                                       lambda remote: graph.clients.covers.image_cache_path(remote), lambda: str(settings.ffmpeg_path),
                                       lambda remote: str(graph.clients.covers.cached_cover_url(remote, fetch_missing=False) or remote)),
                current_model_trace),
            cache=metadata_cache,
            identity=LegacyAgentIdentityAdapter(auth.user_by_id, auth.is_admin, auth.effective_permissions, auth.has_permission),
            source_rules=SourceSelectionCapabilities(source_rules.item_requirement_rejections, source_rules.source_quality_score,
                episode_rules.extract_rss_episode_span, episode_rules.extract_special_episode_number, episode_rules.extract_rss_episode_label,
                episode_rules.extract_episode_number),
            subscriptions=SubscriptionCapabilities(graph.subscription_selection.follow_requirements_default, graph.subscription_selection.default_rss_filters,
                                                    graph.follow_service.record_user_mikan_follow, graph.follow_service.user_follow_payload),
            downloads=AgentDownloadCapabilities(
                AgentDownloadOperations(lambda: graph.clients.qb.torrents(), lambda value: graph.clients.qb.resume(value),
                    lambda value: graph.clients.qb.pause(value),
                    lambda value: graph.clients.qb.top_priority(value), lambda url, path: graph.clients.qb.add_url(url, path),
                    lambda content, name, path: graph.clients.qb.add_torrent_bytes(content, name, path),
                    lambda value, files: graph.clients.qb.delete(value, files), lambda value: graph.clients.qb.torrent_files(value),
                    lambda value, index, priority: graph.clients.qb.set_file_priority(value, index, priority),
                    AgentTrialOperations(
                        lambda url, path, tag: graph.clients.qb.add_url(url, path, tag=tag),
                        lambda content, name, path, tag: graph.clients.qb.add_torrent_bytes(content, name, path, tag=tag),
                        lambda tag: graph.clients.qb.delete_tag_definition(tag),
                        graph.download_service.qb_save_paths_match)),
                scoped(graph.download_service.retry_download_from_source), graph.configuration_service.default_downloader_path, path_rules.ab_safe_path_segment),
            accounts=LegacyAccountManagementAdapter(auth.list_users,
                lambda value, permissions, enabled, actor: fenced_write(graph.execution, auth.update_user)(
                    value, permissions=permissions, enabled=enabled, actor_id=actor)),
            configuration=configuration,
            ai_admin=AIAdministrationCapabilities(lambda: _probe_ai_client(graph.ai_client()), validate_and_apply_ai),
            # 小寻设置工具与管理端设置页共用同一条读写链: 读=脱敏公开视图,
            # 写=字段级白名单校验 + 跨进程 settings lock + 客户端重建。
            settings_admin=AgentSettingsCapabilities(
                graph.configuration_service.app_settings_payload,
                fenced_write(graph.execution, graph.configuration_service.update_app_settings_payload)),
            job_execution=JobExecutionCapabilities(job_execution.run_subscribe_job, job_execution.run_upload_finalize_job),
            media_catalog=MediaCatalogCapabilities(
                LegacyMediaRootAdapter(lambda: Path(settings.downloads_host), graph.configuration_service.default_downloader_path,
                                       graph.configuration_service.sync_target_ready,
                                       fenced_write(graph.execution, apply_media_root)),
                LegacyMediaMetadataAdapter(
                    scoped(lambda query, refresh, types=None: graph.clients.metadata.search_subject(query, force_refresh=refresh, types=types)),
                    scoped(lambda value, refresh: graph.clients.metadata.subject(value, force_refresh=True) if refresh else graph.clients.metadata.subject(value)),
                    scoped(lambda value, refresh=False: graph.clients.metadata.episodes(value, force_refresh=True) if refresh else graph.clients.metadata.episodes(value)),
                    scoped(lambda value: graph.clients.metadata.related_subjects(value)),
                    scoped(lambda value: graph.clients.metadata.cached_related_subjects(value))),
                metadata_cache, configuration, lambda: cast(MediaModel, model_port()), scoped(graph.media_probe.scan_metadata),
                lambda: str(settings.ffmpeg_path or "ffmpeg"), lambda: Path(settings.static_dir),
                installment_rules.provider_installment_identity),
            maintenance=WorkerMaintenanceCapabilities(
                LegacyStatusRefreshAdapter(lambda: int(settings.refresh_interval_seconds), catalog_snapshot.begin,
                                           lambda: catalog_snapshot._refresh_worker(False),
                                           lambda: catalog_snapshot.last_refresh_error, catalog_snapshot.abandon),
                LegacyCoverSource(lambda remote, fetch: graph.clients.covers.cached_cover_url(remote, fetch_missing=fetch),
                                  lambda remote: graph.clients.covers.prefetch_cover(remote)),
                lambda: prefetch_calendar_assets(), qb_configured=qb_configured),
            qr_login=QrLoginCapabilities(auth.user_by_id),
            bgm_progress=BgmProgressCapabilities(repository.get_preferences,
                # 必须经 status_item_by_id 双源解析: 进度里的 bangumi_id 既可能是
                # 媒体库虚拟 id(>=1e9)也可能是 AB 目录卡 id(如 4053)。只接
                # lookup_virtual_item 时 AB 卡的观看进度会在 _subject_id 静默
                # 返回 None, bgm 同步对整个 AB 目录永不触发(danmaku/credits
                # 均走 status_item_by_id, 这里对齐)。
                lambda value: catalog_snapshot.status_item_by_id(value),
                LegacyBgmProgressNetwork(lambda timeout, redirects: AsyncPurposeClient(settings, "bangumi", timeout=timeout, follow_redirects=redirects))),
            transcodes=TranscodeCapabilities(lambda: Path(settings.transcode_dir), graph.transcode_service.active_keys,
                                            graph.transcode_service.read_transcode_status, graph.transcode_service.write_transcode_status,
                                            graph.transcode_service.transcode_pid_running, graph.transcode_playback.stop_transcode_payload,
                                            lambda: int(getattr(settings, "transcode_max_active", 2) or 2)),
            transcode_playback=graph.transcode_playback,
            episode_queue=EpisodeQueueCapabilities(configuration, metadata_cache, queue),
            tmdb=TmdbCapabilities(configuration, metadata_cache, network),
            quark=QuarkCapabilities(configuration, lambda: read_openlist_admin_password(settings_store.path),
                                    path_rules.ab_safe_path_segment, graph.configuration_service.default_downloader_path,
                                    # 网盘取回落媒体根 host_path(进程可达且可被扫描);
                                    # download_root 是 qB 视角, 本容器未挂载时取回会
                                    # 落进容器可写层并随重建丢失(2026-10-12 实证)。
                                    netdisk_output_root, netdisk_directories.directory),
            pikpak=PikPakCapabilities(configuration, lambda: bool(config_for(settings).get("enabled")),
                                      netdisk_transport.open,
                                      lambda: str(local_today().isoformat()), path_rules.ab_safe_path_segment,
                                      graph.configuration_service.default_downloader_path,
                                      lambda: graph.clients.qb.torrents(validate_inventory=True),
                                      source_rules.magnet_from_source,
                                      netdisk_output_root, netdisk_directories.directory),
            credits=CreditsCapabilities(LegacyCreditsSource(
                lambda value, refresh: graph.clients.metadata.characters(value, force_refresh=True) if refresh else graph.clients.metadata.characters(value),
                lambda value, refresh: graph.clients.metadata.subject_persons(value, force_refresh=True) if refresh else graph.clients.metadata.subject_persons(value),
                lambda value, refresh: graph.clients.metadata.person(value, force_refresh=True) if refresh else graph.clients.metadata.person(value),
                lambda value, refresh: graph.clients.metadata.person_subjects(value, force_refresh=True) if refresh else graph.clients.metadata.person_subjects(value),
                lambda value, refresh: graph.clients.metadata.person_characters(value, force_refresh=True) if refresh else graph.clients.metadata.person_characters(value),
                lambda value, refresh: graph.clients.metadata.subject(value, force_refresh=True) if refresh else graph.clients.metadata.subject(value)),
                LegacyCoverSource(lambda remote, fetch: graph.clients.covers.cached_cover_url(remote, fetch_missing=fetch),
                                  lambda remote: graph.clients.covers.prefetch_cover(remote)),
                lambda value: catalog_snapshot.status_item_by_id(value)),
            danmaku=DanmakuCapabilities(configuration, graph.playback_sources.video_payload,
                                        lambda: Path(settings.downloads_host), lambda bid: catalog_snapshot.status_item_by_id(bid),
                                        graph.media_probe.video_duration_seconds,
                                        graph.playback_sources.ensure_media_file_path,
                                        graph.playback_sources.video_candidates_for_item),
            refresh_proxy=refresh_proxy,
            refresh_clients=graph.configuration_service.refresh_runtime_clients,
            qb_queue_policy=QbQueuePolicyService(
                lambda: graph.clients.qb.preferences(), lambda values: graph.clients.qb.set_preferences(values),
                lambda: graph.clients.qb.get_json("/api/v2/torrents/info"), repository),
            hardware=graph.hardware,
            duplicate_episodes=DuplicateCapabilities(
                configuration,
                LegacyDuplicateAdapter(
                    lambda: graph.clients.qb.torrents(validate_inventory=True),
                    lambda value: graph.clients.qb.torrent_files(value),
                    lambda value, delete_files: graph.clients.qb.delete(value, delete_files=delete_files),
                ),
                episode_rules.extract_episode_number,
                default_downloader_path=graph.configuration_service.default_downloader_path,
                subscription_records=lambda: (
                    graph.subscription_store.bangumi_items(),
                    graph.subscription_store.torrent_items(),
                ),
                host_path=lambda value: path_rules.host_path_from_container(settings, value),
            ),
            seeded_media=SeededCapabilities(configuration, LegacySeededAdapter(
                lambda: graph.clients.qb.torrents(validate_inventory=True), lambda value: graph.clients.qb.torrent_files(value),
                lambda value, delete_files: graph.clients.qb.delete(value, delete_files=delete_files),
                lambda value: graph.clients.qb.pause(value), lambda value: graph.clients.qb.resume(value),
                lambda value: graph.clients.qb.recheck(value), lambda: graph.clients.qb.configuration.qb_url),
                LegacySeededPaths(lambda: Path(settings.downloads_host), lambda: Path(settings.transcode_dir),
                                 lambda: str(settings.ffmpeg_path), lambda: str(settings.ffprobe_path),
                                 lambda value: path_rules.host_path_from_container(settings, value)),
                upload_records=cache_adapter, storage=MEDIA_STORAGE_GUARD),
        )
        runtime.jobs = jobs_service.capabilities()
        runtime.media_library = MediaLibraryService(runtime, qb_index_source=graph.catalog_qb_index_source)
        # AI 字幕服务: web 端提交/状态, worker 端执行同一实例结构(两个进程各建各的)。
        from ..aisubs import AiSubtitleService

        runtime.ai_subtitles = AiSubtitleService(
            runtime,
            ffmpeg_path=lambda: str(settings.ffmpeg_path),
            ffprobe_path=lambda: str(settings.ffprobe_path),
            artifacts_dir=lambda: Path(settings.transcode_dir),
            opener_factory=lambda: build_purpose_opener(settings, "asr_transcribe"),
            characters_fetcher=lambda subject_id: graph.clients.metadata.characters(subject_id),
        )
        # 画面文字翻译: 同一结构双进程构建; OCR 栈缺失时服务仍在(提交时优雅报错)。
        from ..hardsub import HardsubService

        runtime.hardsub = HardsubService(
            runtime,
            ffmpeg_path=lambda: str(settings.ffmpeg_path),
            ffprobe_path=lambda: str(settings.ffprobe_path),
            artifacts_dir=lambda: Path(settings.transcode_dir),
            model_dir=lambda: config.state_db.parent / "hardsub-models",
            subtitle_writes=graph.subtitles.writes,
            require_stable_source=graph.subtitles.require_stable_write_source,
            fonts_dir=lambda: Path(settings.static_dir) / "fonts",
        )
        # 声学 OP/ED/插入曲扫描与按需网易云 NCM-AFP 识曲服务: 双进程同构。
        from ..acoustic import AcousticService

        runtime.acoustic = AcousticService(
            runtime,
            ffmpeg_path=lambda: str(settings.ffmpeg_path),
            transcode_dir=lambda: Path(settings.transcode_dir),
            # NCM 识别外呼走统一出站传输(DirectFirstOpener: 优先直连国内网易云接口避免海外
            # 代理风控/超时, 直连传输或 403/429/5xx 失败时回退 metadata 代理), 避免裸 urlopen。
            opener_factory=lambda: build_direct_first_opener(settings, "metadata"),
            model_dir=lambda: config.state_db.parent / "acoustic-models",
        )
        stop_acoustic = runtime.acoustic.close
        graph.media_library_service = runtime.media_library
        graph.media_path_validator = runtime.media_library.is_trusted_media_path
        # Runtime startup consumes the persisted primary root without rewriting it;
        # external synchronization is reserved for an explicit administrator change.
        runtime.media_library.apply_primary_to_runtime(sync_external=False)
        if compatibility:
            supervisor = TranscodeSupervisor(
                runtime.transcodes, idle_seconds=config.transcode_idle_seconds,
                interval_seconds=config.transcode_reaper_seconds,
                startup_grace_seconds=config.transcode_startup_grace_seconds,
                cache_max_bytes=config.transcode_cache_max_bytes,
                cache_max_age_seconds=config.transcode_cache_max_age_seconds,
                cache_cleanup_seconds=config.transcode_cache_cleanup_seconds,
                failed_cache_grace_seconds=config.transcode_failed_cache_grace_seconds)
            graph.transcode_playback.attach_supervisor(supervisor)
            runtime.transcode_supervisor = supervisor
            supervisor.start()
            compatibility_server = CompatibilityServer(bind_compatibility(graph, runtime.web_auth, auth, runtime.jobs.web))
            compatibility_server.start()
        return runtime
    except BaseException as error:
        try:
            lifecycle.close()
        except BaseException as cleanup_error:
            error.add_note(f"runtime cleanup also failed: {type(cleanup_error).__name__}")
        raise
