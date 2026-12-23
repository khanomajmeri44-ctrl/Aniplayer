"""Real certificate-verified TLS listener acceptance, using only loopback."""
from __future__ import annotations

import base64
import http.client
import shutil
import socket
import ssl
import subprocess
from pathlib import Path

import pytest
from ab_monitor.services.builtin_proxy import BuiltinProxyError
from test_builtin_proxy import _manager


@pytest.fixture
def tls_settings(tmp_path):
    openssl = shutil.which('openssl')
    if openssl is None:
        pytest.skip('openssl required to generate temporary test certificate')
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    key.chmod(0o600)
    with socket.socket() as first, socket.socket() as second:
        first.bind(('127.0.0.1', 0))
        second.bind(('127.0.0.1', 0))
        ports = first.getsockname()[1], second.getsockname()[1]
    return {'enabled': True, 'allow_lan': True, 'port': ports[0], 'lan_host': '127.0.0.1', 'lan_port': ports[1], 'tls_certfile': str(cert), 'tls_keyfile': str(key), 'auth_user': 'family', 'auth_password': 'temporary-test-password'}


def test_tls_listener_verified_auth_private_block_plaintext_and_stop(tmp_path, tls_settings):
    manager = _manager(tmp_path)
    manager.save_settings(tls_settings)
    try:
        status = manager.start()
        assert status['running'], status
        assert status['listener_ready']
        assert status['hostname'] == '127.0.0.1'
        assert status['lan_listener'] == f"https://127.0.0.1:{tls_settings['lan_port']}"
        context = ssl.create_default_context(cafile=tls_settings['tls_certfile'])
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        token = base64.b64encode(b'family:temporary-test-password').decode()
        for authorization, expected in [(None, 407), ('Basic ' + token, 403)]:
            conn = http.client.HTTPSConnection('127.0.0.1', tls_settings['lan_port'], context=context, timeout=4)
            try:
                conn.request('GET', 'http://127.0.0.1:9/private', headers={'Proxy-Authorization': authorization} if authorization else {})
                response = conn.getresponse()
                assert response.status == expected
                response.read()
            finally:
                conn.close()
        # Independent loopback HTTP listener remains usable by app traffic.
        conn = http.client.HTTPConnection('127.0.0.1', tls_settings['port'], timeout=4)
        try:
            conn.request('GET', 'http://127.0.0.1:9/private', headers={'Proxy-Authorization': 'Basic ' + token})
            assert conn.getresponse().status == 403
        finally:
            conn.close()
        # TLS port cannot accept cleartext proxy credentials or serve HTTP.
        with socket.create_connection(('127.0.0.1', tls_settings['lan_port']), timeout=3) as raw:
            raw.sendall(b'GET http://127.0.0.1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
            try:
                received = raw.recv(128)
            except (TimeoutError, ConnectionResetError):
                received = b''
            assert not received.startswith(b'HTTP/')
    finally:
        manager.stop()
    assert not manager.is_running()
    for port in (tls_settings['port'], tls_settings['lan_port']):
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=1)


def test_invalid_tls_refused_before_process_start(tmp_path, tls_settings):
    manager = _manager(tmp_path)
    manager.save_settings(tls_settings)
    Path(tls_settings['tls_certfile']).write_text('invalid certificate')
    with pytest.raises(BuiltinProxyError, match='TLS'):
        manager.start()
    assert manager.process is None and manager.lan_process is None


@pytest.mark.parametrize('host', ['0.0.0.0', '::'])
def test_wildcard_listener_refused(tmp_path, tls_settings, host):
    manager = _manager(tmp_path)
    with pytest.raises(ValueError, match='通配'):
        manager.save_settings({**tls_settings, 'lan_host': host})


def test_world_readable_tls_key_refused(tmp_path, tls_settings):
    Path(tls_settings['tls_keyfile']).chmod(0o644)
    with pytest.raises(ValueError, match='0600'):
        _manager(tmp_path).save_settings(tls_settings)
