"""A fresh server must not poll a suggested download endpoint until configured."""
import pytest
from ab_monitor.integrations.qb import QbClient
from ab_monitor.services.seeded_media import SeededMediaOptimizer
from ab_monitor.worker import Worker
from test_runtime_factory_domain import _config


@pytest.mark.parametrize("configured_by", ["settings", "env"])
def test_optional_downloader_recovers_local_work_and_tracks_current_settings(tmp_path, monkeypatch, configured_by):
    for key in ("URL", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(f"AB_MONITOR_QB_{key}", raising=False)
    if configured_by == "env":
        monkeypatch.setenv("AB_MONITOR_QB_URL", "http://queue.example.test")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(tmp_path / "media"))
    monkeypatch.setenv("AB_MONITOR_ROOT", str(tmp_path))
    monkeypatch.setenv("AB_MONITOR_AB_CONFIG", str(tmp_path / "no-settings.json"))
    reads, recovered = [], []

    def inventory(_self, *, validate_inventory=False):
        reads.append(validate_inventory)
        return []

    monkeypatch.setattr(QbClient, "torrents", inventory)
    monkeypatch.setattr(SeededMediaOptimizer, "recover_interrupted_installs", lambda self: recovered.append(True) or 0)
    worker = Worker(_config(tmp_path))

    def cycle():
        worker.last_seeded_media_scan = 0
        worker.episode_queue._last_run = 0
        worker.prioritize_episode_queue()
        worker.cleanup_duplicate_episodes()
        worker._qb_active_writer_roots()
        worker.optimize_seeded_media()
        worker.seeded_media_thread.join(5)
        assert not worker.seeded_media_thread.is_alive()

    try:
        if configured_by == "settings":
            cycle()
            assert recovered and reads == []
            worker.runtime.configuration.patch_services({"qb_url": "http://queue.example.test"})
            worker.runtime.refresh_proxy()
        cycle()
        assert {True, False} == set(reads)
        if configured_by == "settings":
            worker.runtime.configuration.patch_services({"qb_url": ""})
            worker.runtime.refresh_proxy()
            reads.clear()
            cycle()
            assert reads == [] and len(recovered) == 3
    finally:
        worker.shutdown(.1)
        worker.runtime.close()
        worker.runtime.repository.engine.dispose()



