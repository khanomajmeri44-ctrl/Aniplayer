#!/usr/bin/env python3
"""Reject new raw legacy dependencies, reflection and job-storage bypasses.

This is an architectural guard, not a Python sandbox. The full modern backend
and diagnostic tools are scanned; exceptions name exact composition owners.
"""
from __future__ import annotations

import argparse
import ast
import runpy
from pathlib import Path

_CATALOG_CHECKS = runpy.run_path(str(Path(__file__).with_name("catalog_scanning_boundary_rules.py")))
SCANNING_EXPORTS = _CATALOG_CHECKS["SCANNING_EXPORTS"]
_WORKER_CHECKS = runpy.run_path(str(Path(__file__).with_name("worker_scheduling_boundary_rules.py")))
_MEDIA_PROJECTION_CHECKS = runpy.run_path(str(Path(__file__).with_name("media_catalog_projection_boundary_rules.py")))
media_catalog_projection_ownership_violations = _MEDIA_PROJECTION_CHECKS["media_catalog_projection_ownership_violations"]

RAW = {"monitor", "_monitor", "auth", "_auth", "_legacy", "_settings"}
PRIVATE = {"_engine", "_subscribe", "_upload_finalize", "_service", "_store", "_background_job_store", "__dict__", "__self__", "__closure__", "__getattribute__",
           "_read", "_read_any", "_write", "_available", "_json", "_tools", "_stream", "_parse"}
CORE_MODULES = {"ab_bangumi_monitor", "ab_monitor_legacy_core"}
# Mikan 门面上已被 images 域取代的图片方法; 任何位置(含组装)都不得再调,
# 一律经 monitor.mikan.images 使用新服务。HTML/搜索表面(search/calendar/
# detail/localize_*)也已迁入 mikan 独立域, 两类方法均不得调旧门面。
LEGACY_IMAGE_FACADE_METHODS = frozenset({"image_cache_path", "static_image_url", "cached_cover_url", "prefetch_cover"})
LEGACY_CATALOG_FACADE_METHODS = frozenset({
    "calendar", "search", "detail", "prefetch_cards", "prefetch_calendar_assets", "parse_calendar",
    "parse_bangumi_cards", "parse_detail", "search_calendar_fallback", "refresh_detail_bangumi",
    "hydrate_detail_bangumi_from_cache", "apply_subject_to_detail", "localize_card", "localize_detail",
    "_request_text", "_throttle",
})
PURE_RULE_OWNERS = {'sanitize_requirements': 'sources', 'parse_untrusted_xml': 'xml', 'xml_local_name': 'xml', 'xml_child_text': 'xml', 'xml_child_attr': 'xml', 'mikan_rss_ids': 'sources', 'ab_filter_values': 'sources', 'torrent_url_candidates': 'sources', 'extract_rss_episode_number': 'episodes', 'safe_basename': 'paths', 'ab_safe_path_segment': 'paths', 'aggregate_qb_progress': 'sources', 'chinese_numeral_value': 'episodes', 'download_progress_line_without_recursing': 'sources', 'ensure_under_download_root': 'paths', 'episode_alias_pairs': 'episodes', 'episode_number_from_detail': 'episodes', 'episode_numbering_plan': 'episodes', 'extract_decimal_episode_label': 'episodes', 'extract_episode_number': 'episodes', 'extract_rss_episode_label': 'episodes', 'extract_rss_episode_span': 'episodes', 'extract_special_episode_number': 'episodes', 'filter_matches_title': 'sources', 'format_size': 'sources', 'format_speed': 'sources', 'host_path_from_container': 'paths', 'is_collection_title': 'episodes', 'item_requirement_rejections': 'sources', 'local_episode_aliases_from_texts': 'episodes', 'magnet_from_source': 'sources', 'official_episode_numbers': 'episodes', 'provider_installment_identity': 'installments', 'qb_file_entries': 'paths', 'requirement_flags': 'sources', 'safe_episode_number': 'episodes', 'same_episode_number': 'episodes', 'source_quality_score': 'sources', 'title_language_variant': 'sources', 'title_quality_markers': 'sources', 'torrent_hash_from_url': 'sources'}
PURE_RULE_OWNERS.update({'ensure_under_directory': 'paths'})
PURE_RULE_OWNERS.update({'parse_season_number': 'installments', 'season_identity_from_title': 'installments', 'strip_installment_arc': 'installments', 'installment_identity': 'installments', 'annotate_series_installments': 'installments'})
CATALOG_PROJECTION_EXPORTS = frozenset(['torrent_row_hash', 'magnet_from_torrent_row', 'torrent_source_from_row', 'build_special_episode_statuses', 'safe_episode_int', 'qb_episode_number', 'torrent_episode_number', 'expected_episode_numbers', 'detect_global_numbering', 'official_expected_count', 'remap_local_season_episode_aliases', 'local_episode_aliases_from_qb_sizes', 'episode_air_sets', 'download_progress_line', 'aggregate_completed_file_progress', 'episode_matches_season', 'build_episode_statuses', 'state_counts', 'unresolved_active_qb', 'completed_local_qb_hashes', 'compact_qb', 'compact_torrent'])
LEGACY_RULE_EXPORTS = PURE_RULE_OWNERS.keys() | CATALOG_PROJECTION_EXPORTS | {"matching_episode_source", "target_episode_list"} | SCANNING_EXPORTS
PROJECTION_CLOCK_EXPORTS = {"episode_air_sets", "build_episode_statuses", "build_special_episode_statuses"}
PROJECTION_CONSTANT_OWNERS = {'_SEASON_TITLE_PATTERNS': '_rules_installments', '_ENGLISH_ORDINAL_SEASONS': '_rules_installments', '_EAST_ASIAN_DIGITS': '_rules_installments', '_INSTALLMENT_TITLE_PATTERNS': '_rules_installments', '_ARC_SUFFIX_PATTERNS': '_rules_installments', 'ACTIVE_QB_STATES': '_catalog_projection'}
MODEL_EXPORTS = {"OpenAICompatClient", "current_model_trace", "_record_model_trace", "_AI_MODEL_TRACE"}
CATALOG_SNAPSHOT_METHODS = {"_empty_status", "_load_status_cache", "_save_status_cache", "start_background_refresh", "_refresh_worker", "try_adopt_persisted_status", "status_snapshot", "status_item_by_id", "_enriched_snapshot"}
CATALOG_SNAPSHOT_STATE = {"status_lock", "latest_status", "latest_status_ts", "refreshing", "refresh_started_at", "last_refresh_error"}
CATALOG_SNAPSHOT_BINDINGS = CATALOG_SNAPSHOT_METHODS | CATALOG_SNAPSHOT_STATE
CATALOG_MATCHING_METHODS = {"choose_subject"}
CATALOG_MATCHING_EXPORTS = {"score_subject"}
CATALOG_MATCHING_BINDINGS = CATALOG_MATCHING_METHODS | CATALOG_MATCHING_EXPORTS
CATALOG_BUILD_METHODS = {"build"}
REPLACEMENT_HISTORY_METHODS = {"replacement_history", "record_replacement_history", "replacement_history_sources", "subtitle_info_for"}
SUBSCRIPTION_SELECTION_METHODS = {'initial_sources_across_candidates', 'follow_requirements_default', 'existing_rss_by_url', 'group_quality_candidates', 'default_rss_filters', 'initial_sources_for_group', 'score_group_items', 'existing_mikan_subscriptions', 'ai_choose_follow_group'}
SUBSCRIPTION_SELECTION_EXPORTS = {'initial_episode_sources', 'filters_from_requirements', 'auto_variant_filters_for_selected_sources'}
SUBSCRIPTION_BROWSE_METHODS = {'start_mikan_prefetch', 'start_mikan_items_prefetch', 'refresh_mikan_payload', 'enrich_mikan_cards', 'start_mikan_asset_prefetch', 'mikan_calendar_payload', 'mikan_search_payload', 'mikan_detail_payload'}
SUBSCRIPTION_BROWSE_EXPORTS = {"validate_subgroup_id"}
SUBSCRIPTION_EXECUTION_METHODS = ['_subscribe_mikan_payload_impl', 'ai_translate_ab_analysis', 'confirm_ab_subscription', 'prepare_ab_bangumi_data', 'public_download_plan', 'rss_payload_for_group', 'sanitize_ai_ab_data', 'submit_ab_subscription', 'subscribe_mikan_payload', 'summarize_background_job_error']
SUBSCRIPTION_EXECUTION_METHODS = set(SUBSCRIPTION_EXECUTION_METHODS)
SUBSCRIPTION_EXECUTION_EXPORTS = {"sanitize_filters", "path_text_is_suspicious"}
DOWNLOAD_EXECUTION_METHODS = {'fallback_metadata_download_with_torrent', 'finalize_qb_download', 'cached_retry_source', 'retry_download_from_source', 'replacement_context', 'ab_bangumi_row', 'add_download_source_to_qb', 'submit_replacement_source', 'retry_download', 'rss_source_context', 'retry_download_payload', 'replacement_download_payload', 'replacement_options_payload', 'ensure_initial_downloads', 'wait_for_qb_hash', 'torrent_context', 'replacement_sources', 'prepare_existing_qb_retry'}
DOWNLOAD_EXECUTION_EXPORTS = {"matching_episode_source", "target_episode_list"}
UPLOAD_INSTALLATION_METHODS = {
    "manual_uploads", "record_manual_upload", "media_upload_journal_dir", "media_lock_dir",
    "media_file_identity", "media_journal_identity", "safe_media_journal_path", "write_media_upload_journal",
    "media_target_thread_lock", "media_target_lock", "replay_media_upload_record", "recover_media_upload_journal",
    "recover_interrupted_media_uploads", "install_uploaded_media", "write_uploaded_stream",
}
UPLOAD_INSTALLATION_EXPORTS = {"manual_upload_key"}
UPLOAD_FINALIZATION_METHODS = {
    "pause_qb_tasks_for_media_replace", "finish_qb_media_replace", "resume_qb_if_media_unchanged",
    "finalize_uploaded_qb_media", "_finalize_uploaded_qb_media_impl",
}
_PLAYBACK_CHECKS = runpy.run_path(str(Path(__file__).with_name("playback_boundary_rules.py")))
_TRANSCODE_CHECKS = runpy.run_path(str(Path(__file__).with_name("transcode_boundary_rules.py")))
_FACADE_AST = _PLAYBACK_CHECKS["_AST"]
bound_names = _FACADE_AST["bound_names"]
_MODULE_MOVES = _FACADE_AST["module_moves"](Path(__file__).resolve().parents[1] / "backend" / "ab_monitor")
normalized = _FACADE_AST["normalized"]
module_execution_nodes = _FACADE_AST["module_execution_nodes"]
FONT_METHODS = _PLAYBACK_CHECKS["FONT"].methods
FONT_EXPORTS = _PLAYBACK_CHECKS["FONT"].exports
PLAYBACK_METHODS = _PLAYBACK_CHECKS["PLAYBACK"].methods
PLAYBACK_EXPORTS = _PLAYBACK_CHECKS["PLAYBACK"].exports
SUBTITLE_RULE_EXPORTS = _PLAYBACK_CHECKS["SUBTITLE_RULES"].exports
EMBEDDED_METHODS = frozenset().union(*(contract.methods for contract in _PLAYBACK_CHECKS["EMBEDDED_FACADES"]))
EMBEDDED_EXPORTS = _PLAYBACK_CHECKS["EMBEDDED"].exports
OPENSUBTITLES_METHODS = _PLAYBACK_CHECKS["OPENSUBTITLES"].methods
TRANSCODE_RULE_EXPORTS = _TRANSCODE_CHECKS["RULES"].exports
TRANSCODE_READ_METHODS = _TRANSCODE_CHECKS["TRANSCODE_READ_METHODS"]
TRANSCODE_READ_EXPORTS = _TRANSCODE_CHECKS["TRANSCODE_READ_EXPORTS"]
TRANSCODE_LIFECYCLE_METHODS = {name for name in _TRANSCODE_CHECKS["LIFECYCLE"].methods if not name.startswith("_")}
UPLOAD_EXECUTION_METHODS = {"upload_for_torrent", "upload_for_source", "upload_for_episode_file", "ensure_upload_targets_available"}
UPLOAD_PLANNING_METHODS = {'bulk_upload_plan_payload', 'upload_filename_check_payload', 'source_upload_context', 'upload_preflight_payload'}
UPLOAD_PLANNING_EXPORTS = {'torrent_content_entries', 'upload_size_mismatch', 'UploadSizeMismatchError', 'choose_torrent_content_entry', 'choose_torrent_content_path', 'torrent_content_paths', 'SUB_EXTENSIONS', 'bdecode', 'unique_upload_copy_target', 'decode_torrent_text'}
SMART_FOLLOW_METHODS = {"smart_follow_queue", "save_smart_follow_queue", "public_smart_follow_queue", "add_smart_follow_wait", "process_smart_follow_queue", "waiting_follow_response"}
CATALOG_MAPPING_METHODS = {"resolve_low_confidence_episode_mappings"}
CATALOG_SEED_METHODS = {"load_ab"}
CATALOG_SEED_EXPORTS = {"sqlite_rows", "load_overrides"}
CATALOG_READER_MODULES = {"ab_monitor.integrations.autobangumi_storage", "ab_monitor.catalog.seeds"}
CATALOG_SEED_BINDINGS = CATALOG_SEED_METHODS | CATALOG_SEED_EXPORTS
NOTIFICATION_EXPORTS = {"rss_follow_key", "user_follow_identity_keys", "user_follow_card_keys", "now_iso", "parse_iso_timestamp"}
NOTIFICATION_METHODS = {"_user_follow_id", "_user_follow_store", "_user_follow_keys", "annotate_user_follows", "_set_user_follow_keys", "_remove_user_follow_keys", "record_user_mikan_follow", "remove_user_mikan_follow_if_job", "user_follow_payload", "episode_release_signature", "sweep_episode_release_notifications", "_append_episode_release_entries", "notifications_payload", "mark_notifications_read"}
EFFECTIVE_CONFIGURATION_METHODS = {"read_ab_config", "apply_service_settings", "service_settings_payload", "sync_services_to_ab_config", "refresh_proxy_configuration", "refresh_runtime_clients", "_settings_payload", "app_settings_payload", "update_app_settings_payload", "default_downloader_path", "test_ai_settings_payload"}
CONFIGURATION_EXPORTS = {"qb_url_from_ab_downloader", "ab_downloader_from_qb_url", "limited_settings_payload", "Settings", "env_int", "env_float", "build_test_ai_settings", "AppSettingsStore", "_modern_original_settings_store", "DEFAULT_FOLLOW_REQUIREMENTS", "PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS", "LEGACY_DEFAULT_FOLLOW_REQUIREMENTS", "DEFAULT_RESOURCE_SITES_LEGACY", "OPENSUBTITLES_API_BASE", "_openlist_admin_password_file", "read_openlist_admin_password", "write_openlist_admin_password", "delete_openlist_admin_password", "migrate_openlist_admin_password"}
IDENTITY_EXPORTS = {"AuthStore", "_modern_original_auth_store", "PERMISSION_GROUPS", "PERMISSION_TREE", "_TREE_LEAVES", "ALL_PERMISSIONS", "DEFAULT_USER_PERMISSIONS", "_tree_leaves", "unique_temp_path", "fsync_directory", "fsync_file", "atomic_write_json"}
STORE_SYMBOLS = {"SqliteJobStore", "LifetimeJobStore", "JobStore", "CacheEntry", "MonitorJobsBridgeMixin", "LegacyJobExecutionAdapter", "BackgroundJobService"}
# Exact new composition imports; this grants no core/reflection/private-state access.
RUNTIME_JOB_IMPORTS = {
    "runtime/factory.py": {"BackgroundJobService", "SqliteJobStore", "LifetimeJobStore", "LegacyJobExecutionAdapter"},
    "runtime/assembly.py": {"BackgroundJobService"},
}
# Standalone old-core diagnostics are not modern services. Their existing
# imports are declared by exact filename and symbol, never by package.
STANDALONE_IMPORTS = {
    "tools/subtitle_rules_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/playback_sources_probe_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/upload_planning_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/upload_execution_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/inspect_qb_hash.py": {"QbClient", "Settings"},
    # Baseline capture for the metadata parity transcript; refuses to run once
    # the legacy BangumiClient implementation is replaced by the facade.
    "tools/metadata_parity_capture.py": {"ab_bangumi_monitor"},
    # Baseline capture for the image parity transcript; refuses to run once
    # the legacy MikanClient image implementation is replaced by the facade.
    "tools/image_parity_capture.py": {"ab_bangumi_monitor"},
    # Source-proven upload baseline capture rejects the migrated facade.
    "tools/upload_installation_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/upload_finalization_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/font_catalog_parity_capture.py": {"ab_bangumi_monitor"},
    "tools/embedded_media_parity_capture.py": {"ab_bangumi_monitor"},
}
ROOT_FUNCTIONS = {"load_legacy_module", "_probe_ai_client", "probe_ai_configuration", "_model_port", "_call_external", "configured_model", "diagnostic_model_trace", "sqlite_auth_store", "sqlite_settings_store", "build_runtime"}
ROOT_METHODS = {
    "LegacyRuntime": {"compatibility_url", "compatibility_ready", "start_compatibility_server", "close"},
    "SqliteCacheAdapter": {"__init__", "get_entry", "set", "delete"},
}
OWNED_PRIVATE = {
    ("hardsub/ocr.py", "RapidOcrEngine"): {"_engine"},
    ("jobs/legacy_execution.py", "LegacyJobExecutionAdapter"): {"_engine", "_subscribe"},
    ("capabilities/maintenance.py", "JobExecutionCapabilities"): {"_subscribe", "_upload_finalize"},
    ("capabilities/cache.py", "MetadataCacheView"): {"_read", "_read_any", "_write"},
    ("integrations/capabilities.py", "LegacyModelAdapter"): {"_available", "_json", "_tools", "_stream", "_parse"},
    ("jobs/service.py", "BackgroundJobService"): {"_store"},
    ("jobs/store.py", "LifetimeJobStore"): {"_store"},
    ("jobs/legacy_bridge.py", "MonitorJobsBridgeMixin"): {"_background_job_store"},
    ("agents/contracts.py", "AgentToolRegistry"): {"_tools"},
}


