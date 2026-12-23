import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ab_monitor import outbound_proxy as outbound


@pytest.fixture
def server():
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            length = int(self.headers.get('Content-Length') or 0)
            if length:
                self.rfile.read(length)
            if self.path.endswith('/empty-redirect'):
                self.send_response(302)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if self.path.endswith('/redirect'):
                self.send_response(302)
                self.send_header('Location', 'http://different.example/end')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if self.path.endswith('/private-redirect'):
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{self.server.server_port}/end')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            body = b'proxied'
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_port, seen
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_transport_http_proxy_and_redirect_keep_route(server, monkeypatch):
    assert hasattr(outbound, 'TransportOpener'), 'protocol transport is missing'
    port, seen = server
    monkeypatch.setenv('NO_PROXY', '*')
    opener = outbound.TransportOpener(outbound.ProxyEndpoint(f'http://u:p@127.0.0.1:{port}'))
    with opener.open('http://origin.example/redirect') as response:
        assert response.read() == b'proxied'
    assert [x[0] for x in seen] == ['http://origin.example/redirect', 'http://different.example/end']
    assert all(x[1]['Proxy-Authorization'] == 'Basic dTpw' for x in seen)


def test_transport_rejects_credential_redirect(server):
    assert hasattr(outbound, 'TransportOpener'), 'protocol transport is missing'
    port, seen = server
    opener = outbound.TransportOpener(outbound.ProxyEndpoint(f'http://127.0.0.1:{port}'))
    with pytest.raises(urllib.error.HTTPError):
        opener.open(urllib.request.Request('http://origin.example/redirect', headers={'Api-Key': 'secret'}))
    assert len(seen) == 1


def test_public_redirect_cannot_switch_to_private_target(server, monkeypatch):
    port, seen = server
    monkeypatch.setattr(outbound, '_is_public_host', lambda host: host == 'origin.example')
    opener = outbound.TransportOpener(outbound.ProxyEndpoint(f'http://127.0.0.1:{port}'))
    with pytest.raises(urllib.error.HTTPError, match='公网'):
        opener.open('http://origin.example/private-redirect')
    assert [item[0] for item in seen] == ['http://origin.example/private-redirect']


def test_redirect_without_location_is_an_error(server):
    port, seen = server
    opener = outbound.TransportOpener(outbound.ProxyEndpoint(f'http://127.0.0.1:{port}'))
    with pytest.raises(urllib.error.HTTPError):
        opener.open('http://origin.example/empty-redirect')
    assert [item[0] for item in seen] == ['http://origin.example/empty-redirect']


def test_invalid_or_failed_proxy_never_directs(server):
    assert hasattr(outbound, 'TransportOpener'), 'protocol transport is missing'
    port, seen = server
    with pytest.raises(urllib.error.URLError):
        outbound.TransportOpener(outbound.ProxyEndpoint('http://127.0.0.1:1')).open(f'http://127.0.0.1:{port}/', timeout=.1)
    assert seen == []


def test_ipv6_pinned_host_header_keeps_brackets(server):
    port, seen = server
    opener = outbound.TransportOpener(f'http://127.0.0.1:{port}', follow_redirects=False,
                                     pinned_ip='2606:4700::1111', real_host='2606:4700::1111')
    with opener.open('http://[2606:4700::1111]/') as response:
        assert response.read() == b'proxied'
    assert seen[0][1]['Host'] == '[2606:4700::1111]'
    assert seen[0][0] == 'http://[2606:4700::1111]/'


def test_async_metadata_adapter_keeps_route_and_json(server):
    import asyncio
    from types import SimpleNamespace

    port, seen = server
    settings = SimpleNamespace(proxy_config={"enabled": True, "host": "127.0.0.1", "port": port})
    async def run():
        async with outbound.AsyncPurposeClient(settings, 'metadata') as client:
            response = await client.request('GET', 'http://metadata.example/resource', json={'query': 'test'})
            assert response.content == b'proxied'
    asyncio.run(run())
    assert seen[0][0] == 'http://metadata.example/resource'
    assert {k.lower(): v for k, v in seen[0][1].items()}['content-type'] == 'application/json'


def test_async_adapter_preserves_httpx_network_error_contract():
    import asyncio
    from types import SimpleNamespace

    import httpx
    settings = SimpleNamespace(proxy_config={"enabled": True, "host": "127.0.0.1", "port": 1})
    async def run():
        async with outbound.AsyncPurposeClient(settings, 'metadata', timeout=.1) as client:
            with pytest.raises(httpx.RequestError):
                await client.get('https://unreachable.example')
    asyncio.run(run())


def test_async_error_does_not_echo_query_tokens():
    import asyncio
    from types import SimpleNamespace

    import httpx
    settings = SimpleNamespace(proxy_config={"enabled": True, "host": "127.0.0.1", "port": 1})
    async def run():
        async with outbound.AsyncPurposeClient(settings, 'metadata', timeout=.1) as client:
            with pytest.raises(httpx.RequestError) as error:
                await client.get('https://unreachable.example/path?token=synthetic-secret')
            assert 'synthetic-secret' not in str(error.value)
            assert 'synthetic-secret' not in str(error.value.request.url)
    asyncio.run(run())
