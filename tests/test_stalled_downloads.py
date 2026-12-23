"""The retired scheduler cannot mutate qB or its historical ownership ledger."""
from copy import deepcopy
from types import SimpleNamespace

from ab_monitor.services.stalled_downloads import StalledDownloadScheduler


def test_retired_scheduler_ignores_true_flag_and_preserves_exact_history():
    history = {'version': 1, 'paused': {'rare': {'phase': 'paused', 'paused_at': 1}}, 'status': 'yielding'}
    calls = []
    repository = SimpleNamespace(get_cache_entry=lambda *_: {'ts': 7, 'value': history},
                                 set_cache=lambda *args, **kwargs: calls.append(('cache', args)),
                                 record_audit=lambda *args: calls.append(('audit', args)))
    qb = SimpleNamespace(torrents=lambda: [{'hash': 'rare', 'state': 'pausedDL', 'progress': .1}],
                         server_state=lambda: {'connection_status': 'connected'},
                         pause=lambda value: calls.append(('pause', value)),
                         resume=lambda value: calls.append(('resume', value)))
    config = SimpleNamespace(private_payload=lambda: {'services': {'stalled_download_scheduler_enabled': True}})
    service = StalledDownloadScheduler(SimpleNamespace(repository=repository, stalled_downloads=SimpleNamespace(qb=qb, configuration=config)))
    before = deepcopy(history)
    result = service.run_once()
    assert calls == []
    assert history == before
    assert result['status'] == 'retired'
    assert result['paused_now'] == result['resumed_now'] == 0


def test_retired_scheduler_does_not_require_download_control_capability():
    service = StalledDownloadScheduler(SimpleNamespace())
    assert service.run_once()['status'] == 'retired'
    assert service.settings()[0] is False