def find_violations(path: Path, root: Path, source: str | None = None) -> list[str]:
    relative = path.relative_to(root).as_posix()
    backend_relative = relative.removeprefix("backend/ab_monitor/")
    try:
        tree = ast.parse(source if source is not None else path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"{relative}:{exc.lineno}: syntax error"]
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    values: dict[str, list[ast.AST]] = {}
    classes = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}

    def bind(target: ast.AST, value: ast.AST) -> None:
        if isinstance(target, ast.Name):
            values.setdefault(target.id, []).append(value)
        elif (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List))
              and len(target.elts) == len(value.elts)):
            for left, right in zip(target.elts, value.elts, strict=True):
                bind(left, right)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            values.setdefault(node.target.id, []).append(node.value)
        elif isinstance(node, ast.ImportFrom) and node.module in {"builtins", "operator", "importlib"}:
            for alias in node.names:
                values.setdefault(alias.asname or alias.name, []).append(ast.Name(id=alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            for alias in node.names:
                if alias.name == "modules":
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="__sys_modules"))
        elif isinstance(node, ast.ImportFrom) and node.module in CORE_MODULES:
            for alias in node.names:
                values.setdefault(alias.asname or alias.name, []).append(
                    ast.Attribute(value=ast.Name(id="__legacy_module"), attr=alias.name))
        elif isinstance(node, ast.ImportFrom):
            module = _FACADE_AST["import_from_name"](node, backend_relative)
            for alias in node.names:
                if f"{module}.{alias.name}" in CATALOG_READER_MODULES:
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="__catalog_reader_module"))
                elif module in CATALOG_READER_MODULES and alias.name == "SqliteAutoBangumiReadModel":
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="__catalog_reader_model"))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="sys"))
                elif alias.name in CORE_MODULES:
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="__legacy_module"))
                elif alias.name in CATALOG_READER_MODULES:
                    values.setdefault(alias.asname or alias.name, []).append(ast.Name(id="__catalog_reader_module"))

    def strings(node: ast.AST, seen: frozenset[str] = frozenset()) -> set[str | None]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name) and node.id not in seen:
            result: set[str | None] = set()
            for value in values.get(node.id, []):
                result |= strings(value, seen | {node.id})
            return result or {None}
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return {a + b if a is not None and b is not None else None
                    for a in strings(node.left, seen) for b in strings(node.right, seen)}
        if isinstance(node, ast.JoinedStr):
            parts = [""]
            for value in node.values:
                variants = strings(value.value if isinstance(value, ast.FormattedValue) else value, seen)
                parts = [a + b for a in parts for b in variants if b is not None]
            return set(parts) or {None}
        return {None}

    def names(node: ast.AST, seen: frozenset[str] = frozenset()) -> set[str]:
        if isinstance(node, ast.Attribute):
            return {node.attr}
        if isinstance(node, ast.Name):
            result = {node.id}
            if node.id not in seen:
                for value in values.get(node.id, []):
                    result |= names(value, seen | {node.id})
            return result
        return set()

    def runtime_receiver(node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in {"runtime", "jobs", "cache", "research"} or runtime_receiver(node.value)
        return isinstance(node, ast.Name) and bool(names(node) & {"runtime", "rt", "core", "monitor", "port"})

    def old_transcode_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"transcode_service", "transcode_playback"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_transcode_receiver(value, seen | {node.id}) for value in values[node.id])
        if backend_relative == "playback/transcode_store.py":
            return False
        return runtime_receiver(node) or legacy_receiver(node) or (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == "super") or (isinstance(node, ast.Name)
            and node.id == "self" and backend_relative == "integrations/legacy.py")

    def old_configuration_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "configuration_service":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_configuration_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node)

    def old_notification_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"follow_service", "notification_service"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_notification_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node)

    def old_catalog_snapshot_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "catalog_snapshot":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_catalog_snapshot_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_catalog_matching_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "catalog_matching":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_catalog_matching_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_catalog_build_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "catalog_builder":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_catalog_build_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_history_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "replacement_records":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_history_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_selection_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "subscription_selection":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_selection_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_browse_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "subscription_browse":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_browse_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_subscription_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "subscription_service":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_subscription_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_download_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "download_service":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_download_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_playback_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"playback_sources", "media_probe", "media_catalog"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_playback_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_font_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"font_catalog"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_font_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_embedded_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"embedded_media", "subtitles"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_embedded_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_upload_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"upload_installation", "upload_finalization", "upload_planning", "upload_execution", "upload_conflicts"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_upload_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_follow_queue_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr == "follow_queue":
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_follow_queue_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def old_catalog_seed_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute) and node.attr in {"catalog_seed", "ab_read_model"}:
            return False
        if isinstance(node, ast.Name) and node.id not in seen and values.get(node.id):
            return any(old_catalog_seed_receiver(value, seen | {node.id}) for value in values[node.id])
        return runtime_receiver(node) or legacy_monitor_class(node)

    def catalog_reader_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Name):
            if node.id in {"__catalog_reader_module", "__catalog_reader_model"}:
                return True
            if node.id not in seen:
                return any(catalog_reader_receiver(value, seen | {node.id})
                           for value in values.get(node.id, []))
        if isinstance(node, ast.Attribute):
            return node.attr in {"ab_read_model", "autobangumi_storage", "seeds"} or catalog_reader_receiver(node.value, seen)
        if isinstance(node, ast.Call):
            if names(node.func) & {"getattr"} and node.args:
                return catalog_reader_receiver(node.args[0], seen)
            if names(node.func) & {"import_module", "__import__"} and node.args:
                return bool(strings(node.args[0]) & CATALOG_READER_MODULES)
            return catalog_reader_receiver(node.func, seen)
        return False

    def legacy_receiver(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Name):
            if node.id in {"legacy", "legacy_core"}:
                return True
            if node.id not in seen:
                return any(legacy_receiver(value, seen | {node.id}) for value in values.get(node.id, []))
        if isinstance(node, ast.Attribute):
            return node.attr in {"legacy", "_legacy"}
        if isinstance(node, ast.Call):
            return "load_legacy_module" in names(node.func)
        return False

    def legacy_monitor_class(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "Monitor" and (
                legacy_receiver(node.value) or "__legacy_module" in names(node.value))
        if isinstance(node, ast.Call):
            if ("getattr" in names(node.func) and len(node.args) >= 2
                    and "Monitor" in strings(node.args[1])
                    and (legacy_receiver(node.args[0]) or "__legacy_module" in names(node.args[0]))):
                return True
            return legacy_monitor_class(node.func, seen)
        if isinstance(node, ast.Name) and node.id not in seen:
            visited = seen | {node.id}
            if any(legacy_monitor_class(value, visited) for value in values.get(node.id, [])):
                return True
            if node.id in classes:
                return any(legacy_monitor_class(base, visited) for base in classes[node.id].bases)
        return False

    def mikan_facade(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "mikan"
        if isinstance(node, ast.Name) and node.id not in seen:
            return any(mikan_facade(value, seen | {node.id}) for value in values.get(node.id, []))
        return False

    def module_registry(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "modules" and "sys" in names(node.value)
        if isinstance(node, ast.Name):
            if node.id == "__sys_modules":
                return True
            if node.id not in seen:
                return any(module_registry(value, seen | {node.id}) for value in values.get(node.id, []))
        return False

    def registry_get(node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "get" and module_registry(node.value)
        if isinstance(node, ast.Name) and node.id not in seen:
            return any(registry_get(value, seen | {node.id}) for value in values.get(node.id, []))
        return False

    def owners(node: ast.AST) -> tuple[list[str], str | None]:
        functions = []
        cls = None
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.append(node.name)
            elif isinstance(node, ast.ClassDef) and cls is None:
                cls = node.name
        return functions, cls

    def composition(node: ast.AST) -> bool:
        if backend_relative != "integrations/legacy.py":
            return False
        functions, cls = owners(node)
        if bool(set(functions) & ROOT_FUNCTIONS) or (bool(functions) and functions[0] in ROOT_METHODS.get(cls or "", set())):
            return True
        current = node
        while current in parents:
            current = parents[current]
            if isinstance(current, ast.ClassDef) and current.name == "LegacyRuntime":
                return "start_compatibility_server" in functions
        return False

    def allowed_private(node: ast.Attribute) -> bool:
        functions, cls = owners(node)
        if node.attr in OWNED_PRIVATE.get((backend_relative, cls or ""), set()):
            return isinstance(node.value, ast.Name) and node.value.id == "self"
        if backend_relative == "jobs/ports.py" and node.attr == "_service":
            # Exact per-method check is independently enforced by task G1.
            return isinstance(node.value, ast.Name) and node.value.id == "self" and bool(functions)
        return composition(node)

    def legacy_profile(node: ast.Attribute) -> bool:
        return (isinstance(node.value, ast.Attribute) and node.value.attr == "jobs") or (
            isinstance(node.value, ast.Call) and names(node.value.func) == {"resolve_job_capabilities"})

    violations = []
    def reject(node: ast.AST, message: str) -> None:
        violations.append(f"{relative}:{getattr(node, 'lineno', 1)}: {message}")

    # The legacy Bangumi facade must never be touched by modern code: metadata
    # rules live in the independent metadata domain. The only permitted access
    # is `monitor.bgm.service` in the runtime composition, which hands modern
    # callers the service itself (not a facade method). Alias assignments,
    # wrapper callbacks and passing the facade around are all rejected.
    facade_service_receivers = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "service"
        and isinstance(node.value, ast.Attribute) and node.value.attr == "bgm"
        and composition(node)
    }

    # The legacy Mikan facade keeps its HTML/search/calendar surface in the old
    # core (out of scope for the image-domain batch), but its IMAGE methods are
    # facades over ab_monitor.images. Modern code must never call them: only
    # `monitor.mikan.images` in the runtime composition hands callers the new
    # service. Outside the composition every other `.mikan` access (including
    # aliases and the old image method names) is rejected.
    mikan_images_receivers = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in {"images", "service", "request_gate", "opener"}
        and isinstance(node.value, ast.Attribute) and node.value.attr == "mikan"
        and composition(node)
    }

    for node in ast.walk(tree):
        if backend_relative in {
            "subscriptions/selection.py", "subscriptions/service.py",
            "downloads/history.py", "downloads/execution.py",
        } and (
            (isinstance(node, ast.ImportFrom) and any(alias.name == "safe_episode_int" for alias in node.names))
            or (isinstance(node, ast.Attribute) and node.attr == "safe_episode_int")
            or (isinstance(node, ast.Constant) and node.value == "safe_episode_int")
        ):
            reject(node, "resource identity cannot use display integer conversion")
        if isinstance(node, ast.ClassDef) and (node.name == "ModernMonitor" or any(
            legacy_monitor_class(base)
            for base in node.bases
        )):
            for member in module_execution_nodes(ast.Module(body=node.body, type_ignores=[])):
                if bound_names(member) & CATALOG_SNAPSHOT_BINDINGS:
                    reject(member, "catalog snapshot policy reintroduced in legacy subclass")
                if bound_names(member) & CATALOG_MATCHING_BINDINGS:
                    reject(member, "catalog matching policy reintroduced in legacy subclass")
                if bound_names(member) & CATALOG_SEED_BINDINGS:
                    reject(member, "catalog seed policy reintroduced in legacy subclass")
                if bound_names(member) & CATALOG_BUILD_METHODS:
                    reject(member, "catalog build policy reintroduced in legacy subclass")
                if bound_names(member) & REPLACEMENT_HISTORY_METHODS:
                    reject(member, "replacement history policy reintroduced in legacy subclass")
                if bound_names(member) & SUBSCRIPTION_SELECTION_METHODS:
                    reject(member, "subscription selection policy reintroduced in legacy subclass")
                if bound_names(member) & DOWNLOAD_EXECUTION_METHODS:
                    reject(member, "download execution policy reintroduced in legacy subclass")
                if bound_names(member) & UPLOAD_INSTALLATION_METHODS:
                    reject(member, "upload installation policy reintroduced in legacy subclass")
                if bound_names(member) & FONT_METHODS:
                    reject(member, "old font policy reintroduced in legacy subclass")
                if bound_names(member) & PLAYBACK_METHODS:
                    reject(member, "old playback policy reintroduced in legacy subclass")
                if bound_names(member) & EMBEDDED_METHODS:
                    reject(member, "old embedded policy reintroduced in legacy subclass")
                if bound_names(member) & UPLOAD_EXECUTION_METHODS:
                    reject(member, "old upload execution policy reintroduced in legacy subclass")
                if bound_names(member) & UPLOAD_PLANNING_METHODS:
                    reject(member, "old upload planning policy reintroduced in legacy subclass")
                if bound_names(member) & UPLOAD_FINALIZATION_METHODS:
                    reject(member, "upload finalization policy reintroduced in legacy subclass")
                if bound_names(member) & SUBSCRIPTION_EXECUTION_METHODS:
                    reject(member, "subscription workflow policy reintroduced in legacy subclass")
                if bound_names(member) & SUBSCRIPTION_BROWSE_METHODS:
                    reject(member, "subscription browse policy reintroduced in legacy subclass")
                if bound_names(member) & SMART_FOLLOW_METHODS:
                    reject(member, "smart follow queue policy reintroduced in legacy subclass")
                if bound_names(member) & CATALOG_MAPPING_METHODS:
                    reject(member, "catalog episode mapping policy reintroduced in legacy subclass")
        if isinstance(node, ast.Attribute):
            if node.attr in STORE_SYMBOLS and backend_relative not in {
                "integrations/legacy.py", "jobs/store.py", "jobs/service.py", "jobs/ports.py",
                "jobs/legacy_execution.py", "jobs/legacy_bridge.py", "repositories/state.py", "repositories/models.py",
            }:
                reject(node, "raw job storage/engine symbol")
            if node.attr == "jobs" and "job_execution" in names(node.value):
                reject(node, "execution adapter task engine escape")
            if node.attr == "bgm" and id(node) not in facade_service_receivers:
                reject(node, "legacy bangumi facade escape (metadata rules live in ab_monitor.metadata)")
            if node.attr == "mikan" and runtime_receiver(node.value) and id(node) not in mikan_images_receivers:
                reject(node, "legacy mikan facade escape (image rules live in ab_monitor.images)")
            if node.attr == "write_transcode_status" and old_transcode_receiver(node.value):
                reject(node, "legacy transcode write binding")
            if node.attr in TRANSCODE_READ_METHODS | TRANSCODE_READ_EXPORTS | TRANSCODE_LIFECYCLE_METHODS and old_transcode_receiver(node.value):
                reject(node, "legacy transcode read binding (transcode lifecycle)")
            if node.attr in TRANSCODE_RULE_EXPORTS and legacy_receiver(node.value):
                reject(node, "legacy transcode rule binding")
            if node.attr in SUBTITLE_RULE_EXPORTS and legacy_receiver(node.value) and relative != "tools/subtitle_rules_parity_capture.py":
                reject(node, "legacy subtitle rule binding")
            if node.attr in LEGACY_RULE_EXPORTS and legacy_receiver(node.value):
                reject(node, f"legacy pure rule binding {node.attr} (use ab_monitor.rules)")
            if node.attr in CATALOG_BUILD_METHODS and old_catalog_build_receiver(node.value) and relative != "tools/catalog_build_parity_capture.py":
                reject(node, "legacy catalog build binding")
            if node.attr in REPLACEMENT_HISTORY_METHODS and old_history_receiver(node.value) and relative != "tools/replacement_history_parity_capture.py":
                reject(node, "legacy replacement history binding")
            if relative != "tools/subscription_selection_parity_capture.py" and ((node.attr in SUBSCRIPTION_SELECTION_METHODS and old_selection_receiver(node.value)) or (node.attr in SUBSCRIPTION_SELECTION_EXPORTS and legacy_receiver(node.value))):
                reject(node, "legacy subscription selection binding")
            if relative != "tools/subscription_browse_parity_capture.py" and ((node.attr in SUBSCRIPTION_BROWSE_METHODS and old_browse_receiver(node.value)) or (node.attr in SUBSCRIPTION_BROWSE_EXPORTS and legacy_receiver(node.value))):
                reject(node, "legacy subscription browse binding")
            if relative != "tools/subscription_execution_parity_capture.py" and ((node.attr in SUBSCRIPTION_EXECUTION_METHODS and old_subscription_receiver(node.value)) or (node.attr in SUBSCRIPTION_EXECUTION_EXPORTS and legacy_receiver(node.value))):
                reject(node, "legacy subscription execution binding")
            if relative != "tools/download_execution_parity_capture.py" and ((node.attr in DOWNLOAD_EXECUTION_METHODS and old_download_receiver(node.value)) or (node.attr in DOWNLOAD_EXECUTION_EXPORTS and legacy_receiver(node.value))):
                reject(node, "legacy download execution binding")
            if relative != "tools/upload_installation_parity_capture.py" and ((node.attr in UPLOAD_INSTALLATION_METHODS and old_upload_receiver(node.value)) or (node.attr in UPLOAD_INSTALLATION_EXPORTS and legacy_receiver(node.value))):
                reject(node, "legacy upload installation binding")
            if relative != "tools/font_catalog_parity_capture.py" and ((node.attr in FONT_METHODS and old_font_receiver(node.value)) or (node.attr in FONT_EXPORTS and legacy_receiver(node.value))):
                reject(node, "old font binding")
            if relative != "tools/playback_sources_probe_parity_capture.py" and ((node.attr in PLAYBACK_METHODS and old_playback_receiver(node.value)) or (node.attr in PLAYBACK_EXPORTS and legacy_receiver(node.value))):
                reject(node, "old playback binding")
            if relative != "tools/embedded_media_parity_capture.py" and ((node.attr in EMBEDDED_METHODS and old_embedded_receiver(node.value)) or (node.attr in EMBEDDED_EXPORTS and legacy_receiver(node.value))):
                reject(node, "old embedded binding")
            if relative != "tools/upload_execution_parity_capture.py" and node.attr in UPLOAD_EXECUTION_METHODS and old_upload_receiver(node.value):
                reject(node, "old upload execution binding")
            if relative != "tools/upload_planning_parity_capture.py" and ((node.attr in UPLOAD_PLANNING_METHODS and old_upload_receiver(node.value)) or (node.attr in UPLOAD_PLANNING_EXPORTS and legacy_receiver(node.value))):
                reject(node, "old upload planning binding")
            if relative != "tools/upload_finalization_parity_capture.py" and node.attr in UPLOAD_FINALIZATION_METHODS and old_upload_receiver(node.value):
                reject(node, "legacy upload finalization binding")
            if node.attr in SMART_FOLLOW_METHODS and old_follow_queue_receiver(node.value) and relative != "tools/smart_follow_parity_capture.py":
                reject(node, "legacy smart follow queue binding")
            if node.attr in CATALOG_MAPPING_METHODS and old_catalog_matching_receiver(node.value) and relative != "tools/catalog_mapping_parity_capture.py":
                reject(node, "legacy catalog episode mapping binding")
            if node.attr in CATALOG_SNAPSHOT_BINDINGS and old_catalog_snapshot_receiver(node.value) and relative != "tools/catalog_snapshot_parity_capture.py":
                reject(node, "legacy catalog snapshot binding")
            if ((node.attr in CATALOG_MATCHING_METHODS and old_catalog_matching_receiver(node.value))
                    or (node.attr in CATALOG_MATCHING_EXPORTS and legacy_receiver(node.value))) and relative != "tools/catalog_matching_parity_capture.py":
                reject(node, "legacy catalog matching binding")
            if relative not in {"tools/catalog_seed_parity_capture.py", "tools/subscription_selection_parity_capture.py"} and (
                    (node.attr in CATALOG_SEED_METHODS and old_catalog_seed_receiver(node.value))
                    or node.attr in CATALOG_SEED_EXPORTS):
                reject(node, "legacy catalog seed/readonly binding")
            if node.attr == "_rows":
                _, cls = owners(node)
                owned = (backend_relative == "integrations/autobangumi_storage.py"
                         and cls == "SqliteAutoBangumiReadModel"
                         and isinstance(node.value, ast.Name) and node.value.id == "self")
                if not owned:
                    reject(node, "raw catalog query escape (use fixed read ports)")
            if node.attr in NOTIFICATION_METHODS and old_notification_receiver(node.value) and relative != "tools/notifications_parity_capture.py":
                reject(node, "legacy notification/follow binding")
            if node.attr in NOTIFICATION_EXPORTS and legacy_receiver(node.value):
                reject(node, "legacy notification/clock binding")
            if node.attr in EFFECTIVE_CONFIGURATION_METHODS and old_configuration_receiver(node.value) and relative != "tools/effective_configuration_parity_capture.py":
                reject(node, "legacy effective configuration binding")
            if node.attr in CONFIGURATION_EXPORTS and legacy_receiver(node.value):
                parent = parents.get(node)
                functions, _ = owners(node)
                exact_assignment = (backend_relative == "integrations/legacy.py" and functions == ["build_runtime"]
                                    and node.attr == "AppSettingsStore" and isinstance(parent, ast.Assign)
                                    and len(parent.targets) == 1 and parent.targets[0] is node
                                    and ast.unparse(parent.value) == "lambda _path: settings_store")
                if not exact_assignment:
                    reject(node, "legacy configuration binding (use independent domain)")
            if node.attr in IDENTITY_EXPORTS and legacy_receiver(node.value):
                reject(node, "legacy identity/persistence binding (use independent domain)")
            if node.attr in MODEL_EXPORTS and legacy_receiver(node.value):
                reject(node, "legacy model binding (use independent model provider)")
            if (node.attr in LEGACY_CATALOG_FACADE_METHODS
                    and mikan_facade(node.value)):
                reject(node, f"legacy mikan catalog facade method {node.attr} (use the ab_monitor.mikan service)")
            if (node.attr in LEGACY_IMAGE_FACADE_METHODS
                    and mikan_facade(node.value)):
                reject(node, f"legacy mikan image facade method {node.attr} (use the ab_monitor.images service)")
            if node.attr in RAW and not composition(node):
                reject(node, f"raw legacy object {node.attr}")
            elif node.attr == "legacy" and not legacy_profile(node) and not composition(node):
                reject(node, "raw legacy module")
            elif node.attr == "settings" and runtime_receiver(node.value) and not composition(node):
                reject(node, "raw legacy settings")
            elif node.attr in PRIVATE and not allowed_private(node):
                reject(node, f"private capability/reflection escape {node.attr}")
        elif isinstance(node, ast.Subscript) and module_registry(node.value):
            if strings(node.slice) & CORE_MODULES and not composition(node):
                reject(node, "legacy sys.modules escape")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            module = node.module or "" if isinstance(node, ast.ImportFrom) else ""
            imported = {alias.name for alias in node.names}
            for old in _FACADE_AST["imported_paths"](node, backend_relative) & _MODULE_MOVES.keys():
                reject(node, f"obsolete import {old}, use {_MODULE_MOVES[old]}")
            if (imported & CATALOG_SEED_EXPORTS and backend_relative not in {
                    "catalog/seeds.py", "integrations/autobangumi_storage.py"}):
                reject(node, "raw catalog seed reader import (use fixed read ports)")
            if any(name.endswith(("jobs.store", "jobs.service")) for name in imported | {module}) and backend_relative not in {
                "integrations/legacy.py", "jobs/__init__.py", "jobs/store.py", "jobs/service.py", "jobs/ports.py", "jobs/legacy_bridge.py", "jobs/legacy_execution.py",
            }:
                reject(node, "raw job implementation import")
            core = module in CORE_MODULES or bool(imported & CORE_MODULES)
            if core and not imported <= STANDALONE_IMPORTS.get(relative, set()):
                reject(node, "raw legacy import")
            if module.endswith("integrations.legacy") or (module == "legacy" and getattr(node, "level", 0)):
                permitted = {"build_runtime"}
                if relative == "tools/diagnose_ai_safe.py":
                    permitted.add("probe_ai_configuration")
                if relative in {"tools/eval_agent_e2e.py", "tools/eval_agent_persona.py"}:
                    permitted |= {"configured_model", "diagnostic_model_trace"}
                if not imported <= permitted:
                    reject(node, "raw legacy composition import")
            if (imported & STORE_SYMBOLS) - RUNTIME_JOB_IMPORTS.get(backend_relative, set()) and backend_relative not in {
                "integrations/legacy.py", "jobs/__init__.py", "jobs/store.py", "jobs/service.py",
                "jobs/ports.py", "jobs/legacy_bridge.py", "jobs/legacy_execution.py", "repositories/state.py", "repositories/models.py",
            }:
                reject(node, "raw job storage/engine import")
        elif isinstance(node, ast.Call):
            called = names(node.func)
            if registry_get(node.func) and node.args and strings(node.args[0]) & CORE_MODULES and not composition(node):
                reject(node, "legacy sys.modules escape")
            if called & {"attrgetter"}:
                consumer = parents.get(node)
                if (isinstance(consumer, ast.Call) and consumer.func is node and consumer.args
                        and old_catalog_build_receiver(consumer.args[0]) and any(
                            value == "build" for argument in node.args for value in strings(argument))):
                    reject(node, "reflected legacy catalog build binding")

            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (CATALOG_SEED_BINDINGS | {"_rows"}) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy catalog seed binding")
            if called & {"attrgetter"} and any(
                any(value is not None and "bgm" in value.split(".") for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy bangumi facade escape")
            if called & {"attrgetter"} and any(
                any(value is not None and "mikan" in value.split(".") for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy mikan facade escape")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & LEGACY_RULE_EXPORTS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy pure rule binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & CATALOG_MAPPING_METHODS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy catalog episode mapping binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & REPLACEMENT_HISTORY_METHODS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy replacement history binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (SUBSCRIPTION_SELECTION_METHODS | SUBSCRIPTION_SELECTION_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy subscription selection binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (SUBSCRIPTION_BROWSE_METHODS | SUBSCRIPTION_BROWSE_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy subscription browse binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (SUBSCRIPTION_EXECUTION_METHODS | SUBSCRIPTION_EXECUTION_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy subscription execution binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (DOWNLOAD_EXECUTION_METHODS | DOWNLOAD_EXECUTION_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy download execution binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (UPLOAD_INSTALLATION_METHODS | UPLOAD_INSTALLATION_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy upload installation binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (FONT_METHODS | FONT_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected old font binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (PLAYBACK_METHODS | PLAYBACK_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected old playback binding")
            if called & {"attrgetter"} and any(
                any(value is not None and "write_transcode_status" in value.split(".") for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected transcode write binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (TRANSCODE_READ_METHODS | TRANSCODE_READ_EXPORTS | TRANSCODE_LIFECYCLE_METHODS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected transcode read binding (transcode lifecycle)")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & TRANSCODE_RULE_EXPORTS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected transcode rule binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & SUBTITLE_RULE_EXPORTS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected subtitle rule binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (EMBEDDED_METHODS | EMBEDDED_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected old embedded binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & UPLOAD_EXECUTION_METHODS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected old upload execution binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (UPLOAD_PLANNING_METHODS | UPLOAD_PLANNING_EXPORTS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected old upload planning binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & UPLOAD_FINALIZATION_METHODS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy upload finalization binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & SMART_FOLLOW_METHODS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy smart follow queue binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & CATALOG_MATCHING_BINDINGS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy catalog matching binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & CATALOG_SNAPSHOT_BINDINGS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy catalog snapshot binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (NOTIFICATION_EXPORTS | NOTIFICATION_METHODS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy notification binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & IDENTITY_EXPORTS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy identity/persistence binding")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & (CONFIGURATION_EXPORTS | EFFECTIVE_CONFIGURATION_METHODS) for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy configuration binding")
            if called & {"attrgetter"} and any(None in strings(argument) for argument in node.args):
                # A dynamic getter can be saved or handed to another caller.
                # Require a statically reviewable path at construction so an
                # alias cannot hide access to a raw legacy capability later.
                reject(node, "dynamic legacy/private attribute escape")
            if called & {"attrgetter"} and any(
                any(value is not None and set(value.split(".")) & MODEL_EXPORTS for value in strings(argument))
                for argument in node.args
            ):
                reject(node, "reflected legacy model binding")
            if called & {"getattr", "setattr", "delattr"} and len(node.args) >= 2:
                attributes = strings(node.args[1])
                if "_rows" in attributes or (None in attributes and catalog_reader_receiver(node.args[0])):
                    reject(node, "reflected raw catalog query escape")
                if None in attributes and legacy_monitor_class(node.args[0]):
                    reject(node, "dynamic legacy Monitor class escape")
                if legacy_receiver(node.args[0]) and (None in attributes or attributes & LEGACY_RULE_EXPORTS):
                    reject(node, "reflected legacy pure rule binding")
                if old_configuration_receiver(node.args[0]) and attributes & EFFECTIVE_CONFIGURATION_METHODS:
                    reject(node, "reflected legacy effective configuration binding")
                if old_catalog_build_receiver(node.args[0]) and attributes & CATALOG_BUILD_METHODS:
                    reject(node, "reflected legacy catalog build binding")
                if old_history_receiver(node.args[0]) and attributes & REPLACEMENT_HISTORY_METHODS:
                    reject(node, "reflected legacy replacement history binding")
                if ((old_selection_receiver(node.args[0]) and attributes & SUBSCRIPTION_SELECTION_METHODS) or (legacy_receiver(node.args[0]) and attributes & SUBSCRIPTION_SELECTION_EXPORTS)):
                    reject(node, "reflected legacy subscription selection binding")
                if ((old_browse_receiver(node.args[0]) and attributes & SUBSCRIPTION_BROWSE_METHODS) or (legacy_receiver(node.args[0]) and attributes & SUBSCRIPTION_BROWSE_EXPORTS)):
                    reject(node, "reflected legacy subscription browse binding")
                if ((old_subscription_receiver(node.args[0]) and attributes & SUBSCRIPTION_EXECUTION_METHODS) or (legacy_receiver(node.args[0]) and attributes & SUBSCRIPTION_EXECUTION_EXPORTS)):
                    reject(node, "reflected legacy subscription execution binding")
                if ((old_download_receiver(node.args[0]) and attributes & DOWNLOAD_EXECUTION_METHODS) or (legacy_receiver(node.args[0]) and attributes & DOWNLOAD_EXECUTION_EXPORTS)):
                    reject(node, "reflected legacy download execution binding")
                if ((old_upload_receiver(node.args[0]) and attributes & UPLOAD_INSTALLATION_METHODS) or (legacy_receiver(node.args[0]) and attributes & UPLOAD_INSTALLATION_EXPORTS)):
                    reject(node, "reflected legacy upload installation binding")
                if ((old_font_receiver(node.args[0]) and attributes & FONT_METHODS) or (legacy_receiver(node.args[0]) and attributes & FONT_EXPORTS)):
                    reject(node, "reflected old font binding")
                if ((old_playback_receiver(node.args[0]) and attributes & PLAYBACK_METHODS) or (legacy_receiver(node.args[0]) and attributes & PLAYBACK_EXPORTS)):
                    reject(node, "reflected old playback binding")
                if old_transcode_receiver(node.args[0]) and "write_transcode_status" in attributes:
                    reject(node, "reflected legacy transcode write binding")
                if old_transcode_receiver(node.args[0]) and attributes & (TRANSCODE_READ_METHODS | TRANSCODE_READ_EXPORTS | TRANSCODE_LIFECYCLE_METHODS):
                    reject(node, "reflected legacy transcode read binding (transcode lifecycle)")
                if legacy_receiver(node.args[0]) and attributes & TRANSCODE_RULE_EXPORTS:
                    reject(node, "reflected legacy transcode rule binding")
                if legacy_receiver(node.args[0]) and attributes & SUBTITLE_RULE_EXPORTS:
                    reject(node, "reflected legacy subtitle rule binding")
                if ((old_embedded_receiver(node.args[0]) and attributes & EMBEDDED_METHODS) or (legacy_receiver(node.args[0]) and attributes & EMBEDDED_EXPORTS)):
                    reject(node, "reflected old embedded binding")
                if old_upload_receiver(node.args[0]) and attributes & UPLOAD_EXECUTION_METHODS:
                    reject(node, "reflected old upload execution binding")
                if ((old_upload_receiver(node.args[0]) and attributes & UPLOAD_PLANNING_METHODS) or (legacy_receiver(node.args[0]) and attributes & UPLOAD_PLANNING_EXPORTS)):
                    reject(node, "reflected old upload planning binding")
                if old_upload_receiver(node.args[0]) and attributes & UPLOAD_FINALIZATION_METHODS:
                    reject(node, "reflected legacy upload finalization binding")
                if old_follow_queue_receiver(node.args[0]) and attributes & SMART_FOLLOW_METHODS:
                    reject(node, "reflected legacy smart follow queue binding")
                if old_catalog_matching_receiver(node.args[0]) and attributes & CATALOG_MAPPING_METHODS:
                    reject(node, "reflected legacy catalog episode mapping binding")
                if ((old_catalog_matching_receiver(node.args[0]) and attributes & CATALOG_MATCHING_METHODS)
                        or (legacy_receiver(node.args[0]) and attributes & CATALOG_MATCHING_EXPORTS)):
                    reject(node, "reflected legacy catalog matching binding")
                if ((old_catalog_seed_receiver(node.args[0]) and attributes & CATALOG_SEED_METHODS)
                        or attributes & CATALOG_SEED_EXPORTS):
                    reject(node, "reflected legacy catalog seed/readonly binding")
                if old_catalog_snapshot_receiver(node.args[0]) and attributes & CATALOG_SNAPSHOT_BINDINGS:
                    reject(node, "reflected legacy catalog snapshot binding")
                if old_notification_receiver(node.args[0]) and attributes & NOTIFICATION_METHODS:
                    reject(node, "reflected legacy notification binding")
                if legacy_receiver(node.args[0]) and attributes & NOTIFICATION_EXPORTS:
                    reject(node, "reflected legacy notification/clock binding")
                if legacy_receiver(node.args[0]) and (None in attributes or attributes & CONFIGURATION_EXPORTS):
                    reject(node, "reflected legacy configuration binding")
                if legacy_receiver(node.args[0]) and (None in attributes or attributes & IDENTITY_EXPORTS):
                    reject(node, "reflected legacy identity/persistence binding")
                if legacy_receiver(node.args[0]) and (None in attributes or attributes & MODEL_EXPORTS):
                    reject(node, "reflected legacy model binding")
                if mikan_facade(node.args[0]) and (None in attributes or attributes & (LEGACY_IMAGE_FACADE_METHODS | LEGACY_CATALOG_FACADE_METHODS)):
                    reject(node, "reflected legacy mikan image method escape")
                if "bgm" in attributes or "mikan" in attributes or (None in attributes and runtime_receiver(node.args[0])):
                    reject(node, "dynamic legacy bangumi/mikan facade escape")
            if called & {"getattr", "setattr", "delattr"} and len(node.args) >= 2 and not composition(node):
                attributes = strings(node.args[1])
                if legacy_receiver(node.args[0]) and (None in attributes or attributes & LEGACY_RULE_EXPORTS):
                    reject(node, "reflected legacy pure rule binding")
                if "jobs" in attributes and "job_execution" in names(node.args[0]):
                    reject(node, "execution adapter task engine escape")
                forbidden = attributes & (RAW | PRIVATE | {"legacy", "settings", "bgm", "mikan"})
                functions, cls = owners(node)
                bridge_actor = (backend_relative == "jobs/legacy_bridge.py" and cls == "MonitorJobsBridgeMixin"
                                and functions == ["_actor"] and attributes == {"auth"}
                                and isinstance(node.args[0], ast.Name) and node.args[0].id == "self")
                if not bridge_actor and (forbidden or (None in attributes and runtime_receiver(node.args[0]))):
                    reject(node, "dynamic legacy/private attribute escape")
            if called & {"vars", "eval", "exec"} and node.args and (
                    runtime_receiver(node.args[0]) or legacy_receiver(node.args[0])
                    or catalog_reader_receiver(node.args[0])):
                reject(node, "runtime reflection escape")
            if called & {"import_module", "__import__"} and node.args:
                targets = strings(node.args[0])
                if targets & CORE_MODULES and not composition(node):
                    reject(node, "dynamic legacy import")
                for old in targets & _MODULE_MOVES.keys():
                    reject(node, f"obsolete import {old}, use {_MODULE_MOVES[old]}")
            namespace = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg in {"namespace", "section"}), None)
            if (called & {"get", "get_any", "set", "get_cache_entry", "get_cache_entries", "set_cache", "delete_cache_entry", "update_cache"}
                    and namespace is not None and "background_jobs" in strings(namespace)
                    and backend_relative not in {"jobs/store.py", "migrate.py"} and not composition(node)):
                reject(node, "job namespace bypass")
    if source is None:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or not any(isinstance(target, ast.Name) and target.id.lower().endswith("script") for target in node.targets):
                continue
            value = node.value
            if isinstance(value, ast.Call) and value.args and names(value.func) & {"dedent"}:
                value = value.args[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                embedded = value.value
            elif isinstance(value, ast.JoinedStr):
                embedded = "".join(str(part.value) if isinstance(part, ast.Constant) else "None" for part in value.values)
            else:
                continue
            import textwrap
            embedded = textwrap.dedent(embedded)
            # Templates may contain placeholders, but executable expressions
            # remain parseable. Do not treat arbitrary prose as source code.
            try:
                ast.parse(embedded)
            except SyntaxError:
                continue
            violations += [f"embedded script at {node.lineno}: {message}" for message in find_violations(path, root, embedded)]
    return violations


def plain_forwarder(node: ast.FunctionDef | ast.AsyncFunctionDef, expected: ast.FunctionDef,
                    receiver: str, method: bool = False) -> bool:
    # Annotations carry no forwarding policy. Defaults and parameter kinds do.
    for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs + expected.args.posonlyargs + expected.args.args + expected.args.kwonlyargs:
        arg.annotation = None
    parameters = [arg.arg for arg in expected.args.args][int(method):]
    keywords = [arg.arg for arg in expected.args.kwonlyargs]
    call = node.body[0].value if len(node.body) == 1 and isinstance(node.body[0], ast.Return) else None
    plain = (isinstance(node, ast.FunctionDef) and ast.dump(node.args) == ast.dump(expected.args)
             and not node.decorator_list and isinstance(call, ast.Call)
             and ast.unparse(call.func) == f"{receiver}.{node.name}"
             and len(call.keywords) == len(keywords)
             and all(keyword.arg == name and isinstance(keyword.value, ast.Name) and keyword.value.id == name
                     for keyword, name in zip(call.keywords, keywords, strict=True))
             and len(call.args) == len(parameters)
             and all(isinstance(arg, ast.Name) and arg.id == name
                     for arg, name in zip(call.args, parameters, strict=True)))
    return plain


def mikan_ownership_violations(root: Path) -> list[str]:
    """Compatibility exports forward plain inputs; they cannot own policies."""
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    helpers = {
        "compact_text": "value", "html_attr": "attrs, name",
        "mikan_absolute_url": "value", "mikan_relative_url": "path",
        "validate_mikan_id": "value", "mikan_search_queries": "query", "normalize_title": "value",
    }
    methods = {
        "localize_card": "self, item", "localize_detail": "self, payload",
        "_throttle": "self, priority=False", "_request_text": "self, url, priority=False",
        "calendar": "self, day=None, force_refresh=False, allow_stale=False",
        "parse_calendar": "self, raw", "search": "self, query, force_refresh=False",
        "search_calendar_fallback": "self, query",
        "detail": "self, mikan_id, force_refresh=False, refresh_bangumi=False, priority=False",
        "apply_subject_to_detail": "self, payload, subject",
        "hydrate_detail_bangumi_from_cache": "self, payload",
        "refresh_detail_bangumi": "self, payload, force_refresh=False",
        "prefetch_cards": "self, items, include_details=True, limit=None",
        "prefetch_calendar_assets": "self, day=None, include_details=True, detail_limit=None",
        "parse_bangumi_cards": "self, raw", "parse_detail": "self, raw, mikan_id, fetch_bangumi=True",
    }
    violations = []

    def check(node: ast.FunctionDef | ast.AsyncFunctionDef, signature: str, receiver: str, method: bool = False) -> None:
        expected = ast.parse(f"def expected({signature}): pass").body[0]
        assert isinstance(expected, ast.FunctionDef)
        if not plain_forwarder(node, expected, receiver, method):
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate Mikan rule owner {node.name}")

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
            check(node, helpers[node.name], "_mikan_parsing")
        if isinstance(node, ast.ClassDef) and node.name == "MikanClient":
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in methods:
                    check(member, methods[member.name], "self.service", method=True)
    return violations


def pure_rule_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    violations = []
    owners: dict[str, dict[str, ast.FunctionDef]] = {}
    for node in module_execution_nodes(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name not in PURE_RULE_OWNERS:
            if bound_names(node) & PURE_RULE_OWNERS.keys():
                violations.append(f"ab_bangumi_monitor.py:{getattr(node, 'lineno', 1)}: duplicate pure rule binding")
            continue
        domain = PURE_RULE_OWNERS[node.name]
        if domain not in owners:
            path = root / f"backend/ab_monitor/rules/{domain}.py"
            try:
                implementation = ast.parse(path.read_text(encoding="utf-8"))
                owners[domain] = {member.name: member for member in implementation.body if isinstance(member, ast.FunctionDef)}
            except (OSError, SyntaxError):
                owners[domain] = {}
        expected = owners[domain].get(node.name)
        if expected is None or not plain_forwarder(node, expected, f"_rules_{domain}"):
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate pure rule owner {node.name}")
    return violations


def qb_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    violations = []
    construction = ast.parse("def __init__(self, settings):\n    self.settings = settings\n    execution = _QbFacadeExecution()\n    super().__init__(configuration=settings, credentials=_QbProviderCredentials(settings), save_paths=_qb_provider_paths.QbPathAliases(settings, mount=bind_mount_alias, execution=execution), execution=execution)").body[0]
    path_facade = ast.parse("def qb_safe_save_path(settings, save_path):\n    return _qb_provider_paths.QbPathAliases(settings, mount=bind_mount_alias, execution=_QbFacadeExecution()).resolve(save_path)").body[0]
    assert isinstance(construction, ast.FunctionDef) and isinstance(path_facade, ast.FunctionDef)

    def exact_body(node: ast.FunctionDef | ast.AsyncFunctionDef, expected: ast.FunctionDef) -> bool:
        for arg in node.args.args:
            arg.annotation = None
        return (isinstance(node, ast.FunctionDef) and ast.dump(node.args) == ast.dump(expected.args)
                and not node.decorator_list and [ast.dump(item) for item in node.body] == [ast.dump(item) for item in expected.body])

    helpers = {"path_samefile": "left, right", "can_bind_mount": "", "bind_mount_alias": "host_target, alias_path"}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
            expected = ast.parse(f"def expected({helpers[node.name]}): pass").body[0]
            assert isinstance(expected, ast.FunctionDef)
            if not plain_forwarder(node, expected, "_qb_provider_paths"):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate qB path owner {node.name}")
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "qb_safe_save_path"
                and not exact_body(node, path_facade)):
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate qB save path owner")
        if isinstance(node, ast.ClassDef) and node.name == "QbClient":
            if len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_QbProviderClient":
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate qB provider owner")
            for member in node.body:
                if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                    continue
                if isinstance(member, ast.FunctionDef) and member.name == "__init__" and exact_body(member, construction):
                    continue
                violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate qB provider class body")
    return violations


def rss_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    expected = ast.parse('''def __init__(self, settings, cache):
    self.settings = settings
    super().__init__(configuration=settings, cache=cache, transport=build_purpose_opener(settings, "general"), purpose_transport=lambda purpose: build_purpose_opener(settings, purpose), execution=_RssFacadeExecution())
''').body[0]
    assert isinstance(expected, ast.FunctionDef)
    violations = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "RssClient":
            continue
        if len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_RssProviderClient":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate RSS provider owner")
        for member in node.body:
            if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                continue
            if isinstance(member, ast.FunctionDef) and member.name == "__init__":
                for arg in member.args.args:
                    arg.annotation = None
                if (not member.decorator_list and ast.dump(member.args) == ast.dump(expected.args)
                        and [ast.dump(item) for item in member.body] == [ast.dump(item) for item in expected.body]):
                    continue
            violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate RSS provider class body")
    return violations


def ab_provider_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    expected = ast.parse('''def __init__(self, settings):
    self.settings = settings
    super().__init__(configuration=settings, credentials=_ABProviderCredentials(settings), execution=_RssFacadeExecution())
''').body[0]
    assert isinstance(expected, ast.FunctionDef)
    # AB subscription reconciliation now belongs to the independent provider.
    remaining_domain_methods: set[str] = set()
    violations = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "AutoBangumiHTTPError":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate AB provider error owner")
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if (any(isinstance(target, ast.Name) and target.id == "AutoBangumiHTTPError"
                    for item in targets for target in ast.walk(item))
                    and not (isinstance(node, ast.Assign) and len(node.targets) == 1
                             and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Name)
                             and node.value.id == "_ABProviderHTTPError")):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate AB provider error alias")
        if not isinstance(node, ast.ClassDef) or node.name != "AutoBangumiClient":
            continue
        if len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_ABProviderClient":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate AB provider owner")
        for member in node.body:
            if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                continue
            if isinstance(member, ast.FunctionDef):
                if member.name in remaining_domain_methods:
                    continue
                if member.name == "__init__":
                    for arg in member.args.args:
                        arg.annotation = None
                    if (not member.decorator_list and ast.dump(member.args) == ast.dump(expected.args)
                            and [ast.dump(item) for item in member.body] == [ast.dump(item) for item in expected.body]):
                        continue
            violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate AB provider class body")
    return violations


def model_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    construction = ast.parse('''def __init__(self, settings, proxy=None, route_settings=None):
    routes = _ModelRoutesCallbacks(
        lambda base, enabled: proxy_for(route_settings, "ai_model", base, ai_proxy_enabled=enabled),
        lambda enabled: build_purpose_opener(route_settings, "ai_model", ai_proxy_enabled=enabled),
    ) if route_settings is not None else None
    super().__init__(settings, proxy=proxy, routes=routes, execution=_RssFacadeExecution(),
                     fallback_factory=lambda values: OpenAICompatClient(values, proxy=proxy, route_settings=route_settings))
''').body[0]
    assert isinstance(construction, ast.FunctionDef)
    aliases = {"_AI_MODEL_TRACE": "_model_trace.MODEL_TRACE", "DEFAULT_AI_BASE_URL": "_PROVIDER_AI_BASE_URL",
               "DEFAULT_AI_MODEL": "_PROVIDER_AI_MODEL"}
    helpers = {"_record_model_trace": 'def _record_model_trace(model):\n    _model_trace.record_model_trace(model)',
               "current_model_trace": 'def current_model_trace():\n    return _model_trace.current_model_trace()'}

    def exact_function(node: ast.AST, expected: ast.FunctionDef) -> bool:
        if not isinstance(node, ast.FunctionDef):
            return False
        for arg in node.args.args:
            arg.annotation = None
        return (not node.decorator_list and ast.dump(node.args) == ast.dump(expected.args)
                and [ast.dump(item) for item in node.body] == [ast.dump(item) for item in expected.body])

    violations = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in helpers:
            expected = ast.parse(helpers[node.name]).body[0]
            assert isinstance(expected, ast.FunctionDef)
            if not exact_function(node, expected):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate model trace owner")
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(item, ast.Name) and item.id in MODEL_EXPORTS - {"_AI_MODEL_TRACE"}
                   for target in targets for item in ast.walk(target)):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate model callable export")
            for alias, value in aliases.items():
                if (any(isinstance(item, ast.Name) and item.id == alias for target in targets for item in ast.walk(target))
                        and not (isinstance(node, ast.Assign) and len(targets) == 1 and isinstance(targets[0], ast.Name)
                                 and node.value is not None and ast.unparse(node.value) == value)):
                    violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate model export {alias}")
        if isinstance(node, ast.ClassDef) and node.name == "OpenAICompatClient":
            if len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_ModelProviderClient":
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate model provider owner")
            for member in node.body:
                if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                    continue
                if isinstance(member, ast.FunctionDef) and member.name == "__init__" and exact_function(member, construction):
                    continue
                violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate model provider class body")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "OpenAICompatClient":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate model constructor export")
    return violations


def identity_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    expected = ast.parse('''def __init__(self, path):
    super().__init__(path, clock=_IdentityClockCallbacks(time.time, now_iso, today))
''').body[0]
    assert isinstance(expected, ast.FunctionDef)
    aliases = {name: "_identity_policy." + name for name in
               {"PERMISSION_GROUPS", "PERMISSION_TREE", "_TREE_LEAVES", "ALL_PERMISSIONS", "DEFAULT_USER_PERMISSIONS"}}
    helpers = {"_tree_leaves": ("nodes", "_identity_policy"),
               "unique_temp_path": ("path, suffix='.tmp'", "_durable_files"),
               "fsync_directory": ("path", "_durable_files"), "fsync_file": ("path", "_durable_files"),
               "atomic_write_json": ("path, value, mode=None", "_durable_files")}
    violations = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in aliases:
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity export {node.name}")
        if isinstance(node, ast.ClassDef) and node.name in helpers:
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity/persistence helper {node.name}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
            args, namespace = helpers[node.name]
            helper = ast.parse(f"def expected({args}): pass").body[0]
            assert isinstance(helper, ast.FunctionDef)
            if not plain_forwarder(node, helper, namespace):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity/persistence helper {node.name}")
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound = {part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name)}
            for name in bound & (aliases.keys() | helpers.keys() | {"AuthStore"}):
                if not (name in aliases and isinstance(node, ast.Assign) and len(targets) == 1
                        and isinstance(targets[0], ast.Name) and ast.unparse(node.value) == aliases[name]):
                    violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity export {name}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "AuthStore":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity constructor export")
        if isinstance(node, ast.ClassDef) and node.name == "AuthStore":
            if len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_IdentityAuthStore":
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate identity service owner")
            for member in node.body:
                if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                    continue
                if isinstance(member, ast.FunctionDef) and member.name == "__init__":
                    for arg in member.args.args:
                        arg.annotation = None
                    if (not member.decorator_list and ast.dump(member.args) == ast.dump(expected.args)
                            and [ast.dump(item) for item in member.body] == [ast.dump(item) for item in expected.body]):
                        continue
                violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate identity service class body")
    return violations


