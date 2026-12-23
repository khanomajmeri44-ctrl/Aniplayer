import json
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.configuration.service import build_test_ai_settings
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for, identity_for


def make_app(tmp_path):
    return create_app(AppConfig(root_dir=tmp_path, legacy_module=Path(__file__).resolve().parents[1] / 'ab_bangumi_monitor.py', state_db=tmp_path / 'state.db', frontend_dist=tmp_path / 'frontend-dist', upload_dir=tmp_path / 'uploads', app_releases_dir=tmp_path / 'app-releases', host='127.0.0.1', port=0, public_https=False, worker_poll_seconds=.25, worker_concurrency=2))


def test_config_api_persists_masks_and_reloads(tmp_path, monkeypatch):
    monkeypatch.setenv('AB_MONITOR_PROXY', 'http://old:secret@127.0.0.1:1234')
    with TestClient(make_app(tmp_path)) as client:
        assert client.get('/api/v1/settings/proxy').status_code == 401
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'}).status_code == 200
        initial = client.get('/api/v1/settings/proxy')
        assert initial.status_code == 200
        assert initial.json()['enabled'] is False
        value = {'enabled': True, 'protocol': 'socks5', 'host': 'proxy.example', 'port': 1080, 'username': 'user', 'password': 'synthetic-secret', 'ai_domains': {'a.example': True}}
        saved = client.put('/api/v1/settings/proxy', json=value)
        assert saved.status_code == 200
        assert saved.json()['password_set'] is True
        assert 'synthetic-secret' not in saved.text
        assert 'synthetic-secret' not in json.dumps(client.get('/api/settings').json())
        version = saved.json()['version']
        assert client.put('/api/v1/settings/proxy', json={'port': 0}).status_code == 422
        assert client.get('/api/v1/settings/proxy').json()['version'] == version
        assert client.put('/api/v1/settings/proxy', json={'password': ''}).json()['password_set'] is True
        assert client.post('/api/v1/server/proxy', json={'enabled': True}).status_code == 410
        assert client.get('/api/v1/server/proxy').json()['running'] is False
    with TestClient(make_app(tmp_path)) as client:
        assert client.post('/api/auth/login', json={'username': 'owner', 'password': 'synthetic-password'}).status_code == 200
        cfg = client.get('/api/v1/settings/proxy').json()
        assert cfg['host'] == 'proxy.example'
        assert cfg['password_set'] is True
        assert cfg['ai_domains'] == {'a.example': True}


def test_webui_save_applies_immediately_without_worker_or_restart(tmp_path):
    from ab_monitor.outbound_proxy import proxy_for

    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        saved = client.put('/api/v1/settings/proxy', json={
            'enabled': True, 'protocol': 'http', 'host': 'proxy.example', 'port': 8080,
        })
        assert saved.status_code == 200
        runtime = client.app.state.runtime
        view = graph_for(runtime).settings
        expected = 'http://proxy.example:8080'
        # WebUI 保存即生效: 不依赖 worker tick、重启或环境变量。
        assert str(proxy_for(view, 'mikan', 'https://mikanani.me/')) == expected
        assert str(runtime.web_network.proxy('mikan')) == expected
        assert proxy_for(view, 'general', 'https://mikanani.me/') is None


def test_webui_save_routes_real_request_through_proxy(tmp_path):
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[str] = []

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = b'ok'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with TestClient(make_app(tmp_path)) as client:
            client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
            saved = client.put('/api/v1/settings/proxy', json={
                'enabled': True, 'protocol': 'http', 'host': '127.0.0.1', 'port': server.server_port,
            })
            assert saved.status_code == 200
            runtime = client.app.state.runtime

            async def fetch():
                async with runtime.web_network.client('mikan', timeout=5) as purpose:
                    response = await purpose.get('http://origin.example/episode')
                    assert response.status_code == 200
                    assert response.content == b'ok'

            asyncio.run(fetch())
            assert seen == ['http://origin.example/episode']
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_import_is_explicit_secret_stays_server_side_and_tests_do_not_save(tmp_path, monkeypatch):
    from ab_monitor.outbound_proxy import CONFIG_KEY
    from ab_monitor.services import proxy_settings
    monkeypatch.setenv('AB_MONITOR_PROXY', 'socks5://user:old-secret@proxy.example:1080')
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        imported = client.post('/api/v1/settings/proxy/import-legacy', json={})
        assert imported.status_code == 200
        assert 'old-secret' not in imported.text
        assert imported.json()['password_set']
        assert client.get('/api/v1/settings/proxy').json()['host'] == ''
        result = client.put('/api/v1/settings/proxy', json={'import_token': imported.json()['import_token'], 'enabled': True})
        assert result.status_code == 200
        store = graph_for(client.app.state.runtime).app_settings
        assert store.private_payload()['services'][CONFIG_KEY]['password'] == 'old-secret'
        version = result.json()['version']
        class NoConnection:
            def __init__(self, *args):
                pass
            def open(self, *args, **kwargs):
                import urllib.error
                raise urllib.error.URLError('unreachable')
        monkeypatch.setattr(proxy_settings, 'TransportOpener', NoConnection)
        tested = client.post('/api/v1/settings/proxy/test', json={'host': 'draft.example', 'target': 'mikan'})
        assert tested.status_code == 200
        assert tested.json()['result']['stage'] == 'connection'
        after = client.get('/api/v1/settings/proxy').json()
        assert after['host'] == 'proxy.example'
        assert after['version'] == version
        assert client.post('/api/v1/settings/proxy/test', json={'target': 'http://127.0.0.1/'}).status_code == 422
        assert client.post('/api/v1/settings/proxy/test', json={'target': []}).status_code == 422
        assert client.get('/api/v1/media/image', params={'url': 'http://127.0.0.1/private', 'purpose': 'mikan'}).status_code == 502


