"""Shared helpers for job-domain tests: build a real service on a temp store."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from ab_monitor.jobs import BackgroundJobService, SqliteJobStore
from ab_monitor.jobs.ports import DomainJobCapabilities, MediaJobCapabilities
from ab_monitor.repositories.state import StateRepository

_STORES: WeakKeyDictionary[BackgroundJobService, SqliteJobStore] = WeakKeyDictionary()


def register_job_store(service: BackgroundJobService, store: SqliteJobStore) -> BackgroundJobService:
    """Test composition keeps the seeding capability separate from the service."""
    _STORES[service] = store
    return service


def job_store_for(service: BackgroundJobService) -> SqliteJobStore:
    return _STORES[service]


def seed_job_store(service: BackgroundJobService, rows: dict[str, dict[str, Any]]) -> None:
    job_store_for(service).replace_all(rows)


def read_job_rows(service: BackgroundJobService | DomainJobCapabilities | MediaJobCapabilities) -> dict[str, dict[str, Any]]:
    """Assertions use detached query records, without reaching into the service."""
    query = service.queries if isinstance(service, (DomainJobCapabilities, MediaJobCapabilities)) else service
    return {str(row["id"]): row for row in query.find(lambda _row: True, cleaned=False)}


def legacy_job_update(service: BackgroundJobService, job_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    """Exercise the compatibility setter and its lifecycle protection."""
    from ab_monitor.jobs import MonitorJobsBridgeMixin

    bridge = MonitorJobsBridgeMixin()
    bridge.background_jobs = service
    return bridge._set_background_job(job_id, **updates)


def build_job_service(seed: dict[str, dict[str, Any]] | None = None) -> BackgroundJobService:
    root = Path(tempfile.mkdtemp(prefix="job-domain-test-"))
    repository = StateRepository(root / "state.db")
    repository.initialize()
    store = SqliteJobStore(repository, root / "background-jobs.lock")
    service = register_job_store(BackgroundJobService(store), store)
    if seed:
        import copy

        seed_job_store(service, copy.deepcopy(seed))
    return service


def inject_job_role_ports(runtime: Any) -> Any:
    """Explicit test composition; production never converts raw engines."""
    engine = getattr(runtime, "jobs", None)
    if isinstance(engine, BackgroundJobService):
        runtime.jobs = engine.capabilities()
    return runtime


def inject_quark_test_port(runtime: Any) -> Any:
    """Fixture composition only: declare exactly what the Quark client receives."""
    from types import SimpleNamespace

    from ab_monitor.capabilities.netdisk import QuarkCapabilities
    from ab_monitor.integrations.capabilities import LegacyConfigurationAdapter

    inject_job_role_ports(runtime)
    if hasattr(runtime, "quark"):
        return runtime
    monitor = getattr(runtime, "monitor", None)
    legacy = getattr(runtime, "legacy", None)
    empty_configuration = SimpleNamespace(private_payload=lambda: {}, patch_services=lambda _values: None)
    configuration = LegacyConfigurationAdapter(
        lambda: getattr(monitor, "app_settings", empty_configuration).private_payload(),
        lambda values: getattr(monitor, "app_settings", empty_configuration).patch_services(values))
    settings_path = getattr(getattr(monitor, "app_settings", None), "path", None)
    password = getattr(legacy, "read_openlist_admin_password", lambda _path: "")
    runtime.quark = QuarkCapabilities(configuration, lambda: password(settings_path) if settings_path is not None else "",
                                      getattr(legacy, "ab_safe_path_segment", lambda value: value),
                                      lambda: str(getattr(monitor, "default_downloader_path", lambda: "/tmp/synthetic")()))
    return runtime


def inject_netdisk_test_ports(runtime: Any) -> Any:
    from types import SimpleNamespace

    from ab_monitor.capabilities.netdisk import PikPakCapabilities

    inject_quark_test_port(runtime)
    if hasattr(runtime, "pikpak"):
        return runtime
    monitor = getattr(runtime, "monitor", None)
    legacy = getattr(runtime, "legacy", None)
    configuration = runtime.quark.configuration
    def unexpected_transport(_request: Any, _timeout: float) -> Any:
        raise AssertionError("unexpected netdisk network request")
    runtime.pikpak = PikPakCapabilities(configuration, lambda: False, unexpected_transport,
                                      lambda: "2026-10-01", runtime.quark.safe_segment, runtime.quark.download_root,
                                      getattr(getattr(monitor, "qb", SimpleNamespace()), "torrents", lambda: []),
                                      getattr(legacy, "magnet_from_source", lambda name, url, value: None))
    return runtime


def inject_agent_tool_ports(runtime: Any) -> Any:
    """Explicit Agent fixture composition; production has no core fallback."""
    from types import SimpleNamespace

    from ab_monitor.capabilities.agent import (
        AgentCoverCapabilities,
        AgentDownloadCapabilities,
        AgentDownloadOperations,
        AgentMetadataCapabilities,
        AgentResearchCapabilities,
        AgentTrialOperations,
        SourceSelectionCapabilities,
        SubscriptionCapabilities,
    )
    from ab_monitor.integrations.capabilities import (
        LegacyAccountManagementAdapter,
        LegacyAgentIdentityAdapter,
        LegacyCatalogAdapter,
        LegacyConfigurationAdapter,
    )
    from ab_monitor.outbound_proxy import proxy_for

    inject_job_role_ports(runtime)
    monitor = getattr(runtime, "monitor", SimpleNamespace())
    legacy = getattr(runtime, "legacy", SimpleNamespace())
    def invoke(group: str, operation: str, *args: Any, **kwargs: Any) -> Any:
        target = getattr(monitor, group) if group else monitor
        return getattr(target, operation)(*args, **kwargs)
    if not hasattr(runtime, "research"):
        runtime.research = AgentResearchCapabilities(
            AgentMetadataCapabilities(
                lambda query: invoke("bgm", "search_subject", query),
                lambda value, refresh: invoke("bgm", "subject", value, force_refresh=True) if refresh else invoke("bgm", "subject", value),
                lambda value: invoke("bgm", "related_subjects", value), lambda: invoke("bgm", "calendar"),
                lambda query, tags, first, last: invoke("bgm", "search_subjects_by_tag", query, tags, first, last),
                lambda query: invoke("bgm", "search_persons", query), lambda value: invoke("bgm", "person_subjects", value),
                lambda query: invoke("mikan", "search", query)),
            LegacyCatalogAdapter(lambda refresh, force: invoke("", "status_snapshot", refresh_now=refresh, force_refresh=force)
                                 if refresh or force else invoke("", "status_snapshot")),
            lambda: invoke("", "ai_client"), lambda: proxy_for(getattr(monitor, "settings", SimpleNamespace()), "agent_web"),
            AgentCoverCapabilities(lambda value: invoke("mikan", "prefetch_cover", value),
                lambda value: invoke("mikan", "image_cache_path", value),
                lambda: str(getattr(getattr(monitor, "settings", None), "ffmpeg_path", "ffmpeg")),
                lambda value: invoke("mikan", "cached_cover_url", value, fetch_missing=False)),
            lambda: str(getattr(legacy, "current_model_trace", lambda: "")()))
    if not hasattr(runtime, "subscriptions"):
        runtime.subscriptions = SubscriptionCapabilities(lambda: invoke("", "follow_requirements_default"),
            lambda: invoke("", "default_rss_filters"), lambda *args, **kwargs: invoke("", "record_user_mikan_follow", *args, **kwargs))
    if not hasattr(runtime, "downloads"):
        runtime.downloads = AgentDownloadCapabilities(
            AgentDownloadOperations(lambda: invoke("qb", "torrents"), lambda value: invoke("qb", "resume", value),
                lambda value: invoke("qb", "pause", value),
                lambda value: invoke("qb", "top_priority", value), lambda url, path: invoke("qb", "add_url", url, path),
                lambda content, name, path: invoke("qb", "add_torrent_bytes", content, name, path),
                lambda value, files: invoke("qb", "delete", value, files), lambda value: invoke("qb", "torrent_files", value),
                lambda value, index, priority: invoke("qb", "set_file_priority", value, index, priority),
                AgentTrialOperations(
                    lambda url, path, tag: invoke("qb", "add_url", url, path, tag=tag),
                    lambda content, name, path, tag: invoke("qb", "add_torrent_bytes", content, name, path, tag=tag),
                    lambda tag: getattr(getattr(monitor, "qb", None), "delete_tag_definition", lambda _tag: None)(tag),
                    lambda actual, expected: actual == expected)),
            lambda *args, **kwargs: invoke("", "retry_download_from_source", *args, **kwargs),
            lambda: invoke("", "default_downloader_path"), lambda value: legacy.ab_safe_path_segment(value))
    if not hasattr(runtime, "accounts"):
        auth = getattr(runtime, "auth", None)
        runtime.accounts = LegacyAccountManagementAdapter(lambda: auth.list_users(),
            lambda value, permissions, enabled, actor: auth.update_user(value, permissions=permissions, enabled=enabled, actor_id=actor)) if auth is not None else None
    if not hasattr(runtime, "identity"):
        auth = getattr(runtime, "auth", None)
        runtime.identity = LegacyAgentIdentityAdapter(lambda value: auth.user_by_id(value),
            lambda value: bool(auth.is_admin(value)), lambda value: list(auth.effective_permissions(value)),
            lambda value, permission: bool(auth.has_permission(value, permission))) if auth is not None else None
    if not hasattr(runtime, "source_rules"):
        runtime.source_rules = SourceSelectionCapabilities(
            getattr(legacy, "item_requirement_rejections", None), getattr(legacy, "source_quality_score", None),
            getattr(legacy, "extract_rss_episode_span", None), getattr(legacy, "extract_special_episode_number", None),
            getattr(legacy, "extract_rss_episode_label", None), getattr(legacy, "extract_episode_number", None))
    if not hasattr(runtime, "cache"):
        runtime.cache = getattr(monitor, "cache", None)
    if not hasattr(runtime, "configuration"):
        runtime.configuration = LegacyConfigurationAdapter(
            lambda: monitor.app_settings.private_payload() if hasattr(monitor, "app_settings") else {},
            lambda _values: None)
    return runtime
