"""Composition of fixed compatibility capabilities from independent domain owners."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from ..api.compatibility_ports import CompatibilityCapabilities, CompatibilityJobs, TrafficAccounting
from ..capabilities.web import WebAuthCapabilities
from ..identity.sqlite import SqliteAuthStore
from ..jobs.contracts import JobActor
from ..jobs.legacy_bridge import submit_subscribe_job, submit_upload_finalize_job
from ..jobs.ports import WebJobCapabilities
from ..playback.presentation import PlaybackPresentationService
from .assembly import ServiceGraph

_T = TypeVar('_T')


def bind_compatibility(graph: ServiceGraph, web_auth: WebAuthCapabilities, identity: SqliteAuthStore,
                       jobs: WebJobCapabilities) -> CompatibilityCapabilities:
    def read(callback: Callable[[], _T]) -> _T:
        graph.execution.checkpoint()
        try:
            value = callback()
        except BaseException:
            graph.execution.checkpoint()
            raise
        graph.execution.checkpoint()
        return value

    def write(callback: Callable[[], _T]) -> _T:
        result: list[_T] = []
        graph.execution.commit(lambda: result.append(callback()))
        return result[0]

    def actor(user: dict[str, Any]) -> JobActor:
        return JobActor(str(user.get('id') or ''), str(user.get('username') or ''), web_auth.is_admin(user))

    def subscribe(payload: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        # The persistent Worker owns execution; the HTTP transport owns no job
        # threads, task dictionary or lease. Creation uses the domain role.
        return write(lambda: submit_subscribe_job(jobs.submission, payload, user,
            record_follow=graph.follow_service.record_user_mikan_follow))

    def finalize(torrent_hashes: list[str], user: dict[str, Any], title: str, *, save_path: str = '',
                 reannounce: bool = False, start_thread: bool = False,
                 expected_tasks: dict[str, Any] | None = None) -> dict[str, Any]:
        if start_thread:
            raise ValueError('HTTP execution is owned by the persistent Worker')
        return write(lambda: submit_upload_finalize_job(jobs.submission, torrent_hashes, user, title,
            save_path=save_path, reannounce=reannounce, expected_tasks=expected_tasks))

    def update_user(user_id: str, *, permissions: Any = None, enabled: bool | None = None,
                    password: str | None = None, actor_id: str = '', daily_traffic_limit_gb: Any = None) -> dict[str, Any]:
        return write(lambda: identity.update_user(user_id, permissions=permissions, enabled=enabled,
            password=password, actor_id=actor_id, daily_traffic_limit_gb=daily_traffic_limit_gb))

    def private_paths() -> tuple[str, ...]:
        settings = graph.settings
        values = (str(settings.downloads_host), str(settings.static_dir), str(settings.transcode_dir),
                  '/opt/ab-bangumi-monitor')
        return tuple(sorted({value for value in values if len(value) >= 4}, key=len, reverse=True))

    def user_subtitle_style(user_id: str) -> dict[str, Any] | None:
        uid = str(user_id or "").strip()
        if not uid:
            return None
        try:
            prefs = read(lambda: identity.repository.get_preferences(uid))
        except Exception:
            return None
        style = prefs.get("subtitle_style") if isinstance(prefs, dict) else None
        if not isinstance(style, dict) or not style:
            return None
        resolved = dict(style)
        font_id = str(resolved.get("font_id") or "").strip()
        if font_id:
            try:
                entries = read(graph.font_catalog.subtitle_font_entries)
                for entry in entries:
                    if str(entry.get("id") or "") == font_id:
                        fam = str(entry.get("family") or entry.get("name") or "").strip()
                        if fam:
                            resolved["_resolved_font_family"] = fam
                        break
            except Exception:
                pass
        return resolved

    presentation = PlaybackPresentationService(
        video=graph.playback_sources.video_payload, metadata=graph.media_probe.video_metadata,
        duration=graph.media_probe.video_duration_seconds,
        cached_cover=lambda url: graph.clients.covers.cached_cover_url(url, fetch_missing=False),
        multi_variant=lambda: bool(graph.settings.transcode_multi_variant), execution=graph.execution,
        quality_recipe=graph.quality_jobs.read_source_recipe)
    return CompatibilityCapabilities(
        web_auth=web_auth, update_user=update_user,
        traffic=TrafficAccounting(lambda user: read(lambda: identity.traffic_remaining_bytes(user)),
                                  lambda user, size: write(lambda: identity.record_traffic(user, size))),
        configuration=graph.configuration_service, catalog=graph.catalog_snapshot,
        follows=graph.follow_service, browse=graph.subscription_browse,
        subscriptions=graph.subscription_service, downloads=graph.download_service,
        planning=graph.upload_planning, uploads=graph.upload_execution,
        sources=graph.playback_sources, video_meta=presentation.video_meta_payload,
        subtitles=graph.subtitles, opensubtitles=graph.opensubtitles_service, fonts=graph.font_catalog,
        transcodes=graph.transcode_playback, transcode_store=graph.transcode_sessions,
        jobs=CompatibilityJobs(
            lambda user: read(lambda: jobs.queries.list_for_user(actor(user))),
            lambda payload, user: write(lambda: jobs.control.job_action(payload, actor(user))),
            subscribe, finalize),
        static_root=lambda: graph.settings.static_dir, private_paths=private_paths,
        user_subtitle_style=user_subtitle_style)
