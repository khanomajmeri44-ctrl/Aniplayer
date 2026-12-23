"""Regression coverage for persisted, authenticated, fail-closed proxy routing."""
import io
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ab_monitor.playback.subtitle_providers import OpenSubtitlesProvider
from ab_monitor.repositories.state import StateRepository
from legacy_test_support import sqlite_settings_store

import ab_bangumi_monitor as core


def test_sqlite_proxy_roundtrip_and_redaction(tmp_path):
    repo = StateRepository(tmp_path / 'state.db')
    repo.initialize()
    module = SimpleNamespace(_modern_original_settings_store=core.AppSettingsStore)
    store = sqlite_settings_store(module, repo, tmp_path / 'settings.json')
    values = {'builtin_proxy_enabled': True, 'builtin_proxy_port': 7999,
              'builtin_proxy_allow_lan': True, 'builtin_proxy_auth_user': 'test-user',
              'builtin_proxy_auth_password': 'test-password',
              'builtin_proxy_filtered_upstream_hosts': ['blocked.example'],
              'builtin_proxy_use_for_app': True}
    store.patch_services(values)
    other = sqlite_settings_store(module, repo, tmp_path / 'settings.json')
    assert values.items() <= other.private_payload()['services'].items()
    public = other.public_payload()['services']
    assert 'builtin_proxy_auth_password' not in public
    assert public['builtin_proxy_auth_password_set'] is True


def make_monitor(tmp_path, services, ai=None):
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.settings = core.Settings.from_env()
    monitor.app_settings = core.AppSettingsStore(tmp_path / 'settings.json')
    monitor.app_settings.data['services'].update(services)
    monitor.app_settings.data['ai'].update(ai or {})
    monitor.cache = Mock()
    monitor._build_configuration_service()
    return monitor


def test_legacy_route_and_environment_are_not_implicitly_activated(tmp_path, monkeypatch):
    monkeypatch.setenv('AB_MONITOR_PROXY', 'http://external.example:7890')
    monitor = make_monitor(tmp_path, {'builtin_proxy_enabled': True, 'builtin_proxy_use_for_app': True}, {'ai_via_builtin_proxy': True})
    monitor.apply_service_settings()
    assert monitor.settings.outbound_proxy is None
    assert monitor.settings.ai_proxy is None
    assert core.proxy_for(monitor.settings, 'mikan') is None


def test_ai_selected_proxy_never_attempts_direct():
    client = core.OpenAICompatClient({'ai': {'api_key': 'secret'}}, 'http://127.0.0.1:7999')
    client.opener = Mock()
    client.opener.open.side_effect = urllib.error.URLError('proxy unavailable')
    client.direct_opener = Mock()
    with pytest.raises(urllib.error.URLError):
        client._request_chat({})
    client.direct_opener.open.assert_not_called()


def test_ai_http_error_logs_do_not_echo_sensitive_body(caplog):
    client = core.OpenAICompatClient({'ai': {'api_key': 'secret'}})
    client.opener = Mock()
    client.opener.open.side_effect = urllib.error.HTTPError('https://example', 400, 'bad', {}, io.BytesIO(b'secret temperature'))
    with pytest.raises(ValueError, match='unsupported_parameter=temperature'):
        client._request_chat({})
    assert 'secret' not in caplog.text


def test_refresh_rebuilds_cached_outbound_clients(tmp_path, monkeypatch):
    monitor = make_monitor(tmp_path, {})
    monitor.cache = Mock()
    for name in ('BangumiClient', 'RssClient', 'MikanClient', 'QbClient'):
        monkeypatch.setattr(core, name, Mock())
    monitor.refresh_runtime_clients()
    core.BangumiClient.assert_called_once_with(monitor.settings, monitor.cache)
    core.RssClient.assert_called_once_with(monitor.settings, monitor.cache)
    core.MikanClient.assert_called_once_with(monitor.settings, monitor.cache, monitor.bgm)