@pytest.fixture
def local_runtime(tmp_path, monkeypatch):
    from ab_monitor.runtime.factory import build_runtime

    for key in ("URL", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(f"AB_MONITOR_QB_{key}", raising=False)
    media = tmp_path / "Local media"
    media.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_ROOT", str(tmp_path))
    monkeypatch.setenv("AB_MONITOR_AB_CONFIG", str(tmp_path / "no-settings.json"))
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        yield runtime, media
    finally:
        runtime.close()
        runtime.repository.engine.dispose()


def test_scan_publishes_a_local_snapshot_for_background_consumers(local_runtime, monkeypatch):
    from ab_monitor.catalog.library_file_visibility import QB_INDEX_EVIDENCE
    from ab_monitor.playback.quality_targets import scheduled_targets
    from test_catalog_qb_cold_index import index_file

    runtime, media = local_runtime
    reads = []

    def unexpected(*args, **kwargs):
        reads.append(True)
        raise AssertionError("no downloader has been configured")

    for method in ("torrents", "server_state", "torrent_files", "pause"):
        monkeypatch.setattr(QbClient, method, unexpected)
    snapshot = runtime.catalog_snapshot
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error is None
    first, _stamp = runtime.repository.load_status()
    assert first["ok"] and first["totals"]["qb_total"] == 0
    assert first["qb_health"]["connection_status"] == "disabled"
    assert QB_INDEX_EVIDENCE not in first
    assert not scheduled_targets(snapshot.enriched_cached_snapshot())

    library = runtime.media_library.repository
    [root] = library.list_roots()
    item = library.upsert_item(root["id"], ".", {"title": "Local library"})
    for number in (1, 2):
        index_file(library, item["id"], media / f"Local E{number:02d}.mkv", number)
    snapshot._refresh_worker(True)
    assert snapshot.last_refresh_error is None
    targets = scheduled_targets(snapshot.enriched_cached_snapshot())
    assert {target.episode for target in targets} == {1, 2}
    assert reads == []


def test_local_playback_survives_an_expired_catalog_rebuild(local_runtime):
    from ab_monitor.playback.quality_targets import scheduled_targets
    from test_catalog_qb_cold_index import index_file

    runtime, media = local_runtime
    library = runtime.media_library.repository
    [root] = library.list_roots()
    item = library.upsert_item(root["id"], ".", {"title": "Indexed series"})
    paths = {episode: media / f"Local E{episode:02d}.mkv" for episode in (1, 2)}
    for episode, path in paths.items():
        index_file(library, item["id"], path, episode)

    snapshot = runtime.catalog_snapshot
    expired = snapshot.clock.time() - snapshot.interval() - 1
    snapshot.store.save({"items": []}, expired)
    assert snapshot.try_adopt_persisted_status()
    targets = scheduled_targets(snapshot.enriched_cached_snapshot())
    assert {target.episode for target in targets} == set(paths)
    assert snapshot._refresh_thread is None

    def playback_path(target):
        return runtime.web_playback.video(target.bangumi_id, target.episode, target.file_index)["file"]["path"]

    first = targets[0]
    assert playback_path(first) == paths[first.episode]
    refresh = snapshot._refresh_thread
    assert refresh is not None
    refresh.join(5)
    assert not refresh.is_alive() and snapshot.last_refresh_error is None
    published, stamp = runtime.repository.load_status()
    assert stamp > expired and published["qb_health"]["connection_status"] == "disabled"
    assert {target.episode: playback_path(target) for target in targets} == paths
    assert snapshot._refresh_thread is refresh


@pytest.mark.parametrize("failure", ["disconnected", "malformed", "credentials"])
def test_catalog_configuration_is_live_and_inventory_failure_keeps_previous_snapshot(
    local_runtime, monkeypatch, failure,
):
    from ab_monitor.catalog.library_file_visibility import QB_INDEX_EVIDENCE

    runtime, _media = local_runtime
    snapshot = runtime.catalog_snapshot
    calls = []

    def read(_client, endpoint):
        calls.append(endpoint)
        if endpoint.endswith("/info"):
            if failure == "disconnected":
                raise OSError("connection lost")
            if failure == "credentials":
                raise ValueError("authentication failed")
            return [{"bad": "invalid inventory"}]
        return {}

    monkeypatch.setattr(QbClient, "get_json", read)
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error is None and not calls
    baseline = runtime.repository.load_status()

    # An explicitly saved address may equal the suggestion in the UI.
    runtime.configuration.patch_services({"qb_url": "http://127.0.0.1:8080"})
    runtime.refresh_proxy()
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error and calls == ["/api/v2/torrents/info"]
    assert runtime.repository.load_status() == baseline

    def connected(_client, endpoint):
        calls.append(endpoint)
        if endpoint.endswith("/info"):
            return []
        return {"server_state": {"connection_status": "connected"}}

    monkeypatch.setattr(QbClient, "get_json", connected)
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error is None
    published = runtime.repository.load_status()[0]
    assert published["qb_health"]["connection_status"] == "connected"
    assert published[QB_INDEX_EVIDENCE]["source"]
    runtime.configuration.patch_services({"qb_url": ""})
    runtime.refresh_proxy()
    calls.clear()
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error is None and not calls
    assert QB_INDEX_EVIDENCE not in runtime.repository.load_status()[0]


def test_enabling_a_downloader_during_a_local_refresh_does_not_grant_index_evidence(local_runtime, monkeypatch):
    runtime, _media = local_runtime
    snapshot = runtime.catalog_snapshot
    builder = runtime.catalog_builder
    original = builder.seed.load_ab

    def changed():
        runtime.configuration.patch_services({"qb_url": "http://queue.example.test"})
        runtime.refresh_proxy()
        return original()

    monkeypatch.setattr(builder.seed, "load_ab", changed)
    monkeypatch.setattr(QbClient, "get_json", lambda _client, path: [] if path.endswith("/info") else {})
    snapshot._refresh_worker(False)
    assert snapshot.last_refresh_error
    assert runtime.repository.load_status()[0] is None


@pytest.mark.parametrize("marker", ["files", "directories", "versions", "legacy"])
def test_disabling_qb_must_not_clear_unconfirmed_writers(local_runtime, monkeypatch, marker):
    from ab_monitor.catalog.library_file_visibility import (
        BLOCKED_LIBRARY_DIRECTORY_KEYS,
        BLOCKED_LIBRARY_VIDEO_KEYS,
        BLOCKED_VIDEO_VERSIONS,
        library_video_key,
    )

    runtime, media = local_runtime
    previous = {"ok": True, "items": []}
    key = library_video_key(media / "a.mkv")
    if marker == "files":
        previous[BLOCKED_LIBRARY_VIDEO_KEYS] = [key]
    elif marker == "directories":
        previous[BLOCKED_LIBRARY_DIRECTORY_KEYS] = [library_video_key(media)]
    elif marker == "versions":
        previous[BLOCKED_VIDEO_VERSIONS] = [[key, [1, 2, 3, 4, 5]]]
    else:
        previous["items"] = [{"local": {"path": str(media), "files": [
            {"kind": "video", "relative": "a.mkv", "completed": False, "qb_progress": 0.6},
        ]}}]
    runtime.repository.save_status(previous, 1.0)
    calls = []
    monkeypatch.setattr(QbClient, "get_json", lambda _client, path: calls.append(path) or [])
    runtime.catalog_snapshot._refresh_worker(False)
    assert not calls
    assert runtime.catalog_snapshot.last_refresh_error
    assert runtime.repository.load_status()[0] == previous

    runtime.configuration.patch_services({"qb_url": "http://queue.example.test"})
    runtime.refresh_proxy()
    runtime.catalog_snapshot._refresh_worker(False)
    assert runtime.catalog_snapshot.last_refresh_error is None
    assert calls and runtime.repository.load_status()[0] != previous
