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
