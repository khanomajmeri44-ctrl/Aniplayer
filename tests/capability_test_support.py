"""Explicit capability composition for isolated service doubles."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.capabilities.transcodes import TranscodeCapabilities


def _metadata_search(metadata: Any) -> Any:
    def search(query: str, refresh: bool = False, types: Any = None) -> Any:
        if types is None:
            return metadata.search_subject(query, force_refresh=refresh)
        return metadata.search_subject(query, force_refresh=refresh, types=types)
    return search


def inject_media_test_ports(runtime: Any) -> Any:
    """Compose declared media ports from the deliberately partial unit doubles."""
    from ab_monitor.capabilities.media import MediaCatalogCapabilities
    from ab_monitor.integrations.capabilities import LegacyMediaMetadataAdapter, LegacyMediaRootAdapter
    from job_domain_test_support import inject_job_role_ports
    inject_job_role_ports(runtime)
    monitor = getattr(runtime, "monitor", SimpleNamespace())
    settings = getattr(monitor, "settings", SimpleNamespace(ab_config=True))
    cache = getattr(monitor, "cache", SimpleNamespace(get=lambda *_args: None, get_any=lambda *_args: None,
                                                    set=lambda *_args: None))
    configuration = getattr(monitor, "app_settings", SimpleNamespace(private_payload=lambda: {}))
    metadata = getattr(monitor, "bgm", SimpleNamespace())
    model = getattr(monitor, "ai_client", lambda: SimpleNamespace(available=lambda: False))
    legacy = getattr(runtime, "legacy", SimpleNamespace())

    def apply(host: str, downloader: str, sync: bool) -> None:
        settings.downloads_host = Path(host)
        settings.downloader_path = downloader.rstrip("/")
        if sync:
            monitor.sync_services_to_ab_config()

    runtime.media_catalog = MediaCatalogCapabilities(
        LegacyMediaRootAdapter(lambda: Path(getattr(settings, "downloads_host", ".")),
                               getattr(monitor, "default_downloader_path", lambda: "/downloads"),
                               lambda: bool(getattr(settings, "ab_config", True)), apply),
        LegacyMediaMetadataAdapter(
            _metadata_search(metadata),
            lambda value, refresh: metadata.subject(value, force_refresh=True) if refresh else metadata.subject(value),
            lambda value, refresh=False: metadata.episodes(value, force_refresh=True) if refresh else metadata.episodes(value)),
        cache, configuration, model, getattr(monitor, "video_metadata", lambda _path: {}),
        lambda: str(getattr(settings, "ffmpeg_path", "ffmpeg")),
        lambda: Path(getattr(settings, "static_dir", ".")),
        getattr(legacy, "provider_installment_identity", lambda _row: {}),
    )
    return runtime


def new_media_test_service() -> Any:
    from ab_monitor.services.media_library import MediaLibraryService

    service = object.__new__(MediaLibraryService)
    service.runtime = inject_media_test_ports(SimpleNamespace())
    service._jobs = None
    return service


def transcode_test_ports(monitor: Any) -> TranscodeCapabilities:
    def active_keys() -> set[str]:
        with monitor.transcode_lock:
            return set(monitor.collect_active_transcode_keys_locked())
    return TranscodeCapabilities(lambda: Path(monitor.settings.transcode_dir), active_keys,
                                 monitor.read_transcode_status, monitor.write_transcode_status,
                                 monitor.transcode_pid_running, monitor.stop_transcode_payload,
                                 lambda: int(getattr(monitor.settings, "transcode_max_active", 2) or 2))
