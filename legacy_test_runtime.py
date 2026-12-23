"""Load the local compatibility module and assemble standalone test adapters."""

import copy
import importlib.util
import sys
import threading
import types
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).with_name("ab_bangumi_monitor.py")
if not MODULE_PATH.exists():
    MODULE_PATH = Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.remote.py"

# Resolve test dependencies from this snapshot before any editable venv install.
BACKEND_PATH = MODULE_PATH.resolve().parent / "backend"
if BACKEND_PATH.is_dir():
    sys.path.insert(0, str(BACKEND_PATH))

spec = importlib.util.spec_from_file_location("ab_bangumi_monitor_under_test", MODULE_PATH)
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)
if BACKEND_PATH.is_dir():
    assert Path(mod._rules_paths.__file__).resolve().is_relative_to(BACKEND_PATH.resolve()), (
        "Legacy tests imported dependencies from another checkout", mod._rules_paths.__file__
    )



def bind_transcode_reads(monitor):
    # Partial legacy fixtures now assemble the declared lifecycle owner, never
    # inject raw Popen objects or a shared mutable registry into production.
    monitor.transcode_service = mod._TranscodeService(
        configuration=monitor._transcode_configuration,
        inputs=mod._TranscodeInputs(
            video=lambda *args: monitor.video_payload(*args),
            metadata=lambda path: monitor.video_metadata(path),
            duration=lambda path: monitor.video_duration_seconds(path),
            resolve_subtitle=lambda *args: monitor.resolve_subtitle_for_transcode(*args),
            subtitle_streams=lambda path: monitor.embedded_subtitle_streams(path),
            font_bundle=lambda path: monitor.ensure_subtitle_font_bundle(path)),
        execution=mod._RssFacadeExecution(),
        coordination_path=lambda: Path(monitor.settings.transcode_dir).parent / "transcode-lifecycle.lock")
    monitor.transcode_playback = mod._TranscodePlaybackService(monitor.transcode_service)
    monitor.transcode_sessions = monitor.transcode_service.sessions


def bind_playback_services(monitor):
    monitor.presentation_service = mod._PlaybackPresentationService(
        video=lambda *args: monitor.video_payload(*args),
        metadata=lambda path: monitor.video_metadata(path),
        duration=lambda path: monitor.video_duration_seconds(path),
        cached_cover=lambda url: monitor.mikan.images.cached_cover_url(url, fetch_missing=False) if hasattr(monitor, 'mikan') else None,
        multi_variant=lambda: bool(monitor.settings.transcode_multi_variant))
    # Partial legacy fixtures explicitly assemble the same independent owners.
    monitor.playback_sources = mod._PlaybackSourcesService(
        configuration=lambda: monitor.settings,
        status=lambda identifier: monitor.status_item_by_id(identifier),
        refresh=lambda **options: monitor.status_snapshot(**options),
        validator=lambda target: bool(getattr(monitor, 'media_path_validator', None) and monitor.media_path_validator(target)),
        execution=mod._RssFacadeExecution())
    monitor.media_probe = mod._MediaProbeService(
        configuration=lambda: monitor.settings, cache=getattr(monitor, 'cache', None),
        probe=mod.MEDIA_STORAGE_GUARD, execution=mod._RssFacadeExecution())
    # The VTT fixture's six concurrent readers share the same extraction locks.
    if not hasattr(monitor, "embedded_media"):
        monitor.embedded_media = mod._EmbeddedMediaService(
            configuration=lambda: monitor.settings, cache=getattr(monitor, 'cache', None),
            ensure_media_file_path=monitor.playback_sources.ensure_media_file_path,
            timestamp=lambda: mod.now_iso(), execution=mod._RssFacadeExecution())

    if not hasattr(monitor, "subtitles"):
        def run_subtitle(path, *, index, format, ffmpeg, timeout, version, execution=None):
            from ab_monitor.playback.files import media_file_version
            assert version == media_file_version(path.stat())
            command = [ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", f"0:{index}",
                       "-c:s", "copy" if format in {"ass", "srt"} else "webvtt", "-f", format, "pipe:1"]
            return mod.subprocess.run(command, stdout=mod.subprocess.PIPE, stderr=mod.subprocess.PIPE,
                                      timeout=timeout, check=False)
        monitor.subtitles = mod._SubtitleService(
            configuration=lambda: monitor.settings, cache=getattr(monitor, "cache", None),
            ensure_media_file_path=monitor.playback_sources.ensure_media_file_path,
            extraction_lock=monitor.embedded_media.subtitle_extraction_lock,
            timestamp=lambda: mod.now_iso(), commands=types.SimpleNamespace(run_subtitle=run_subtitle),
            execution=mod._RssFacadeExecution(),
            video=lambda *args: monitor.video_payload(*args),
            embedded_streams=lambda path: monitor.embedded_subtitle_streams(path),
            preferences=lambda: monitor.app_settings.private_payload().get("subtitles") or {})


def attach_catalog_snapshot(monitor):
    monitor.catalog_snapshot = mod._CatalogSnapshotService(
        types.SimpleNamespace(load=lambda: (None, 0), save=lambda payload, ts: None),
        lambda: 60, lambda: {}, lambda force: {}, lambda limit: {}, lambda: [], lambda payload: None, mod.APP_VERSION)