def test_fallback_credentials_never_enter_a_subprocess(tmp_path, monkeypatch):
    monitor = make_monitor(tmp_path, {core.CONFIG_KEY: {'enabled': True, 'protocol': 'http', 'host': '127.0.0.1', 'port': 1, 'username': 'u', 'password': 'proxy-secret'}})
    monitor.apply_service_settings()
    run = Mock()
    monkeypatch.setattr(core.subprocess, 'run', run)
    provider = OpenSubtitlesProvider(transport=lambda: core.build_purpose_opener(monitor.settings, 'opensubtitles'))
    with pytest.raises(urllib.error.URLError) as error:
        provider.raw_request('https://example/?token=url-secret', {'Api-Key': 'api-secret'}, data=b'body-secret')
    assert 'secret' not in str(error.value)
    run.assert_not_called()


@pytest.mark.parametrize('scheme', ['http', 'https'])
def test_authenticated_proxy_used_even_with_no_proxy(tmp_path, monkeypatch, scheme):
    import base64
    import http.server
    import threading
    seen = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_CONNECT(self):
            seen.append((self.command, self.headers.get('Proxy-Authorization')))
            self.send_error(502)
        def do_GET(self):
            seen.append((self.command, self.headers.get('Proxy-Authorization')))
            self.send_error(502)
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('no_proxy', '*')
    try:
        proxy = f'http://u%3A%40:p%2F%40@127.0.0.1:{server.server_port}'
        opener = core.build_outbound_opener(proxy)
        with pytest.raises(urllib.error.URLError):
            opener.open(f'{scheme}://target.invalid/', timeout=2)
        assert seen == [('CONNECT' if scheme == 'https' else 'GET',
                         'Basic ' + base64.b64encode(b'u:@:p/@').decode())]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_bangumi_proxy_failure_never_falls_back_direct():
    settings = core.Settings.from_env()
    settings.outbound_proxy = 'http://127.0.0.1:7999'
    settings.bgm_retries = 1
    client = core.BangumiClient(settings, Mock())
    client.opener = Mock()
    client.opener.open.side_effect = urllib.error.URLError('proxy unavailable')
    client.direct_opener = Mock()
    with pytest.raises(urllib.error.URLError):
        client.request_json('GET', '/test')
    client.direct_opener.open.assert_not_called()


def test_curl_private_config_still_transfers_headers_and_body(tmp_path, monkeypatch):
    import http.server
    import shutil
    import threading
    if not shutil.which('curl'):
        pytest.skip('curl unavailable')
    seen = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.headers.get('Api-Key'), self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monitor = make_monitor(tmp_path, {})
        monitor.settings.outbound_proxy = None
        monkeypatch.setenv('http_proxy', 'http://invalid:1')
        provider = OpenSubtitlesProvider(transport=lambda: core.build_purpose_opener(monitor.settings, 'opensubtitles'))
        response = provider.raw_request(f'http://127.0.0.1:{server.server_port}/',
                                             {'Api-Key': 'private"key\\literal'}, data=b'private body\x00')
        assert response == b'{"ok":true}'
        assert seen == [('private"key\\literal', b'private body\x00')]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('header', ['Authorization', 'Api-Key'])
def test_credentialed_redirect_cannot_change_origin(header):
    import urllib.request
    opener = core.build_outbound_opener(None)
    redirect = next(handler for handler in opener.handlers if isinstance(handler, urllib.request.HTTPRedirectHandler))
    request = urllib.request.Request('https://api.example.test/data', headers={header: 'synthetic-secret'})
    with pytest.raises(urllib.error.HTTPError):
        redirect.redirect_request(request, None, 302, 'redirect', {}, 'https://other.example.test/data')


def test_https_redirect_cannot_downgrade_transport():
    import urllib.request
    opener = core.build_outbound_opener(None)
    redirect = next(handler for handler in opener.handlers if isinstance(handler, urllib.request.HTTPRedirectHandler))
    request = urllib.request.Request('https://example.test/data')
    with pytest.raises(urllib.error.HTTPError):
        redirect.redirect_request(request, None, 302, 'redirect', {}, 'http://example.test/data')


def test_old_selected_listener_is_not_used_for_egress(tmp_path):
    monitor = make_monitor(tmp_path, {'builtin_proxy_enabled': False, 'builtin_proxy_use_for_app': True}, {'ai_via_builtin_proxy': True})
    monitor.apply_service_settings()
    assert core.proxy_for(monitor.settings, 'mikan') is None
    assert monitor.settings.outbound_proxy is None