def test_existing_worker_runtime_reads_new_config_and_ai_domains_stay_stable(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        rt = client.app.state.runtime
        worker = build_runtime(rt.config, compatibility=False)
        try:
            assert worker.web_network.proxy('mikan') is None
            cfg = {'enabled': True, 'host': 'proxy.example', 'port': 8080, 'ai_domains': {'models.example': True}}
            assert client.put('/api/v1/settings/proxy', json=cfg).status_code == 200
            # 代理配置带秒级 TTL 缓存; worker 进程经由 tick 的
            # refresh_proxy_configuration 感知变更(生产轮询路径), 这里走同一入口。
            worker.tmdb.network.refresh()
            assert worker.web_network.proxy('mikan') == 'http://proxy.example:8080'
            # AI provider order/model changes must not reset a hostname selection.
            settings = rt.repository.load_settings()
            settings['ai']['providers'] = [
                {'id': 'a', 'base_url': 'https://MODELS.example/v1', 'model': 'one'},
                {'id': 'b', 'base_url': 'https://models.example/v2', 'model': 'two'},
                {'id': 'c', 'base_url': 'https://new.example/v1', 'model': 'three'},
            ]
            rt.repository.save_settings(settings)
            public = client.get('/api/v1/settings/proxy').json()
            assert len(public['ai_domain_options']) == 2
            assert public['ai_domains'] == {'models.example': True}
            settings['ai']['providers'].reverse()
            settings['ai']['providers'][1]['model'] = 'changed'
            rt.repository.save_settings(settings)
            assert client.get('/api/v1/settings/proxy').json()['ai_domains'] == {'models.example': True}
            assert client.put('/api/v1/settings/proxy', json={'enabled': False}).status_code == 200
            worker.tmdb.network.refresh()
            assert worker.web_network.proxy('mikan') is None
        finally:
            worker.close()


def test_per_ai_proxy_requires_enabled_server_and_survives_reorder(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        cards = [
            {'id': 'a', 'base_url': 'https://same.example/v1', 'model': 'a', 'api_key': 'synthetic-a', 'use_proxy': True},
            {'id': 'b', 'base_url': 'https://same.example/v1', 'model': 'b', 'api_key': 'synthetic-b', 'use_proxy': False},
        ]
        assert not client.get('/api/v1/settings/proxy').json()['can_enable_ai_proxy']
        assert client.post('/api/settings', json={'ai': {'providers': cards}}).status_code in {400, 422}
        assert client.put('/api/v1/settings/proxy', json={'enabled': True, 'host': 'proxy.example', 'port': 8080}).status_code == 200
        assert client.get('/api/v1/settings/proxy').json()['can_enable_ai_proxy']
        general = client.get('/api/settings').json()
        assert general['ai']['proxy_available'] is True
        assert 'outbound_proxy_config' not in general['services']
        assert client.post('/api/settings', json={'ai': {'providers': cards}}).status_code == 200
        cards = client.get('/api/settings').json()['ai']['providers']
        cards.reverse()
        assert client.post('/api/settings', json={'ai': {'providers': cards}}).status_code == 200
        saved = client.get('/api/settings').json()['ai']['providers']
        assert [(x['id'], x['use_proxy']) for x in saved] == [('b', False), ('a', True)]
        assert client.put('/api/v1/settings/proxy', json={'enabled': False}).status_code == 200
        # Existing choice can be retained while off, but a new choice cannot be enabled.
        assert client.post('/api/settings', json={'ai': {'providers': saved}}).status_code == 200
        saved[0]['use_proxy'] = True
        assert client.post('/api/settings', json={'ai': {'providers': saved}}).status_code in {400, 422}


def test_ai_draft_uses_real_runtime_validator_and_minimal_state_for_settings_manager(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        client.post('/api/auth/setup', json={'username': 'owner', 'password': 'synthetic-password'})
        client.put('/api/v1/settings/proxy', json={'enabled': True, 'host': 'proxy.example', 'port': 8080})
        rt = client.app.state.runtime
        before = rt.repository.load_settings()
        drafted = build_test_ai_settings(before, {'ai': {'providers': [
            {'id': 'draft', 'base_url': 'https://model.example/v1', 'model': 'draft', 'api_key': 'synthetic', 'use_proxy': True},
        ]}})
        assert drafted['ai']['providers'][0]['use_proxy'] is True
        assert rt.repository.load_settings() == before
        identity_for(rt).create_user('manager', 'manager-password', ['settings.manage'])
        client.post('/api/auth/logout')
        assert client.post('/api/auth/login', json={'username': 'manager', 'password': 'manager-password'}).status_code == 200
        assert client.get('/api/v1/settings/proxy').status_code == 403
        general = client.get('/api/settings')
        assert general.status_code == 200
        assert general.json()['ai']['proxy_available'] is True
        assert 'outbound_proxy_config' not in general.json()['services']