def bind_subscription_service(monitor):
    from backend.ab_monitor.subscriptions.service import SubscriptionService
    monitor.subscription_service = SubscriptionService(
        model=lambda: None, prompt=lambda: None,
        downloader_path=lambda: monitor.default_downloader_path(),
        browse=types.SimpleNamespace(mikan_detail_payload=lambda *a, **k: monitor.mikan_detail_payload(*a, **k)),
        selection=types.SimpleNamespace(), feed=lambda *a, **k: [], waiting=lambda *a, **k: {},
        initial_downloads=lambda *a, **k: {}, refresh=lambda **k: None,
        local_submit=lambda rss, data: {
            "status": True, "subscribed": True, "local": True,
            "already_subscribed": False, "rss_id": 1000000000,
            "msg_zh": "订阅已保存到本地订阅库。", "msg_en": "saved",
        })


def bind_download_service(monitor):
    # Partial legacy fixtures assemble the same new owner as a real Runtime.
    monitor.download_service = mod._download_execution.DownloadExecutionService(
        qb=lambda: monitor.qb, rss=lambda: monitor.rss,
        read_model=types.SimpleNamespace(), detail=lambda *a, **k: {}, filters=lambda: [],
        history_sources=lambda row: [], record_history=lambda *a: None,
        cached_status=lambda: copy.deepcopy(getattr(monitor, "latest_status", None)),
        refresh=lambda **k: None, downloader_path=lambda: "/downloads",
        execution=mod._RssFacadeExecution(), begin_commit=mod._begin_domain_commit)


def bind_upload_installation(monitor):
    if not hasattr(monitor, "cache"):
        monitor.cache = mod.JsonCache(monitor.settings.downloads_host / ".test-upload-cache.json")
    monitor.upload_installation = mod._upload_installation.UploadInstallationService(
        cache=monitor.cache, root=lambda: monitor.settings.downloads_host,
        verify_publication_tasks=lambda tasks: monitor.upload_finalization.require_tasks_paused_for_publication(tasks),
        execution=mod._RssFacadeExecution())
    bind_upload_finalization(monitor)


def bind_upload_finalization(monitor):
    monitor.upload_finalization = mod._upload_finalization.UploadFinalizationService(
        qb=lambda: monitor.qb, monotonic=lambda: mod.time.monotonic(), execution=mod._RssFacadeExecution())


def bind_upload_execution(monitor):
    # __new__ fixtures explicitly construct the same real owners as runtime.
    if not hasattr(monitor, "qb"):
        monitor.qb = types.SimpleNamespace()
    if not hasattr(monitor, "rss"):
        monitor.rss = types.SimpleNamespace()
    if not hasattr(monitor, "job_lock"):
        monitor.job_lock = threading.RLock()
    bind_upload_installation(monitor)
    monitor._build_background_job_service()
    monitor._build_upload_conflict_service()
    bind_upload_planning(monitor)
    monitor.upload_execution = mod._upload_execution.UploadExecutionService(
        configuration=lambda: monitor.settings, qb=lambda: monitor.qb, rss=lambda: monitor.rss,
        planning=monitor.upload_planning, installation=monitor.upload_installation,
        finalization=monitor.upload_finalization, conflicts=monitor.upload_conflicts,
        status=lambda identifier: monitor.status_item_by_id(identifier),
        ab_row=lambda identifier: monitor.ab_bangumi_row(identifier),
        candidates=lambda item, episode, kind: monitor.video_candidates_for_item(item, episode, kind),
        execution=mod._RssFacadeExecution())


def bind_upload_planning(monitor):
    monitor.upload_planning = mod._UploadPlanningService(
        configuration=lambda: monitor.settings, model=lambda: monitor.ai_client(),
        qb=lambda: monitor.qb, rss=lambda: monitor.rss,
        status=lambda identifier: monitor.status_item_by_id(identifier),
        torrent_context=lambda identifier: monitor.torrent_context(identifier),
        rss_context=lambda **kwargs: monitor.rss_source_context(**kwargs),
        ensure_targets=lambda hashes: monitor.ensure_upload_targets_available(hashes),
        execution=mod._RssFacadeExecution())


def bind_test_job_execution(monitor):
    # The controlled legacy fixtures replace external domain callbacks only;
    # claiming, cancellation, completion and errors still use the real adapter.
    monitor._job_execution = mod._LegacyJobExecutionAdapter(mod._LegacyExecutionCallbacks(
        background_jobs=monitor.background_jobs,
        subscribe_mikan_payload=lambda payload, **options: monitor.subscribe_mikan_payload(payload),
        finalize_uploaded_qb_media=lambda *args, **options: monitor.finalize_uploaded_qb_media(*args, **options),
        start_background_refresh=lambda **options: monitor.start_background_refresh(**options),
        record_user_mikan_follow=monitor.follow_service.record_user_mikan_follow,
        summarize_background_job_error=lambda *args: monitor.summarize_background_job_error(*args),
        remove_user_mikan_follow_if_job=monitor.follow_service.remove_user_mikan_follow_if_job))


@contextmanager
def completed_background_workers():
    # A terminal status can precede the worker's last follow/cache write.
    # Join real spawned workers before TemporaryDirectory removes their data.
    original_thread = threading.Thread
    workers = []

    def create(*args, **kwargs):
        worker = original_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    with mock.patch.object(mod.threading, "Thread", side_effect=create):
        try:
            yield
        finally:
            for worker in workers:
                worker.join(5)
                if worker.is_alive():
                    raise AssertionError("background worker did not finish before fixture cleanup")
