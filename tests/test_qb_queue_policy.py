from copy import deepcopy
from types import SimpleNamespace

import pytest

FIELDS = {'queueing_enabled': True, 'dont_count_slow_torrents': False,
          'slow_torrent_dl_rate_threshold': 10, 'slow_torrent_ul_rate_threshold': 20,
          'slow_torrent_inactive_timer': 60}


def service_for(prefs=None, torrents=None, history=None):
    from ab_monitor.services.qb_queue_policy import QbQueuePolicyService
    state = {'prefs': dict(FIELDS if prefs is None else prefs), 'torrents': torrents or [], 'calls': []}
    def read_preferences():
        state['calls'].append(('read',))
        if state.get('prefs_failure'):
            raise RuntimeError('http://user:secret@example/private')
        return deepcopy(state['prefs'])
    def write_preferences(values):
        state['calls'].append(('write', values))
        if not state.get('ignore_write'):
            state['prefs'].update(values)
    def read_torrents():
        if state.get('inventory_failure'):
            raise RuntimeError('secret unavailable')
        return deepcopy(state['torrents'])
    historical = deepcopy(history or {'version': 1, 'paused': {}})
    repository = SimpleNamespace(get_cache_entry=lambda *_: {'value': historical},
                                 set_cache=lambda *_: pytest.fail('historical cache must remain readonly'))
    return QbQueuePolicyService(read_preferences, write_preferences, read_torrents, repository), state, historical


def test_read_filters_secrets_and_only_reports_supported_valid_fields():
    prefs = {**FIELDS, 'web_ui_password': 'secret', 'listen_port': 1234}
    service, state, _ = service_for(prefs)
    result = service.read()
    assert result['preferences'] == FIELDS
    assert result['supported_fields'] == list(FIELDS)
    assert result['queue_enabled'] is True
    assert 'secret' not in str(result)
    assert state['calls'] == [('read',)]
    service, _, _ = service_for({'queueing_enabled': 'true', 'slow_torrent_inactive_timer': True})
    assert service.read()['supported_fields'] == []
    assert service.read()['queue_enabled'] is None


def test_patch_posts_only_submitted_changed_values_and_reads_back():
    service, state, _ = service_for()
    result = service.update({'dont_count_slow_torrents': True, 'slow_torrent_inactive_timer': 75, 'queueing_enabled': True})
    assert state['calls'] == [('read',), ('write', {'dont_count_slow_torrents': True, 'slow_torrent_inactive_timer': 75}), ('read',)]
    assert result['preferences']['slow_torrent_inactive_timer'] == 75


@pytest.mark.parametrize('patch', [{}, {'max_active_downloads': 2}, {'queueing_enabled': 1},
                                 {'dont_count_slow_torrents': 'true'}, {'slow_torrent_inactive_timer': 0},
                                 {'slow_torrent_dl_rate_threshold': 1.5}, {'slow_torrent_ul_rate_threshold': True},
                                 {'slow_torrent_dl_rate_threshold': None}])
def test_invalid_patch_is_rejected_before_qb_access(patch):
    from ab_monitor.services.qb_queue_policy import QbQueuePolicyInvalid
    service, state, _ = service_for()
    with pytest.raises(QbQueuePolicyInvalid):
        service.update(patch)
    assert state['calls'] == []


def test_unsupported_and_unchanged_patch_never_posts():
    from ab_monitor.services.qb_queue_policy import QbQueuePolicyInvalid
    service, state, _ = service_for({'queueing_enabled': True})
    with pytest.raises(QbQueuePolicyInvalid):
        service.update({'dont_count_slow_torrents': True})
    with pytest.raises(QbQueuePolicyInvalid):
        service.update({'queueing_enabled': True})
    assert all(call[0] != 'write' for call in state['calls'])


def test_ignored_write_is_not_reported_as_success_and_errors_hide_secrets():
    from ab_monitor.services.qb_queue_policy import QbQueuePolicyUnavailable
    service, state, _ = service_for()
    state['ignore_write'] = True
    with pytest.raises(QbQueuePolicyUnavailable) as caught:
        service.update({'queueing_enabled': False})
    assert 'verification' in str(caught.value)
    state['prefs_failure'] = True
    with pytest.raises(QbQueuePolicyUnavailable) as caught:
        service.read()
    assert 'secret' not in str(caught.value)
    assert 'private' not in str(caught.value)


def test_historical_report_paused_stopped_running_unknown_and_no_cache_mutation():
    history = {'version': 1, 'paused': {key: {'paused_at': 1} for key in ['a', 'b', 'c', 'd', 'gone', 'done']}}
    torrents = [{'hash': 'a', 'name': 'rare', 'state': 'pausedDL', 'progress': .1},
                {'hash': 'b', 'name': 'stopped', 'state': 'stoppedDL', 'progress': 0},
                {'hash': 'c', 'name': 'running', 'state': 'stalledDL', 'progress': .2},
                {'hash': 'd', 'name': 'uncertain', 'state': 'unknown', 'progress': .5},
                {'hash': 'done', 'state': 'uploading', 'progress': 1}]
    service, state, historical = service_for(torrents=torrents, history=history)
    result = service.read()
    assert [(row['hash'], row['status']) for row in result['legacy_managed_paused']] == [('a', 'paused'), ('b', 'paused'), ('c', 'running'), ('d', 'unknown')]
    assert result['legacy_query_status'] == 'available'
    assert historical == history
    state['inventory_failure'] = True
    result = service.read()
    assert result['legacy_query_status'] == 'unavailable'
    assert len(result['legacy_managed_paused']) == 6
    assert all(row['status'] == 'unknown' for row in result['legacy_managed_paused'])
    assert historical == history


def test_invalid_inventory_is_unknown_and_missing_progress_not_proven_complete():
    service, state, _ = service_for(history={'paused': {'a': {}}})
    state['torrents'] = {'error': 'secret'}
    assert service.read()['legacy_query_status'] == 'unavailable'
    state['torrents'] = [{'hash': 'a', 'state': 'uploading'}]
    assert service.read()['legacy_managed_paused'][0]['status'] == 'unknown'


def test_almost_complete_owned_torrent_is_not_discarded_as_completed():
    service, _, _ = service_for(history={'paused': {'rare': {}}},
                               torrents=[{'hash': 'rare', 'state': 'pausedDL', 'progress': .999999}])
    assert service.read()['legacy_managed_paused'][0]['status'] == 'paused'


def test_real_zero_thresholds_are_supported_on_read_but_only_positive_writes_are_allowed():
    from ab_monitor.services.qb_queue_policy import QbQueuePolicyInvalid
    preferences = {**FIELDS, 'slow_torrent_dl_rate_threshold': 0,
                   'slow_torrent_ul_rate_threshold': 0, 'slow_torrent_inactive_timer': 0}
    service, state, _ = service_for(preferences)
    initial = service.read()
    assert initial['preferences'] == preferences
    assert initial['supported_fields'] == list(FIELDS)
    assert initial['queue_enabled'] is True
    result = service.update({'slow_torrent_dl_rate_threshold': 25})
    assert result['preferences'] == {**preferences, 'slow_torrent_dl_rate_threshold': 25}
    assert [call for call in state['calls'] if call[0] == 'write'] == [
        ('write', {'slow_torrent_dl_rate_threshold': 25})]
    before = deepcopy(state['calls'])
    for field in FIELDS.keys() - {'queueing_enabled', 'dont_count_slow_torrents'}:
        with pytest.raises(QbQueuePolicyInvalid):
            service.update({field: 0})
    assert state['calls'] == before
