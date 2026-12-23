import json
from pathlib import Path

from fastapi.testclient import TestClient
from runtime_test_support import graph_for, identity_for
from test_proxy_settings_api import make_app

PATH = '/api/v1/settings/qb/queue-policy'
VALUES = {'queueing_enabled': True, 'dont_count_slow_torrents': False,
          'slow_torrent_dl_rate_threshold': 10, 'slow_torrent_ul_rate_threshold': 20,
          'slow_torrent_inactive_timer': 60}


def connect_fake(client, monkeypatch):
    qb = graph_for(client.app.state.runtime).clients.qb
    prefs, calls = dict(VALUES), []
    def read(path):
        calls.append(('get', path))
        if path == '/api/v2/app/preferences':
            return {**prefs, 'web_ui_password': 'synthetic-secret'}
        if path == '/api/v2/torrents/info':
            return []
        raise AssertionError(path)
    def post(path, fields):
        calls.append(('post', path, fields))
        assert set(fields) == {'json'}
        prefs.update(json.loads(fields['json']))
        return ''
    monkeypatch.setattr(qb, 'get_json', read)
    monkeypatch.setattr(qb, 'post_form', post)
    return prefs, calls


def test_real_router_auth_permission_origin_strict_validation_and_wire_protocol(tmp_path: Path, monkeypatch):
    with TestClient(make_app(tmp_path)) as client:
        assert client.get(PATH).status_code == 401
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        prefs, calls = connect_fake(client, monkeypatch)
        before = client.app.state.runtime.repository.load_settings()
        result = client.get(PATH)
        assert result.status_code == 200
        assert result.json()['preferences'] == VALUES
        assert 'synthetic-secret' not in result.text
        assert client.put(PATH, json={'queueing_enabled': False}, headers={'origin': 'https://evil.example'}).status_code == 403
        for body in ({}, {'queueing_enabled': 1}, {'slow_torrent_dl_rate_threshold': True}, {'web_ui_password': 'no'}, []):
            assert client.put(PATH, json=body).status_code == 422
        result = client.put(PATH, json={'dont_count_slow_torrents': True})
        assert result.status_code == 200
        assert prefs['dont_count_slow_torrents'] is True
        posts = [call for call in calls if call[0] == 'post']
        assert posts == [('post', '/api/v2/app/setPreferences', {'json': '{"dont_count_slow_torrents":true}'})]
        assert client.app.state.runtime.repository.load_settings() == before
        assert not hasattr(client.app.state.runtime, 'stalled_downloads')
        identity_for(client.app.state.runtime).create_user('viewer', 'viewer-password', ['monitor.view'])
        identity_for(client.app.state.runtime).create_user('manager', 'manager-password', ['settings.manage'])
        client.post('/api/auth/logout')
        client.post('/api/auth/login', json={'username': 'viewer', 'password': 'viewer-password'})
        assert client.get(PATH).status_code == 403
        assert client.put(PATH, json={'queueing_enabled': False}).status_code == 403
        client.post('/api/auth/logout')
        client.post('/api/auth/login', json={'username': 'manager', 'password': 'manager-password'})
        assert client.get(PATH).status_code == 200
        assert client.put(PATH, json={'queueing_enabled': False}).status_code == 200


def test_upstream_failure_is_sanitized_and_legacy_unknown_report_is_included(tmp_path, monkeypatch):
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        repo = client.app.state.runtime.repository
        historical = {'version': 1, 'paused': {'rare': {'phase': 'paused'}}}
        repo.set_cache('stalled_download_scheduler', 'state', historical)
        def unavailable(*args):
            raise RuntimeError('http://user:synthetic-secret@internal/private')
        monkeypatch.setattr(graph_for(client.app.state.runtime).clients.qb, 'get_json', unavailable)
        result = client.get(PATH)
        assert result.status_code == 502
        assert 'synthetic-secret' not in result.text and 'internal' not in result.text
        assert result.json()['detail']['legacy_query_status'] == 'unavailable'
        assert result.json()['detail']['legacy_managed_paused'][0]['status'] == 'unknown'
        assert repo.get_cache_entry('stalled_download_scheduler', 'state')['value'] == historical
