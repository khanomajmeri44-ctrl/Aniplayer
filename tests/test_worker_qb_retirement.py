"""Actual Worker assembly cannot resurrect the historical pause scheduler."""
from __future__ import annotations

import time
from copy import deepcopy

from ab_monitor.integrations.qb import QbClient
from ab_monitor.repositories.state import StateRepository
from ab_monitor.worker import Worker
from test_runtime_factory_domain import _config


def test_worker_startup_and_three_real_maintenance_rounds_never_pause_or_resume(tmp_path, monkeypatch):
    calls = []
    inventory = [{'hash': 'managed', 'name': 'Historical', 'state': 'pausedDL', 'progress': .1},
                 {'hash': 'user-paused', 'name': 'Manual', 'state': 'pausedDL', 'progress': .1}]
    monkeypatch.setattr(QbClient, 'pause', lambda self, hashes: calls.append(('pause', hashes)))
    monkeypatch.setattr(QbClient, 'resume', lambda self, hashes: calls.append(('resume', hashes)))
    monkeypatch.setattr(QbClient, 'torrents', lambda self: deepcopy(inventory))
    def qb_json(self, path):
        assert path == '/api/v2/torrents/info'
        return deepcopy(inventory)
    monkeypatch.setattr(QbClient, 'get_json', qb_json)
    monkeypatch.setattr(QbClient, 'preferences', lambda self: {'queueing_enabled': False})
    config = _config(tmp_path)
    repository = StateRepository(config.state_db)
    repository.initialize()
    raw_settings = {'services': {'stalled_download_scheduler_enabled': True,
                                'stalled_download_timeout_hours': 1,
                                'episode_queue_priority_enabled': False,
                                'duplicate_episode_cleanup_enabled': False,
                                'post_seed_transcode_enabled': False}}
    repository.save_settings(raw_settings)
    history = {'version': 1, 'paused': {'managed': {'phase': 'paused', 'paused_at': 1}}, 'status': 'yielding'}
    repository.set_cache('stalled_download_scheduler', 'state', history)
    historical_row = deepcopy(repository.get_cache_entry('stalled_download_scheduler', 'state'))
    worker = Worker(config)
    # Normal startup applies existing settings migrations/defaults. Reinsert
    # the historical true field to prove later stale settings cannot activate it.
    after_start = worker.runtime.repository.load_settings()
    after_start['services']['stalled_download_scheduler_enabled'] = True
    worker.runtime.repository.save_settings(after_start)
    try:
        assert not hasattr(worker, 'stalled_downloads')
        assert not hasattr(worker.runtime, 'stalled_downloads')
        assert worker.runtime.configuration.private_payload()['services']['stalled_download_scheduler_enabled'] is False
        assert 'stalled_downloads' not in [spec.name for spec in worker.maintenance_lane.specs]
        # Keep all other existing domain throttles active; actual registered
        # handlers still run, without unrelated external I/O or background scans.
        now = time.time()
        for name in ('last_prefetch', 'last_cache_cleanup', 'last_upload_cleanup', 'last_credits_prefetch',
                     'last_media_cover_prefetch', 'last_media_schedule', 'last_agent_follow_schedule',
                     'last_seeded_media_scan', 'last_pikpak_offload', 'last_backfill_schedule'):
            setattr(worker, name, now)
        for _ in range(3):
            worker.maintain()
            worker.maintenance_lane.join(2)
            assert not worker.maintenance_lane.alive()
            assert not worker.maintenance_lane.snapshot()['errors']
        report = worker.runtime.qb_queue_policy.read()
        assert report['legacy_managed_paused'] == [
            {'hash': 'managed', 'name': 'Historical', 'state': 'pausedDL', 'status': 'paused'}]
        assert calls == []
        assert worker.runtime.repository.get_cache_entry('stalled_download_scheduler', 'state') == historical_row
        assert worker.runtime.repository.load_settings() == after_start
        assert inventory[1]['state'] == 'pausedDL'
    finally:
        worker.shutdown(.1)
        worker.runtime.close()
        worker.runtime.repository.engine.dispose()
        repository.engine.dispose()
