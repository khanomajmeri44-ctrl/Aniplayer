"""Real proxy protocol tests; every endpoint and credential is synthetic/local."""
import select
import socket
import socketserver
import ssl
import struct
import subprocess
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ab_monitor.outbound_proxy import ProxyEndpoint, TransportOpener
from ab_monitor.outbound_transport_pool import ConnectionPools


@pytest.fixture
def certificates(tmp_path):
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-keyout', str(key), '-out', str(cert), '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1'], check=True, capture_output=True)
    return cert, key


def tunnel(left, right):
    try:
        while True:
            readable, _, _ = select.select([left, right], [], [], 3)
            if not readable:
                return
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                (right if source is left else left).sendall(data)
    except (OSError, ssl.SSLError):
        pass
    finally:
        right.close()


def start(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


@pytest.mark.parametrize('bad_certificate', [False, True])
@pytest.mark.parametrize('protocol', ['http', 'https', 'socks5h'])
@pytest.mark.parametrize('shared', [False, True])
def test_real_https_target_through_all_proxy_protocols(certificates, monkeypatch, protocol, bad_certificate, shared):
    cert, key = certificates
    seen = []
    class Origin(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'tls-origin')
        def log_message(self, *args):
            pass
    origin = ThreadingHTTPServer(('127.0.0.1', 0), Origin)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    origin.socket = ctx.wrap_socket(origin.socket, server_side=True)
    ot = start(origin)
    targets = []
    def exact(sock, n):
        result = b''
        while len(result) < n:
            data = sock.recv(n-len(result))
            if not data:
                raise EOFError
            result += data
        return result
    class Proxy(socketserver.BaseRequestHandler):
        def handle(self):
            if protocol == 'socks5h':
                version, count = exact(self.request, 2)
                assert version == 5
                assert 2 in exact(self.request, count)
                self.request.sendall(b'\x05\x02')
                assert exact(self.request, 1) == b'\x01'
                user = exact(self.request, exact(self.request, 1)[0])
                password = exact(self.request, exact(self.request, 1)[0])
                assert (user, password) == (b'user', b'pass')
                self.request.sendall(b'\x01\x00')
                head = exact(self.request, 4)
                if head[3] == 3:
                    host = exact(self.request, exact(self.request, 1)[0]).decode()
                elif head[3] == 1:
                    host = socket.inet_ntoa(exact(self.request, 4))
                else:
                    host = socket.inet_ntop(socket.AF_INET6, exact(self.request, 16))
                port = struct.unpack('!H', exact(self.request, 2))[0]
                targets.append((host, port))
                self.request.sendall(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00')
            else:
                data = b''
                while not data.endswith(b'\r\n\r\n'):
                    data += exact(self.request, 1)
                assert b'Proxy-Authorization: Basic dXNlcjpwYXNz' in data
                first = data.split(b'\r\n')[0].decode()
                assert first.startswith('CONNECT ')
                hostport = first.split()[1]
                host, port = hostport.rsplit(':', 1)
                port = int(port)
                targets.append((host, port))
                self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            upstream = socket.create_connection(('127.0.0.1', origin.server_port))
            tunnel(self.request, upstream)
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
    proxy = Server(('127.0.0.1', 0), Proxy)
    if protocol == 'https':
        proxy.socket = ctx.wrap_socket(proxy.socket, server_side=True)
    pt = start(proxy)
    # Trust only the test origin in the destination TLS context. Proxy trust is
    # independently supplied by the custom-CA field exercised below.
    original = ssl.create_default_context
    monkeypatch.setattr(ssl, 'create_default_context', lambda *a, **kw: original(cafile=str(cert)))
    pools = ConnectionPools() if shared else None
    try:
        endpoint = ProxyEndpoint(f'{protocol}://user:pass@localhost:{proxy.server_address[1]}', cert.read_text())
        opener = TransportOpener(endpoint, follow_redirects=False, pinned_ip='127.0.0.1', real_host='wrong.example' if bad_certificate else 'localhost', pools=pools)
        if bad_certificate:
            with pytest.raises(urllib.error.URLError):
                opener.open(f'https://localhost:{origin.server_port}/')
            assert seen == []
            return
        with opener.open(f'https://localhost:{origin.server_port}/') as response:
            assert response.read() == b'tls-origin'
        assert targets == [('127.0.0.1', origin.server_port)]
        assert seen[0]['Host'] == f'localhost:{origin.server_port}'
        assert not any(k.lower() == 'proxy-authorization' for k in seen[0])
    finally:
        if pools is not None:
            pools.close()
        proxy.shutdown()
        proxy.server_close()
        pt.join()
        origin.shutdown()
        origin.server_close()
        ot.join()


def test_connect_authentication_failure_is_diagnosed():
    from types import SimpleNamespace

    from ab_monitor.services.proxy_settings import ProxySettingsService
    class Reject(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            self.send_error(407)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Reject)
    thread = start(server)
    runtime = SimpleNamespace(configuration=SimpleNamespace(private_payload=lambda: {'services': {}}))
    try:
        result = ProxySettingsService(runtime).test({'host': '127.0.0.1', 'port': server.server_port}, 'mikan')
        assert result['result']['stage'] == 'authentication'
        assert result['result']['success'] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_https_proxy_certificate_is_checked_before_connect(certificates):
    cert, key = certificates
    seen = []
    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
        def log_message(self, *args):
            pass
    proxy = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    proxy.socket = context.wrap_socket(proxy.socket, server_side=True)
    thread = start(proxy)
    try:
        # No custom CA: this untrusted proxy certificate must fail before CONNECT.
        with pytest.raises(urllib.error.URLError):
            TransportOpener(f'https://localhost:{proxy.server_port}').open('https://origin.invalid/', timeout=.5)
        assert seen == []
    finally:
        proxy.shutdown()
        proxy.server_close()
        thread.join()
