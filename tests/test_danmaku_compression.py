"""Real loopback transport verifies decoded limits and gzip negotiation."""
import asyncio
import gzip
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from ab_monitor.danmaku_timing import danmaku_trace
from ab_monitor.integrations.dandanplay import DandanplayClient, DandanplayConfig
from ab_monitor.outbound_proxy import AsyncPurposeClient


@pytest.fixture
def compressed_server():
    payload = {"comments": [{"cid": 7, "p": "1,1,16777215,user", "m": "hello" * 400}]}
    decoded = json.dumps(payload).encode()
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            compressed = self.path.startswith("/forced") or "gzip" in self.headers.get("Accept-Encoding", "")
            body = gzip.compress(decoded) if compressed else decoded
            if self.path.startswith("/forced-invalid"):
                body = b"invalid gzip body"
            received.append({"bytes": len(body), "compressed": compressed})
            status = 403 if self.path.startswith("/forced-error") else 302 if self.path.startswith("/forced-redirect") else 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if compressed:
                self.send_header("Content-Encoding", "gzip")
            if status == 302:
                self.send_header("Location", "https://cas2.dandanplay.net/comments/7")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", payload, decoded, received
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.mark.parametrize("path,status", [("/forced", 200), ("/forced-error", 403), ("/forced-redirect", 302), ("/plain", 200)])
def test_real_transport_returns_decoded_json_once_including_http_errors(compressed_server, path, status):
    url, payload, decoded, received = compressed_server

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata", follow_redirects=False) as client:
            response = await client.get(url + path)
            assert response.status_code == status
            assert response.json() == payload
            assert response.content == decoded
            assert int(response.headers["content-length"]) == len(decoded)
            assert "content-encoding" not in response.headers
            assert response.extensions["aniplayer_wire_bytes"] == received[0]["bytes"]

    asyncio.run(run())


def test_gzip_limit_counts_expanded_body(compressed_server):
    url, _, _, _ = compressed_server

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata", max_response_bytes=512) as client:
            with pytest.raises(httpx.RequestError, match="安全大小限制"):
                await client.get(url + "/forced")
            # A rejected compressed body must not poison the next request.
            client.max_response_bytes = 4096
            assert (await client.get(url + "/plain")).json()["comments"][0]["cid"] == 7

    asyncio.run(run())


def test_malformed_gzip_preserves_network_error_contract_and_next_request(compressed_server):
    url, payload, _, _ = compressed_server

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata") as client:
            with pytest.raises(httpx.RequestError):
                await client.get(url + "/forced-invalid")
            assert (await client.get(url + "/forced")).json() == payload

    asyncio.run(run())


def test_real_danmaku_client_negotiates_smaller_wire_body(compressed_server):
    url, payload, decoded, received = compressed_server

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata", follow_redirects=False) as client:
            config = DandanplayConfig(True, "fixture-app", ("fixture-secret",), "", "1.0", base_url=url)
            assert await DandanplayClient(client, config).comments(7) == payload

    asyncio.run(run())
    assert received == [{"bytes": len(gzip.compress(decoded)), "compressed": True}]
    assert received[0]["bytes"] < len(decoded) // 4


def test_cdn_requests_compression_without_forwarding_signatures():
    requests = []
    payload = b'{"comments":[{"cid":7}]}'

    def respond(request):
        requests.append(request)
        if request.url.host == "api.dandanplay.net":
            return httpx.Response(302, headers={"Location": "https://cas2.dandanplay.net/comments/7"})
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=gzip.compress(payload))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=False) as client:
            config = DandanplayConfig(True, "fixture-app", ("fixture-secret",), "", "1.0")
            assert await DandanplayClient(client, config).comments(7) == {"comments": [{"cid": 7}]}

    asyncio.run(run())
    assert all(request.headers["accept-encoding"] == "gzip" for request in requests)
    assert "x-signature" in requests[0].headers
    assert not any(name in requests[1].headers for name in ("x-signature", "x-appid", "x-timestamp"))


def test_real_danmaku_trace_distinguishes_wire_and_decoded_size(compressed_server, caplog):
    url, payload, decoded, received = compressed_server
    caplog.set_level(logging.INFO, logger="uvicorn.error.danmaku_timing")

    async def run():
        async with AsyncPurposeClient(SimpleNamespace(proxy_config={"enabled": False}), "metadata", follow_redirects=False) as client:
            config = DandanplayConfig(True, "fixture-app", ("fixture-secret",), "", "1.0", base_url=url)
            with danmaku_trace("a" * 24, trusted=True):
                assert await DandanplayClient(client, config).comments(7) == payload

    asyncio.run(run())
    summary, = [json.loads(r.getMessage()) for r in caplog.records if r.name == "uvicorn.error.danmaku_timing"]
    api, = [s for s in summary["stages"] if s["stage"] == "provider_api"]
    assert api["response_bytes"] == len(decoded)
    assert api["wire_bytes"] == received[0]["bytes"] < len(decoded)
    assert 0 <= api['queue_ms'] <= api['elapsed_ms']
    assert 0 <= api['work_ms'] <= api['elapsed_ms']
    assert "fixture-secret" not in caplog.text and "fixture-app" not in caplog.text
