"""Real sockets exercise opt-in persistent provider transport and its limits."""

import asyncio
import contextlib
import gzip
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from ab_monitor.outbound_proxy import AsyncPurposeClient, ProxyEndpoint
from ab_monitor.outbound_transport_pool import ConnectionPools, route_key, transport_manager


@pytest.fixture
def persistent_server():
    connections, requests = [], []

    class Server(ThreadingHTTPServer):
        def get_request(self):
            result = super().get_request()
            connections.append(result[1])
            return result

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            requests.append((self.path, dict(self.headers)))
            body = gzip.compress(b'{"ok":true}') if self.path.endswith("/gzip") else b'{"ok":true}'
            status = 302 if self.path.endswith("/redirect") else 200
            if self.path.endswith("/large"):
                body = b"x" * 4096
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            if self.path.endswith("/gzip"):
                self.send_header("Content-Encoding", "gzip")
            if status == 302:
                self.send_header("Location", "/ok")
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", connections, requests
    server.shutdown()
    server.server_close()
    thread.join()


def test_opt_in_provider_reuses_real_socket_and_keeps_gzip_and_redirect_contract(persistent_server):
    url, connections, requests = persistent_server

    async def run():
        async with AsyncPurposeClient(
            SimpleNamespace(proxy_config={"enabled": False}), "metadata", reuse_connections=True
        ) as client:
            first = await client.get(url + "/gzip")
            assert first.json() == {"ok": True}
            timing = first.extensions['aniplayer_thread_timing']
            assert set(timing) == {'queue_ms', 'work_ms'}
            assert all(value >= 0 for value in timing.values())
            redirected = await client.get(url + "/redirect")
            assert redirected.status_code == 302
            assert (await client.get(url + "/ok")).json() == {"ok": True}

    asyncio.run(run())
    assert len(requests) == 3
    assert len(connections) == 1, "each provider request still opened a new TCP connection"


def test_default_transport_keeps_existing_isolation(persistent_server):
    url, connections, _requests = persistent_server

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata") as client:
            await client.get(url + "/one")
            await client.get(url + "/two")

    asyncio.run(run())
    assert len(connections) == 2


def test_partial_oversized_body_is_discarded_without_poisoning_reused_transport(persistent_server):
    url, connections, _requests = persistent_server

    async def run():
        async with AsyncPurposeClient(
            SimpleNamespace(proxy_config={"enabled": False}), "metadata", reuse_connections=True, max_response_bytes=128
        ) as client:
            with pytest.raises(httpx.RequestError):
                await client.get(url + "/large")
            assert (await client.get(url + "/ok")).json() == {"ok": True}

    asyncio.run(run())
    assert len(connections) == 2


def test_persistent_client_close_blocks_new_requests(persistent_server):
    url, _connections, requests = persistent_server

    async def run():
        client = AsyncPurposeClient(
            SimpleNamespace(proxy_config={"enabled": False}), "metadata", reuse_connections=True
        )
        await client.get(url + "/ok")
        await client.aclose()
        await client.aclose()
        client.settings.proxy_config_provider = lambda: pytest.fail("configuration read after close")
        with pytest.raises(httpx.RequestError):
            await client.get(url + "/after-close")

    asyncio.run(run())
    assert len(requests) == 1


def test_proxy_credential_rotation_selects_a_new_socket_and_no_direct_fallback(persistent_server):
    import base64

    url, connections, requests = persistent_server
    port = int(url.rsplit(":", 1)[1])
    settings = SimpleNamespace(
        proxy_config={"enabled": True, "host": "127.0.0.1", "port": port, "username": "one", "password": "fixture-one"}
    )

    async def run():
        async with AsyncPurposeClient(settings, "metadata", reuse_connections=True, timeout=0.2) as client:
            await client.get("http://origin.example/first")
            await client.get("http://origin.example/second")
            settings.proxy_config.update(username="two", password="fixture-two")
            await client.get("http://origin.example/third")
            settings.proxy_config["port"] = 1
            with pytest.raises(httpx.RequestError):
                await client.get(url + "/must-not-bypass")

    asyncio.run(run())
    assert len(connections) == 2 and len(requests) == 3
    expected = ["one:fixture-one", "one:fixture-one", "two:fixture-two"]
    assert [dict((k.lower(), v) for k, v in headers.items())["proxy-authorization"] for _, headers in requests] == [
        "Basic " + base64.b64encode(value.encode()).decode() for value in expected
    ]


def test_origin_request_headers_are_not_retained_by_the_connection(persistent_server):
    url, connections, requests = persistent_server

    async def run():
        async with AsyncPurposeClient(
            SimpleNamespace(proxy_config={"enabled": False}), "metadata", reuse_connections=True
        ) as client:
            await client.get(url + "/first", headers={"Cookie": "fixture=a", "Authorization": "Bearer fixture-only"})
            await client.get(url + "/second")

    asyncio.run(run())
    assert len(connections) == 1
    second = {key.lower(): value for key, value in requests[1][1].items()}
    assert "cookie" not in second and "authorization" not in second


def test_retired_manager_and_shutdown_wait_for_the_last_borrower():
    class Manager:
        clears = 0

        def clear(self):
            self.clears += 1

    first, second = Manager(), Manager()
    owner = ConnectionPools()
    _manager, release_one = owner.acquire("first", lambda: first)
    _manager, release_two = owner.acquire("first", lambda: pytest.fail("duplicate manager"))
    _manager, release_three = owner.acquire("second", lambda: second)
    assert first.clears == 0
    release_one()
    release_one()
    assert first.clears == 0
    release_two()
    assert first.clears == 1
    owner.close()
    owner.close()
    assert second.clears == 0
    release_three()
    assert second.clears == 1
    with pytest.raises(urllib.error.URLError, match="closed"):
        owner.acquire("third", lambda: pytest.fail("created after shutdown"))


def test_route_identity_includes_ca_credentials_and_pinned_tls_authority():
    one = ProxyEndpoint("https://one:fixture@proxy.example:443", "CA fixture one")
    two = ProxyEndpoint(str(one), "CA fixture two")
    assert route_key(one, "target.example") != route_key(two, "target.example")
    assert route_key(one, "target.example") != route_key(one, "other.example")
    assert route_key(one, None) != route_key(ProxyEndpoint("https://two:fixture@proxy.example:443", one.ca_pem), None)
    assert "fixture" not in route_key(one, None)


def test_manager_creation_keeps_certificate_and_pinned_hostname_verification(monkeypatch):
    import ssl

    import urllib3

    seen = []
    monkeypatch.setattr(urllib3, "PoolManager", lambda **options: seen.append(options))
    transport_manager(None, "allowed.example", shared=True)
    assert seen[0]["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert seen[0]["ssl_context"].check_hostname
    assert seen[0]["cert_reqs"] == "CERT_REQUIRED"
    assert seen[0]["server_hostname"] == seen[0]["assert_hostname"] == "allowed.example"


def test_network_capability_adapter_forwards_opt_in_without_changing_metadata_route(persistent_server):
    from ab_monitor.integrations.capabilities import LegacyWebNetworkAdapter

    url, connections, requests = persistent_server

    async def run():
        adapter = LegacyWebNetworkAdapter(lambda: {"enabled": False})
        async with adapter.client("metadata", reuse_connections=True) as client:
            await client.get(url + "/one")
            await client.get(url + "/two")

    asyncio.run(run())
    assert len(connections) == 1 and len(requests) == 2