def configuration_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    expected = ast.parse("def __init__(self, path):\n    super().__init__(path)\n").body[0]
    assert isinstance(expected, ast.FunctionDef)
    constants = {name: "_configuration_defaults." + name for name in
                 {"DEFAULT_FOLLOW_REQUIREMENTS", "PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS",
                  "LEGACY_DEFAULT_FOLLOW_REQUIREMENTS", "DEFAULT_RESOURCE_SITES_LEGACY", "OPENSUBTITLES_API_BASE"}}
    constants["Settings"] = "_configuration_environment.Settings"
    helpers = {"qb_url_from_ab_downloader": "downloader, fallback", "ab_downloader_from_qb_url": "qb_url, current=None", "limited_settings_payload": "payload", "env_int": "name, default, min_value=None, max_value=None",
               "env_float": "name, default, min_value=None, max_value=None", "build_test_ai_settings": "current, payload", "_openlist_admin_password_file": "settings_path", "write_openlist_admin_password": "settings_path, value",
               "read_openlist_admin_password": "settings_path", "delete_openlist_admin_password": "settings_path",
               "migrate_openlist_admin_password": "data, settings_path"}
    violations = []
    for node in module_execution_nodes(tree):
        rebound: set[str] = set()
        targets: list[ast.AST] = []
        if isinstance(node, (ast.For, ast.AsyncFor, ast.AugAssign, ast.NamedExpr)):
            targets = [node.target]
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            targets = [item.optional_vars for item in node.items if item.optional_vars is not None]
        elif isinstance(node, ast.Delete):
            targets = list(node.targets)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            rebound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            rebound.add(node.rest)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            rebound.update(alias.asname or (alias.name if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0])
                           for alias in node.names)
        rebound.update(part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name))
        for name in rebound & (constants.keys() | helpers.keys() | {"AppSettingsStore"}):
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration binding {name}")
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in constants:
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration export {node.name}")
        if isinstance(node, ast.ClassDef) and node.name in helpers:
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration helper {node.name}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
            helper = ast.parse(f"def expected({helpers[node.name]}): pass").body[0]
            assert isinstance(helper, ast.FunctionDef)
            receiver = ("_configuration_environment" if node.name in {"env_int", "env_float"}
                        else "_configuration_effective" if node.name in {"qb_url_from_ab_downloader", "ab_downloader_from_qb_url", "limited_settings_payload"}
                        else "_configuration_service" if node.name == "build_test_ai_settings"
                        else "_configuration_secrets")
            if not plain_forwarder(node, helper, receiver):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration helper {node.name}")
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound = {part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name)}
            for name in bound & (constants.keys() | helpers.keys() | {"AppSettingsStore"}):
                if not (name in constants and isinstance(node, ast.Assign) and len(targets) == 1
                        and isinstance(targets[0], ast.Name) and ast.unparse(node.value) == constants[name]):
                    violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration export {name}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "AppSettingsStore":
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration constructor")
        if isinstance(node, ast.ClassDef) and node.name == "Monitor":
            for member in node.body:
                for part in module_execution_nodes(ast.Module(body=[member], type_ignores=[])):
                    if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in EFFECTIVE_CONFIGURATION_METHODS:
                        signature = "self, payload" if part.name in {"update_app_settings_payload", "test_ai_settings_payload"} else "self"
                        expected_method = ast.parse(f"def {part.name}({signature}): pass").body[0]
                        assert isinstance(expected_method, ast.FunctionDef)
                        copied = ast.parse(ast.unparse(part)).body[0]
                        assert isinstance(copied, (ast.FunctionDef, ast.AsyncFunctionDef))
                        if part.name == "_settings_payload":
                            copied.name = "runtime_payload"
                        if not plain_forwarder(copied, expected_method, "self.configuration_service", method=True):
                            violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate effective configuration owner {part.name}")
                    else:
                        rebound: set[str] = set()
                        targets: list[ast.AST] = []
                        if isinstance(part, ast.Assign):
                            targets = part.targets
                        elif isinstance(part, (ast.AnnAssign, ast.For, ast.AsyncFor, ast.AugAssign, ast.NamedExpr)):
                            targets = [part.target]
                        elif isinstance(part, (ast.With, ast.AsyncWith)):
                            targets = [item.optional_vars for item in part.items if item.optional_vars is not None]
                        elif isinstance(part, ast.Delete):
                            targets = list(part.targets)
                        elif isinstance(part, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and part.name:
                            rebound.add(part.name)
                        elif isinstance(part, ast.MatchMapping) and part.rest:
                            rebound.add(part.rest)
                        elif isinstance(part, (ast.Import, ast.ImportFrom)):
                            rebound.update(alias.asname or (alias.name if isinstance(part, ast.ImportFrom) else alias.name.split(".")[0]) for alias in part.names)
                        elif isinstance(part, ast.ClassDef):
                            rebound.add(part.name)
                        rebound.update(value.id for target in targets for value in ast.walk(target) if isinstance(value, ast.Name))
                        if rebound & EFFECTIVE_CONFIGURATION_METHODS:
                            violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate effective configuration binding")
        if isinstance(node, ast.ClassDef) and node.name == "AppSettingsStore":
            if (len(node.bases) != 1 or ast.unparse(node.bases[0]) != "_ConfigurationStore"
                    or node.decorator_list or node.keywords):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate configuration owner")
            for member in node.body:
                if isinstance(member, ast.Expr) and isinstance(member.value, ast.Constant) and isinstance(member.value.value, str):
                    continue
                if isinstance(member, ast.FunctionDef) and member.name == "__init__":
                    for arg in member.args.args:
                        arg.annotation = None
                    if (not member.decorator_list and ast.dump(member.args) == ast.dump(expected.args)
                            and [ast.dump(item) for item in member.body] == [ast.dump(item) for item in expected.body]):
                        continue
                violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate configuration class body")
    return violations


def notification_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    helpers = {
        "rss_follow_key": ("url", "_notification_rules"),
        "user_follow_identity_keys": ("item", "_notification_rules"),
        "user_follow_card_keys": ("item", "_notification_rules"),
        "now_iso": ("", "_persistence_clock"),
        "parse_iso_timestamp": ("value", "_persistence_clock"),
    }
    methods = {
        "_user_follow_id": ("self, user", "_notification_rules"),
        "_user_follow_store": ("self, user", "self.follow_service"),
        "_user_follow_keys": ("self, user", "self.follow_service"),
        "annotate_user_follows": ("self, payload, user", "self.follow_service"),
        "_set_user_follow_keys": ("self, user, keys, record, *, overwrite=True", "self.follow_service"),
        "_remove_user_follow_keys": ("self, user, keys", "self.follow_service"),
        "record_user_mikan_follow": ("self, user, mikan_id, title='', *, source_job_id=None, overwrite=True", "self.follow_service"),
        "remove_user_mikan_follow_if_job": ("self, user, mikan_id, job_id", "self.follow_service"),
        "user_follow_payload": ("self, payload, user", "self.follow_service"),
        "episode_release_signature": ("self, episode_statuses", "_notification_rules"),
        "sweep_episode_release_notifications": ("self, payload", "self.notification_service"),
        "_append_episode_release_entries": ("self, follower_ids, item, episodes", "self.notification_service"),
        "notifications_payload": ("self, user", "self.notification_service"),
        "mark_notifications_read": ("self, payload, user", "self.notification_service"),
    }
    violations = []

    def check(part: ast.AST, definitions: dict[str, tuple[str, str]], method: bool,
              constants: frozenset[str] = frozenset()) -> None:
        if isinstance(part, ast.Assign) and len(part.targets) == 1 and isinstance(part.targets[0], ast.Name):
            target = part.targets[0].id
            if target in constants and ast.unparse(part.value) == f'_NotificationService.{target}':
                return
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in constants:
            violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate notification constant")
            return
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in definitions:
            signature, receiver = definitions[part.name]
            expected = ast.parse(f"def {part.name}({signature}): pass").body[0]
            assert isinstance(expected, ast.FunctionDef)
            copied = ast.parse(ast.unparse(part)).body[0]
            assert isinstance(copied, (ast.FunctionDef, ast.AsyncFunctionDef))
            if part.name == "_user_follow_id":
                copied.name = "user_follow_id"
            if not plain_forwarder(copied, expected, receiver, method=method):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate notification owner {part.name}")
            return
        rebound: set[str] = set()
        targets: list[ast.AST] = []
        if isinstance(part, ast.Assign):
            targets = part.targets
        elif isinstance(part, (ast.AnnAssign, ast.For, ast.AsyncFor, ast.AugAssign, ast.NamedExpr)):
            targets = [part.target]
        elif isinstance(part, (ast.With, ast.AsyncWith)):
            targets = [item.optional_vars for item in part.items if item.optional_vars is not None]
        elif isinstance(part, ast.Delete):
            targets = list(part.targets)
        elif isinstance(part, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and part.name:
            rebound.add(part.name)
        elif isinstance(part, ast.MatchMapping) and part.rest:
            rebound.add(part.rest)
        elif isinstance(part, (ast.Import, ast.ImportFrom)):
            rebound.update(alias.asname or (alias.name if isinstance(part, ast.ImportFrom) else alias.name.split('.')[0]) for alias in part.names)
        elif isinstance(part, ast.ClassDef):
            rebound.add(part.name)
        rebound.update(value.id for target in targets for value in ast.walk(target) if isinstance(value, ast.Name))
        if rebound & (definitions.keys() | constants):
            violations.append(f"ab_bangumi_monitor.py:{getattr(part, 'lineno', 1)}: duplicate notification binding")

    for part in module_execution_nodes(tree):
        check(part, helpers, False)
        if isinstance(part, ast.ClassDef) and part.name == 'Monitor':
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                check(member, methods, True, frozenset({'EPISODE_RELEASE_FEED_LIMIT', 'EPISODE_RELEASE_FEED_TTL_SECONDS'}))
    return violations


def catalog_snapshot_ownership_violations(root: Path) -> list[str]:
    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    signatures = {
        "_empty_status": "self", "_load_status_cache": "self",
        "_save_status_cache": "self, payload, ts", "start_background_refresh": "self, force_refresh=False",
        "_refresh_worker": "self, force_refresh", "try_adopt_persisted_status": "self",
        "status_snapshot": "self, refresh_now=False, force_refresh=False", "status_item_by_id": "self, bangumi_id",
    }
    violations = []
    for part in module_execution_nodes(tree):
        if not isinstance(part, ast.ClassDef) or part.name != 'Monitor':
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if member.name in signatures:
                    expected = ast.parse(f"def {member.name}({signatures[member.name]}): pass").body[0]
                    assert isinstance(expected, ast.FunctionDef)
                    if not plain_forwarder(member, expected, "self.catalog_snapshot", method=True):
                        violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog snapshot owner")
                elif member.name in CATALOG_SNAPSHOT_STATE:
                    name = member.name
                    candidates = ast.parse(f"class Placeholder:\n    @property\n    def {name}(self):\n        return self.catalog_snapshot.{name}\n    @{name}.setter\n    def {name}(self, value):\n        self.catalog_snapshot.{name} = value\n").body[0]
                    assert isinstance(candidates, ast.ClassDef)
                    copied = ast.parse(ast.unparse(member)).body[0]
                    assert isinstance(copied, (ast.FunctionDef, ast.AsyncFunctionDef))
                    copied.returns = None
                    for arg in copied.args.posonlyargs + copied.args.args + copied.args.kwonlyargs:
                        arg.annotation = None
                    if not any(ast.dump(copied) == ast.dump(candidate) for candidate in candidates.body):
                        violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog snapshot state owner")
                elif member.name == "_enriched_snapshot":
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog enrichment owner")
                continue
            bound = bound_names(member)
            if bound & CATALOG_SNAPSHOT_BINDINGS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate catalog snapshot binding")
    return violations


def catalog_matching_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    violations = []
    signature = ast.parse("def score_subject(candidate, ab, query): pass").body[0]
    method_signature = ast.parse("def choose_subject(self, ab, overrides, force_refresh): pass").body[0]
    assert isinstance(signature, ast.FunctionDef) and isinstance(method_signature, ast.FunctionDef)
    for part in module_execution_nodes(tree):
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in CATALOG_MATCHING_EXPORTS:
            if not plain_forwarder(part, signature, "_catalog_matching"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate catalog matching score owner")
        elif bound_names(part) & CATALOG_MATCHING_EXPORTS:
            violations.append(f"ab_bangumi_monitor.py:{getattr(part, 'lineno', 1)}: duplicate catalog matching score binding")
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in CATALOG_MATCHING_METHODS:
                if not plain_forwarder(member, method_signature, "self.catalog_matching", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog matching owner")
            elif bound_names(member) & CATALOG_MATCHING_BINDINGS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate catalog matching binding")
    return violations


def catalog_seed_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: syntax error"]
    helpers = {"sqlite_rows": ("db_path, query, params=()", "_ab_read_model"),
               "load_overrides": ("path", "_catalog_seeds")}
    violations = []
    method_signature = ast.parse("def load_ab(self): pass").body[0]
    assert isinstance(method_signature, ast.FunctionDef)
    for part in module_execution_nodes(tree):
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in helpers:
            signature, receiver = helpers[part.name]
            expected = ast.parse(f"def {part.name}({signature}): pass").body[0]
            assert isinstance(expected, ast.FunctionDef)
            if not plain_forwarder(part, expected, receiver):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate catalog seed reader owner")
        elif bound_names(part) & CATALOG_SEED_EXPORTS:
            violations.append(f"ab_bangumi_monitor.py:{getattr(part, 'lineno', 1)}: duplicate catalog seed reader binding")
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in CATALOG_SEED_METHODS:
                if not plain_forwarder(member, method_signature, "self.catalog_seed", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog seed owner")
            elif bound_names(member) & CATALOG_SEED_BINDINGS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate catalog seed binding")
    return violations


def catalog_projection_ownership_violations(root: Path) -> list[str]:
    import copy

    source = root / "ab_bangumi_monitor.py"
    if not source.is_file():
        return []
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
        if not any(bound_names(part) & (CATALOG_PROJECTION_EXPORTS | PROJECTION_CONSTANT_OWNERS.keys()) for part in module_execution_nodes(tree)):
            return []
        implementation = ast.parse((root / "backend/ab_monitor/catalog/projection.py").read_text(encoding="utf-8"))
        owners = {part.name: part for part in implementation.body if isinstance(part, ast.FunctionDef)}
    except (OSError, SyntaxError):
        return ["catalog projection owner missing or invalid"]
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in CATALOG_PROJECTION_EXPORTS:
            candidate = copy.deepcopy(part)
            expected = copy.deepcopy(owners.get(part.name))
            clock_valid = True
            if part.name in PROJECTION_CLOCK_EXPORTS:
                clock_valid = False
                call = candidate.body[0].value if len(candidate.body) == 1 and isinstance(candidate.body[0], ast.Return) else None
                if isinstance(call, ast.Call):
                    clocks = [keyword for keyword in call.keywords if keyword.arg == "today_fn"]
                    clock_valid = len(clocks) == 1 and isinstance(clocks[0].value, ast.Name) and clocks[0].value.id == "today"
                    call.keywords = [keyword for keyword in call.keywords if keyword.arg != "today_fn"]
                if expected is not None:
                    keep = [(arg, default) for arg, default in zip(expected.args.kwonlyargs, expected.args.kw_defaults, strict=True) if arg.arg != "today_fn"]
                    expected.args.kwonlyargs = [arg for arg, _ in keep]
                    expected.args.kw_defaults = [default for _, default in keep]
            if expected is None or not clock_valid or not plain_forwarder(candidate, expected, "_catalog_projection"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate catalog projection owner")
        elif bound_names(part) & CATALOG_PROJECTION_EXPORTS:
            violations.append(f"ab_bangumi_monitor.py:{getattr(part, 'lineno', 1)}: duplicate catalog projection binding")
        constant_names = bound_names(part) & PROJECTION_CONSTANT_OWNERS.keys()
        for name in constant_names:
            value = part.value if isinstance(part, (ast.Assign, ast.AnnAssign)) else None
            canonical = isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == PROJECTION_CONSTANT_OWNERS[name] and value.attr == name
            if not canonical:
                violations.append(f"ab_bangumi_monitor.py:{getattr(part, 'lineno', 1)}: duplicate projection constant {name}")
    return violations


def catalog_mapping_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["catalog mapping facade syntax invalid"]
    signature = ast.parse("def resolve_low_confidence_episode_mappings(self, local, main_episodes, special_episodes, subject): pass").body[0]
    assert isinstance(signature, ast.FunctionDef)
    violations = []
    for part in module_execution_nodes(tree):
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in CATALOG_MAPPING_METHODS:
                if not plain_forwarder(member, signature, "self.episode_mapping", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog episode mapping owner")
            elif bound_names(member) & CATALOG_MAPPING_METHODS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate catalog episode mapping binding")
    return violations


def catalog_build_ownership_violations(root: Path) -> list[str]:
    return _CATALOG_CHECKS["check_catalog_build_ownership"](root, bound_names, module_execution_nodes, plain_forwarder)


def replacement_history_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["replacement history facade syntax invalid"]
    parameters = {
        "replacement_history": "bangumi_id",
        "record_replacement_history": "ab, group, submitted",
        "replacement_history_sources": "ab",
        "subtitle_info_for": "ab",
    }
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            if any(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                   and target.value.id == "Monitor" and target.attr in REPLACEMENT_HISTORY_METHODS for target in targets):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate external replacement history binding")
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in parameters:
                signature = ast.parse(f"def {member.name}(self, {parameters[member.name]}): pass").body[0]
                assert isinstance(signature, ast.FunctionDef)
                if not plain_forwarder(member, signature, "self.replacement_records", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate replacement history owner")
            elif bound_names(member) & REPLACEMENT_HISTORY_METHODS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate replacement history binding")
    return violations


def smart_follow_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["smart follow queue facade syntax invalid"]
    parameters = {'smart_follow_queue': '', 'save_smart_follow_queue': 'queue', 'public_smart_follow_queue': '', 'add_smart_follow_wait': 'detail, requirements, filters, message', 'process_smart_follow_queue': 'limit=2', 'waiting_follow_response': 'detail, requirements, filters, candidates, dry_run, reason, parse_errors=None, queue_if_waiting=True'}
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            if any(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                   and target.value.id == "Monitor" and target.attr in SMART_FOLLOW_METHODS for target in targets):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate external smart follow queue binding")
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in parameters:
                signature = ast.parse(f"def {member.name}(self, {parameters[member.name]}): pass").body[0]
                assert isinstance(signature, ast.FunctionDef)
                if not plain_forwarder(member, signature, "self.follow_queue", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate smart follow queue owner")
            elif bound_names(member) & SMART_FOLLOW_METHODS:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate smart follow queue binding")
    return violations


def subscription_selection_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["subscription selection facade syntax invalid"]
    signatures = {
        "filters_from_requirements": "def filters_from_requirements(requirements: str, filters: list[str]):\n    pass",
        "initial_episode_sources": "def initial_episode_sources(items: list[dict[str, Any]], requirements: str, filters: list[str] | None=None, limit: int=INITIAL_FOLLOW_DOWNLOAD_LIMIT):\n    pass",
        "auto_variant_filters_for_selected_sources": "def auto_variant_filters_for_selected_sources(items: list[dict[str, Any]], selected_sources: list[dict[str, Any]]):\n    pass",
        "follow_requirements_default": "def follow_requirements_default(self):\n    pass",
        "default_rss_filters": "def default_rss_filters(self):\n    pass",
        "existing_rss_by_url": "def existing_rss_by_url(self):\n    pass",
        "existing_mikan_subscriptions": "def existing_mikan_subscriptions(self, mikan_id: int):\n    pass",
        "score_group_items": "def score_group_items(self, group: dict[str, Any], items: list[dict[str, Any]], requirements: str, filters: list[str] | None=None, target_episode: int | None=None, error: str | None=None):\n    pass",
        "group_quality_candidates": "def group_quality_candidates(self, detail: dict[str, Any], groups: list[dict[str, Any]], requirements: str, filters: list[str] | None=None):\n    pass",
        "ai_choose_follow_group": "def ai_choose_follow_group(self, detail: dict[str, Any], candidates: list[dict[str, Any]], requirements: str):\n    pass",
        "initial_sources_for_group": "def initial_sources_for_group(self, group: dict[str, Any], requirements: str, filters: list[str], force_refresh: bool=False):\n    pass",
        "initial_sources_across_candidates": "def initial_sources_across_candidates(self, candidates: list[dict[str, Any]], requirements: str, filters: list[str], *, preferred_group_id: int, limit: int=INITIAL_FOLLOW_DOWNLOAD_LIMIT):\n    pass",
    }
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                if (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and member.name in SUBSCRIPTION_SELECTION_METHODS
                ):
                    signature = ast.parse(signatures[member.name]).body[0]
                    assert isinstance(signature, ast.FunctionDef)
                    if not plain_forwarder(member, signature, "self.subscription_selection", method=True):
                        violations.append(
                            f"ab_bangumi_monitor.py:{member.lineno}: duplicate subscription selection owner"
                        )
                elif bound_names(member) & SUBSCRIPTION_SELECTION_METHODS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate subscription selection binding"
                    )
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in SUBSCRIPTION_SELECTION_EXPORTS:
            signature = ast.parse(signatures[part.name]).body[0]
            assert isinstance(signature, ast.FunctionDef)
            if not plain_forwarder(part, signature, "_follow_selection"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription selection helper")
        elif isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "Monitor"
                    and target.attr in SUBSCRIPTION_SELECTION_METHODS
                ):
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external subscription selection binding")
                if isinstance(target, ast.Name) and target.id in SUBSCRIPTION_SELECTION_EXPORTS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription selection helper binding"
                    )
                if (
                    isinstance(target, ast.Name)
                    and target.id in {"DEFAULT_AI_FOLLOW_GROUP_PROMPT", "INITIAL_FOLLOW_DOWNLOAD_LIMIT"}
                    and ast.unparse(part.value) != f"_follow_selection.{target.id}"
                ):
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription selection constant")
    return violations
def subscription_browse_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["subscription browse facade syntax invalid"]
    signatures = {'start_mikan_prefetch': 'def start_mikan_prefetch(self):\n    pass', 'start_mikan_asset_prefetch': 'def start_mikan_asset_prefetch(self, day: str | None=None, include_details: bool=True, detail_limit: int | None=None):\n    pass', 'start_mikan_items_prefetch': 'def start_mikan_items_prefetch(self, items: list[dict[str, Any]], include_details: bool=True):\n    pass', 'mikan_calendar_payload': 'def mikan_calendar_payload(self, day: str | None=None, force_refresh: bool=False):\n    pass', 'enrich_mikan_cards': 'def enrich_mikan_cards(self, cards: list[dict[str, Any]], limit: int=8, network: bool=True):\n    pass', 'mikan_search_payload': 'def mikan_search_payload(self, query: str, force_refresh: bool=False):\n    pass', 'mikan_detail_payload': 'def mikan_detail_payload(self, mikan_id: int, subgroup_id: int | None=None, force_refresh: bool=False):\n    pass', 'refresh_mikan_payload': 'def refresh_mikan_payload(self):\n    pass', 'validate_subgroup_id': 'def validate_subgroup_id(value: Any):\n    pass'}
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                if (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and member.name in SUBSCRIPTION_BROWSE_METHODS
                ):
                    signature = ast.parse(signatures[member.name]).body[0]
                    assert isinstance(signature, ast.FunctionDef)
                    if not plain_forwarder(member, signature, "self.subscription_browse", method=True):
                        violations.append(
                            f"ab_bangumi_monitor.py:{member.lineno}: duplicate subscription browse owner"
                        )
                elif bound_names(member) & SUBSCRIPTION_BROWSE_METHODS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate subscription browse binding"
                    )
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in SUBSCRIPTION_BROWSE_EXPORTS:
            signature = ast.parse(signatures[part.name]).body[0]
            assert isinstance(signature, ast.FunctionDef)
            if not plain_forwarder(part, signature, "_follow_browse"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription browse helper")
        elif isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "Monitor"
                    and target.attr in SUBSCRIPTION_BROWSE_METHODS
                ):
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external subscription browse binding")
                if isinstance(target, ast.Name) and target.id in SUBSCRIPTION_BROWSE_EXPORTS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription browse helper binding"
                    )
    return violations

def subscription_execution_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["subscription execution facade syntax invalid"]
    signatures = {'sanitize_filters': 'def sanitize_filters(values: Any, defaults: list[str] | None=None) -> list[str]:\n    pass', 'path_text_is_suspicious': 'def path_text_is_suspicious(value: str | None) -> bool:\n    pass', 'summarize_background_job_error': 'def summarize_background_job_error(self, job: dict[str, Any], payload: dict[str, Any], error_text: str) -> dict[str, Any]:\n    pass', 'rss_payload_for_group': 'def rss_payload_for_group(self, detail: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:\n    pass', 'sanitize_ai_ab_data': 'def sanitize_ai_ab_data(self, value: dict[str, Any], detail: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:\n    pass', 'ai_translate_ab_analysis': 'def ai_translate_ab_analysis(self, detail: dict[str, Any], group: dict[str, Any], rss: dict[str, Any], items: list[dict[str, Any]], requirements: str, parse_error: str) -> dict[str, Any] | None:\n    pass', 'prepare_ab_bangumi_data': 'def prepare_ab_bangumi_data(self, data: dict[str, Any], detail: dict[str, Any], group: dict[str, Any], filters: list[str]) -> dict[str, Any]:\n    pass', 'confirm_ab_subscription': 'def confirm_ab_subscription(self, result: dict[str, Any], rss: dict[str, Any]) -> bool:\n    pass', 'submit_ab_subscription': 'def submit_ab_subscription(self, data: dict[str, Any], rss: dict[str, Any]) -> dict[str, Any]:\n    pass', 'subscribe_mikan_payload': 'def subscribe_mikan_payload(self, payload: dict[str, Any], *, execution_check: Callable[[], None] | None=None, begin_commit: Callable[[], None] | None=None) -> dict[str, Any]:\n    pass', '_subscribe_mikan_payload_impl': 'def _subscribe_mikan_payload_impl(self, payload: dict[str, Any]) -> dict[str, Any]:\n    pass', 'public_download_plan': 'def public_download_plan(self, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:\n    pass'}
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                if (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and member.name in SUBSCRIPTION_EXECUTION_METHODS
                ):
                    signature = ast.parse(signatures[member.name]).body[0]
                    assert isinstance(signature, ast.FunctionDef)
                    candidate = member
                    if member.name == "subscribe_mikan_payload" and len(member.body) == 1 and isinstance(member.body[0], ast.With):
                        scoped = member.body[0]
                        if len(scoped.items) == 1 and ast.unparse(scoped.items[0].context_expr) == "_domain_execution_scope(execution_check, begin_commit)" and scoped.items[0].optional_vars is None:
                            import copy
                            candidate = copy.copy(member)
                            candidate.body = scoped.body
                    if not plain_forwarder(candidate, signature, "self.subscription_service", method=True):
                        violations.append(
                            f"ab_bangumi_monitor.py:{member.lineno}: duplicate subscription execution owner"
                        )
                elif bound_names(member) & SUBSCRIPTION_EXECUTION_METHODS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate subscription execution binding"
                    )
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in SUBSCRIPTION_EXECUTION_EXPORTS:
            signature = ast.parse(signatures[part.name]).body[0]
            assert isinstance(signature, ast.FunctionDef)
            if not plain_forwarder(part, signature, "_subscription_service"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription execution helper")
        elif isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "Monitor"
                    and target.attr in SUBSCRIPTION_EXECUTION_METHODS
                ):
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external subscription execution binding")
                if isinstance(target, ast.Name) and target.id in SUBSCRIPTION_EXECUTION_EXPORTS:
                    violations.append(
                        f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription execution helper binding"
                    )
                if isinstance(target, ast.Name) and target.id == "DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT" and ast.unparse(part.value) != "_subscription_service.DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT":
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate subscription translation constant")
    return violations

def download_execution_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["download execution facade syntax invalid"]
    signatures = {'target_episode_list': 'def target_episode_list(value: Any, fallback: Any=None) -> list[int | float]:\n    pass', 'matching_episode_source': 'def matching_episode_source(sources: list[dict[str, Any]], episode: int | float, source_url: str | None=None, source_hash: str | None=None) -> dict[str, Any] | None:\n    pass', 'ab_bangumi_row': 'def ab_bangumi_row(self, bangumi_id: int) -> dict[str, Any]:\n    pass', 'replacement_context': 'def replacement_context(self, bangumi_id: int) -> tuple[dict[str, Any], int, int | None, dict[str, Any]]:\n    pass', 'replacement_options_payload': 'def replacement_options_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    pass', 'replacement_sources': 'def replacement_sources(self, ab: dict[str, Any], group: dict[str, Any], episodes: list[int], filters: list[str], total_episodes: int | None=None) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:\n    pass', 'add_download_source_to_qb': 'def add_download_source_to_qb(self, *, source_url: str | None, magnet: str | None, title: str | None, info_hash: str | None, save_path: str) -> dict[str, Any]:\n    pass', 'wait_for_qb_hash': 'def wait_for_qb_hash(self, info_hash: str | None, timeout: float=5.0) -> dict[str, Any] | None:\n    pass', 'finalize_qb_download': 'def finalize_qb_download(self, info_hash: str | None, save_path: str, *, force_start: bool=False) -> dict[str, Any]:\n    pass', 'fallback_metadata_download_with_torrent': 'def fallback_metadata_download_with_torrent(self, *, source_url: str | None, title: str | None, info_hash: str | None, save_path: str) -> dict[str, Any]:\n    pass', 'ensure_initial_downloads': 'def ensure_initial_downloads(self, sources: list[dict[str, Any]], save_path: str, dry_run: bool=False) -> dict[str, Any]:\n    pass', 'submit_replacement_source': 'def submit_replacement_source(self, source: dict[str, Any], save_path: str, dry_run: bool) -> dict[str, Any]:\n    pass', 'replacement_download_payload': 'def replacement_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    pass', 'cached_retry_source': 'def cached_retry_source(self, bangumi_id: int, episode: int, source_url: str | None, source_hash: str | None) -> dict[str, Any] | None:\n    pass', 'rss_source_context': 'def rss_source_context(self, bangumi_id: int, episode: int, source_url: str | None=None, source_hash: str | None=None) -> tuple[dict[str, Any], dict[str, Any]]:\n    pass', 'torrent_context': 'def torrent_context(self, torrent_id: int) -> tuple[dict[str, Any], dict[str, Any] | None]:\n    pass', 'prepare_existing_qb_retry': 'def prepare_existing_qb_retry(self, info_hash: str | None, save_path: str) -> dict[str, Any]:\n    pass', 'retry_download': 'def retry_download(self, torrent_id: int, dry_run: bool=False) -> dict[str, Any]:\n    pass', 'retry_download_from_source': 'def retry_download_from_source(self, bangumi_id: int, episode: int, source_url: str | None=None, source_hash: str | None=None, dry_run: bool=False) -> dict[str, Any]:\n    pass', 'retry_download_payload': 'def retry_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    pass'}
    violations = []
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name in DOWNLOAD_EXECUTION_METHODS:
                    signature = ast.parse(signatures[member.name]).body[0]
                    if not plain_forwarder(member, signature, "self.download_service", method=True):
                        violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate download execution owner")
                elif bound_names(member) & DOWNLOAD_EXECUTION_METHODS:
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate download execution binding")
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part.name in DOWNLOAD_EXECUTION_EXPORTS:
            signature = ast.parse(signatures[part.name]).body[0]
            if not plain_forwarder(part, signature, "_download_execution"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate download source helper")
        elif isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "Monitor" and target.attr in DOWNLOAD_EXECUTION_METHODS:
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external download execution binding")
                if isinstance(target, ast.Name) and target.id in DOWNLOAD_EXECUTION_EXPORTS:
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate download helper binding")
    return violations

def upload_installation_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["upload installation facade syntax invalid"]
    # Freeze the compatibility surface, including its static helpers and
    # properties. Any additional rule or mutation belongs in the new owner.
    contract = ast.parse('''
def manual_upload_key(path):
    return _upload_installation.manual_upload_key(path)
class Monitor:
    def manual_uploads(self):
        return self.upload_installation.manual_uploads()
    def record_manual_upload(self, target, size, filename, torrent_hash=None, validation=None):
        return self.upload_installation.record_manual_upload(target, size, filename, torrent_hash, validation)
    @property
    def media_upload_journal_dir(self):
        return self.upload_installation.media_upload_journal_dir
    @property
    def media_lock_dir(self):
        return self.upload_installation.media_upload_journal_dir.parent / '.ab-media-locks'
    @staticmethod
    def media_file_identity(path):
        return _upload_installation.file_identity(path)
    @staticmethod
    def media_journal_identity(raw):
        return _upload_installation.UploadInstallationService.media_journal_identity(raw)
    def safe_media_journal_path(self, raw):
        return self.upload_installation.safe_media_journal_path(raw)
    def write_media_upload_journal(self, path, value):
        return self.upload_installation.write_media_upload_journal(path, value)
    def media_target_thread_lock(self, target):
        return self.upload_installation.files.thread_lock(target)
    def media_target_lock(self, target):
        return self.upload_installation.media_target_lock(target)
    def replay_media_upload_record(self, journal, target):
        return self.upload_installation.replay_media_upload_record(journal, target)
    def recover_media_upload_journal(self, journal_path):
        return self.upload_installation.recover_media_upload_journal(journal_path)
    def recover_interrupted_media_uploads(self):
        return self.upload_installation.recover_interrupted_media_uploads()
    def install_uploaded_media(self, target, temporary, filename, *, torrent_hash=None, validation=None):
        return self.upload_installation.install_uploaded_media(target, temporary, filename, torrent_hash=torrent_hash, validation=validation)
    @staticmethod
    def write_uploaded_stream(temporary, content_length, stream):
        return _upload_installation.write_uploaded_stream(temporary, content_length, stream)
''')
    expected = {node.name: node for node in contract.body if isinstance(node, ast.FunctionDef)}
    expected.update({node.name: node for node in contract.body[1].body if isinstance(node, ast.FunctionDef)})

    violations = []
    seen: set[str] = set()

    def inspect(part: ast.AST, names: set[str]) -> None:
        bindings = bound_names(part) & names
        for name in bindings:
            if name in seen or normalized(part) != normalized(expected[name]):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate upload installation owner {name}")
            seen.add(name)

    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                inspect(member, UPLOAD_INSTALLATION_METHODS)
        else:
            inspect(part, UPLOAD_INSTALLATION_EXPORTS)
            if isinstance(part, (ast.Assign, ast.AnnAssign)):
                targets = part.targets if isinstance(part, ast.Assign) else [part.target]
                for target in targets:
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "Monitor" and target.attr in UPLOAD_INSTALLATION_METHODS:
                        violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external upload installation binding")
    return violations


def upload_finalization_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["upload finalization facade syntax invalid"]
    contract = ast.parse('''
def pause_qb_tasks_for_media_replace(self, torrent_hashes):
    return self.upload_finalization.pause_qb_tasks_for_media_replace(torrent_hashes)
def finish_qb_media_replace(self, torrent_hashes):
    return self.upload_finalization.finish_qb_media_replace(torrent_hashes)
def resume_qb_if_media_unchanged(self, torrent_hashes, target, existed_before, identity_before):
    return self.upload_finalization.resume_qb_if_media_unchanged(torrent_hashes, target, existed_before, identity_before)
def finalize_uploaded_qb_media(self, torrent_hashes, *, save_path="", reannounce=False, execution_check=None):
    return self.upload_finalization.finalize_uploaded_qb_media(torrent_hashes, save_path=save_path, reannounce=reannounce, execution_check=execution_check)
def _finalize_uploaded_qb_media_impl(self, torrent_hashes, *, save_path="", reannounce=False):
    return self.upload_finalization._finalize_uploaded_qb_media_impl(torrent_hashes, save_path=save_path, reannounce=reannounce)
''')
    expected = {node.name: node for node in contract.body}
    violations = []
    seen: set[str] = set()
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                bindings = bound_names(member) & UPLOAD_FINALIZATION_METHODS
                for name in bindings:
                    if (name in seen or not isinstance(member, ast.FunctionDef)
                            or not plain_forwarder(member, expected[name], "self.upload_finalization", method=True)):
                        violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate upload finalization owner {name}")
                    seen.add(name)
        elif isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "Monitor" and target.attr in UPLOAD_FINALIZATION_METHODS:
                    violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external upload finalization binding")
    return violations


def upload_planning_ownership_violations(root: Path) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["upload planning facade syntax invalid"]
    contract = ast.parse('SUB_EXTENSIONS = _upload_rules.SUB_EXTENSIONS\nUploadSizeMismatchError = _upload_rules.UploadSizeMismatchError\ndef bdecode(data: bytes, index: int=0) -> tuple[Any, int]:\n    return _upload_rules.bdecode(data, index)\ndef decode_torrent_text(value: Any) -> str:\n    return _upload_rules.decode_torrent_text(value)\ndef torrent_content_entries(data: bytes) -> list[dict[str, Any]]:\n    return _upload_rules.torrent_content_entries(data)\ndef torrent_content_paths(data: bytes) -> list[str]:\n    return _upload_rules.torrent_content_paths(data)\ndef choose_torrent_content_path(content_paths: list[str], upload_name: str) -> str:\n    return _upload_rules.choose_torrent_content_path(content_paths, upload_name)\ndef choose_torrent_content_entry(content_entries: list[dict[str, Any]], upload_name: str) -> dict[str, Any]:\n    return _upload_rules.choose_torrent_content_entry(content_entries, upload_name)\ndef upload_size_mismatch(expected_size: int | None, upload_size: int | None) -> bool:\n    return _upload_rules.upload_size_mismatch(expected_size, upload_size)\ndef unique_upload_copy_target(settings: Settings, target: Path, upload_name: str) -> Path:\n    return _upload_rules.unique_upload_copy_target(settings, target, upload_name)\ndef upload_filename_check_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    return self.upload_planning.upload_filename_check_payload(payload)\ndef upload_preflight_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    return self.upload_planning.upload_preflight_payload(payload)\ndef bulk_upload_plan_payload(self, payload: dict[str, Any]) -> dict[str, Any]:\n    return self.upload_planning.bulk_upload_plan_payload(payload)\ndef source_upload_context(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:\n    return self.upload_planning.source_upload_context(payload)')
    expected = {name: part for part in contract.body for name in bound_names(part)}
    violations = []
    seen: set[str] = set()
    def inspect(part: ast.AST, names: set[str]) -> None:
        for name in bound_names(part) & names:
            if name in seen or normalized(part) != normalized(expected[name]):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate upload planning owner {name}")
            seen.add(name)
    for part in module_execution_nodes(tree):
        if isinstance(part, ast.ClassDef) and part.name == "Monitor":
            for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                inspect(member, UPLOAD_PLANNING_METHODS)
        else:
            inspect(part, UPLOAD_PLANNING_EXPORTS)
            if isinstance(part, (ast.Assign, ast.AnnAssign)):
                targets = part.targets if isinstance(part, ast.Assign) else [part.target]
                for target in targets:
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "Monitor" and target.attr in UPLOAD_PLANNING_METHODS:
                        violations.append(f"ab_bangumi_monitor.py:{part.lineno}: external upload planning binding")
    return violations


def upload_execution_ownership_violations(root: Path) -> list[str]:
    contract = ast.parse("""
def upload_for_torrent(self, torrent_hash, filename, content_length, stream, overwrite=True, confirm_size_mismatch=False, conflict_policy="replace", validation=None):
    return self.upload_execution.upload_for_torrent(torrent_hash, filename, content_length, stream, overwrite, confirm_size_mismatch, conflict_policy, validation)
def upload_for_source(self, payload, filename, content_length, stream, overwrite=True, confirm_size_mismatch=False, conflict_policy="replace", validation=None):
    return self.upload_execution.upload_for_source(payload, filename, content_length, stream, overwrite, confirm_size_mismatch, conflict_policy, validation)
def upload_for_episode_file(self, bangumi_id, episode, filename, content_length, stream, conflict_policy="replace", validation=None):
    return self.upload_execution.upload_for_episode_file(bangumi_id, episode, filename, content_length, stream, conflict_policy, validation)
def ensure_upload_targets_available(self, torrent_hashes):
    return self.upload_conflicts.ensure_available(torrent_hashes)
""")
    expected = {part.name: part for part in contract.body}
    violations = []


    for relative, cls in (
        ("ab_bangumi_monitor.py", "Monitor"),
        ("backend/ab_monitor/jobs/legacy_bridge.py", "MonitorJobsBridgeMixin"),
    ):
        path = root / relative
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            return [relative + ": upload execution facade syntax invalid"]
        seen: set[str] = set()
        for part in module_execution_nodes(tree):
            if isinstance(part, ast.ClassDef) and part.name == cls:
                for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
                    for name in bound_names(member) & UPLOAD_EXECUTION_METHODS:
                        if name in seen or normalized(member) != normalized(expected[name]):
                            violations.append(f"{relative}:{member.lineno}: duplicate upload execution owner {name}")
                        seen.add(name)
            elif isinstance(part, (ast.Assign, ast.AnnAssign)):
                targets = part.targets if isinstance(part, ast.Assign) else [part.target]
                for target in targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == cls
                        and target.attr in UPLOAD_EXECUTION_METHODS
                    ):
                        violations.append(f"{relative}:{part.lineno}: duplicate upload execution external binding")
    return violations


# Stable entry points for focused domain checks. The CLI checks them together.
playback_ownership_violations = _PLAYBACK_CHECKS["playback_ownership_violations"]
font_ownership_violations = _PLAYBACK_CHECKS["font_ownership_violations"]
subtitle_rules_ownership_violations = _PLAYBACK_CHECKS["subtitle_rules_ownership_violations"]
embedded_ownership_violations = _PLAYBACK_CHECKS["embedded_ownership_violations"]
transcode_rules_ownership_violations = _TRANSCODE_CHECKS["transcode_rules_ownership_violations"]
transcode_store_ownership_violations = _TRANSCODE_CHECKS["transcode_store_ownership_violations"]
transcode_write_ownership_violations = _TRANSCODE_CHECKS["transcode_write_ownership_violations"]
transcode_lifecycle_ownership_violations = _TRANSCODE_CHECKS["transcode_lifecycle_ownership_violations"]


def thumbnail_ownership_violations(root: Path) -> list[str]:
    """The authenticated thumbnail route only maps the fixed domain contract."""
    contract = ast.parse("""
@app.get("/api/v1/library/{bangumi_id}/episodes/{episode}/thumbnail")
def episode_thumbnail(bangumi_id, episode, request, file=0, width=640, kind="tv",
                      rt=Depends(runtime), user=Depends(watch_access)):
    from .api.image_response import episode_thumbnail_response
    try:
        target = rt.thumbnails.render(bangumi_id, episode, file, width, kind)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="视频文件不存在") from exc
    except MediaStorageHang:
        raise HTTPException(status_code=503, detail="媒体文件暂时无法读取（存储无响应），请稍后重试") from None
    except MediaStorageBusy:
        raise HTTPException(status_code=503, detail="媒体正在准备，请稍后重试") from None
    except ThumbnailUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return episode_thumbnail_response(request, target)
""").body[0]
    path = root / "backend/ab_monitor/main.py"
    if not path.exists():
        return []
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError:
        return ["thumbnail route syntax invalid"]

    violations, routes = [], []
    route = "/api/v1/library/{bangumi_id}/episodes/{episode}/thumbnail"
    for part in ast.walk(tree):
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            part.name == "episode_thumbnail"
            or any(isinstance(value, ast.Constant) and value.value == route
                   for decorator in part.decorator_list for value in ast.walk(decorator))
        ):
            routes.append(part)
            if normalized(part) != normalized(contract):
                violations.append(f"backend/ab_monitor/main.py:{part.lineno}: thumbnail route must delegate to its owner with authentication")
        elif isinstance(part, ast.Name) and part.id in {"_THUMBNAIL_SEMAPHORE", "THUMBNAIL_RENDER_PERMITS"}:
            violations.append(f"backend/ab_monitor/main.py:{part.lineno}: duplicate thumbnail render policy")
    if len(routes) > 1:
        violations.append("backend/ab_monitor/main.py: duplicate thumbnail routes")
    if not routes and any(isinstance(part, ast.FunctionDef) and part.name == "create_app" for part in ast.walk(tree)):
        violations.append("backend/ab_monitor/main.py: required thumbnail route missing")
    return violations



def runtime_cutover_ownership_violations(root: Path) -> list[str]:
    """The old composition path is a static alias, never an execution owner."""
    violations: list[str] = []
    shim = root / "backend/ab_monitor/integrations/legacy.py"
    imports = {
        "persistence.cache": {"SqliteCacheAdapter"},
        "runtime.contracts": {"Runtime"},
        "runtime.factory": {"build_runtime"},
        "runtime.model": {"configured_model", "diagnostic_model_trace", "probe_ai_configuration"},
    }
    if shim.exists():
        for node in ast.parse(shim.read_text()).body:
            valid = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
            if isinstance(node, ast.ImportFrom):
                valid = node.level == 2 and node.module in imports and all(
                    alias.name in imports[node.module] for alias in node.names)
            elif isinstance(node, ast.Assign):
                valid = len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)) and all(
                    isinstance(value, ast.Constant) and isinstance(value.value, str) for value in node.value.elts)
            if not valid:
                violations.append(f"{shim.relative_to(root)}:{node.lineno}: composition facade must only reexport fixed new owners")
    main_path = root / "backend/ab_monitor/main.py"
    if main_path.exists():
        for node in ast.walk(ast.parse(main_path.read_text())):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name == "proxy_legacy":
                violations.append(f"{main_path.relative_to(root)}:{node.lineno}: undeclared compatibility executor")
            if node.name == "unknown_api":
                forbidden = {"compatibility_contract", "proxy_legacy", "compatibility_client", "compatibility_url", "send", "request", "urlopen"}
                for part in ast.walk(node):
                    name = part.id if isinstance(part, ast.Name) else part.attr if isinstance(part, ast.Attribute) else ""
                    # request is the inbound parameter. It is forbidden only as
                    # an outbound method, while declared callback aliases are
                    # rejected even before invocation.
                    bad = name in forbidden - {"request"} or (name == "request" and isinstance(part, ast.Attribute))
                    if bad:
                        violations.append(f"{main_path.relative_to(root)}:{part.lineno}: undeclared compatibility execution from terminal API")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    root = Path(parser.parse_args(argv).root).resolve()
    if not (root / "backend/ab_monitor").is_dir():
        print("modern backend root missing")
        return 2
    files = sorted((root / "backend/ab_monitor").rglob("*.py")) + sorted((root / "tools").rglob("*.py"))
    violations = [message for path in files if "__pycache__" not in path.parts for message in find_violations(path, root)]
    violations += _WORKER_CHECKS["worker_scheduling_violations"](root)
    violations += runtime_cutover_ownership_violations(root)
    violations += mikan_ownership_violations(root)
    violations += pure_rule_ownership_violations(root)
    violations += qb_ownership_violations(root)
    violations += rss_ownership_violations(root)
    violations += ab_provider_ownership_violations(root)
    violations += model_ownership_violations(root)
    violations += identity_ownership_violations(root)
    violations += configuration_ownership_violations(root)
    violations += notification_ownership_violations(root)
    violations += catalog_snapshot_ownership_violations(root)
    violations += catalog_matching_ownership_violations(root)
    violations += catalog_seed_ownership_violations(root)
    violations += catalog_projection_ownership_violations(root)
    violations += media_catalog_projection_ownership_violations(root)
    violations += catalog_mapping_ownership_violations(root)
    violations += catalog_build_ownership_violations(root)
    violations += _CATALOG_CHECKS["catalog_scanning_ownership_violations"](root)
    violations += replacement_history_ownership_violations(root)
    violations += smart_follow_ownership_violations(root)
    violations += subscription_selection_ownership_violations(root)
    violations += subscription_browse_ownership_violations(root)
    violations += subscription_execution_ownership_violations(root)
    violations += download_execution_ownership_violations(root)
    violations += upload_installation_ownership_violations(root)
    violations += upload_finalization_ownership_violations(root)
    violations += upload_planning_ownership_violations(root)
    violations += upload_execution_ownership_violations(root)
    violations += _FACADE_AST["check"](root, *_PLAYBACK_CHECKS["FACADES"], *_TRANSCODE_CHECKS["FACADES"])
    violations += thumbnail_ownership_violations(root)
    for violation in violations:
        print(violation)
    print(f"legacy boundary check: {'clean' if not violations else str(len(violations)) + ' violations'}")
    return int(bool(violations))


if __name__ == "__main__":
    raise SystemExit(main())
