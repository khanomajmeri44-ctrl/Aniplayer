import argparse
import base64
import json
import socket
from unittest.mock import Mock

import pytest
from ab_monitor import proxy_guard as guard
from proxy.http.parser import HttpParser, httpParserTypes


def request(host='example.org', authorization=None):
    parser = HttpParser(httpParserTypes.REQUEST_PARSER)
    auth = f'Proxy-Authorization: {authorization}\r\n' if authorization else ''
    parser.parse(memoryview(f'CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n{auth}\r\n'.encode()))
    return parser


def plugin(bind='127.0.0.1'):
    return guard.ProxyGuardPlugin('test', argparse.Namespace(hostname=bind, enable_conn_pool=False), Mock(), Mock())


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(guard.CREDFILE_ENV, raising=False)
    monkeypatch.delenv('ANIPLAYER_PROXYGUARD_FILTERED_HOSTS', raising=False)
    if hasattr(guard, '_RESOLVE_CACHE'):
        guard._RESOLVE_CACHE.clear()


@pytest.mark.parametrize('content', [None, b'', b'username=u\n', b'username=u\npassword=p\ninvalid', b'\xff'])
def test_configured_invalid_credentials_fail_closed(tmp_path, monkeypatch, content):
    path = tmp_path / 'auth'
    if content is not None:
        path.write_bytes(content)
    monkeypatch.setenv(guard.CREDFILE_ENV, str(path))
    with pytest.raises(guard.ProxyAuthenticationFailed):
        plugin().before_upstream_connection(request('8.8.8.8'))


def test_no_auth_requires_explicit_loopback_bind():
    with pytest.raises(guard.ProxyAuthenticationFailed):
        plugin('0.0.0.0').before_upstream_connection(request('8.8.8.8'))
    assert plugin().before_upstream_connection(request('8.8.8.8')) is not None


def test_real_parser_auth_and_pinned_dns_preserve_host(tmp_path, monkeypatch):
    path = tmp_path / 'auth'
    path.write_text('username=u\npassword=p\n')
    monkeypatch.setenv(guard.CREDFILE_ENV, str(path))
    answers = iter(['8.8.8.8', '127.0.0.1'])
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (next(answers), 443))])
    p = plugin()
    req = request(authorization='Basic ' + base64.b64encode(b'u:p').decode())
    assert p.before_upstream_connection(req) is req
    assert p.resolve_dns('example.org', 443) == ('8.8.8.8', None)
    assert req.host == b'example.org'
    assert p.before_upstream_connection(req) is None
    with pytest.raises(OSError):
        p.resolve_dns('example.org', 443)


@pytest.mark.parametrize('addresses', [[], ['8.8.8.8', '::1'], ['224.0.0.1'], ['ff02::1'], ['100.64.0.1']])
def test_every_dns_answer_must_be_public(monkeypatch, addresses):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in addresses])
    assert plugin().before_upstream_connection(request()) is None


def test_literal_ipv6_not_truncated():
    assert guard._blocked_target(request('[2606:4700:4700::1111]'))[0] is False
    assert guard._blocked_target(request('[::1]'))[0] is True


@pytest.mark.parametrize('config', ['broken', '{}', '[1]', '["*.example.org"]'])
def test_malformed_filter_config_denies_requests(monkeypatch, config):
    monkeypatch.setenv('ANIPLAYER_PROXYGUARD_FILTERED_HOSTS', config)
    assert plugin().before_upstream_connection(request('8.8.8.8')) is None


def test_filter_normalization_and_exact_matching(monkeypatch):
    monkeypatch.setenv('ANIPLAYER_PROXYGUARD_FILTERED_HOSTS', json.dumps(['EXAMPLE.ORG.', 'bücher.example']))
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])
    assert plugin().before_upstream_connection(request('example.org')) is None
    assert plugin().before_upstream_connection(request('xn--bcher-kva.example')) is None
    assert plugin().before_upstream_connection(request('sub.example.org')) is not None


def test_extra_nonloopback_listener_cannot_disable_auth():
    p = plugin()
    p.flags.hostnames = ['0.0.0.0']
    with pytest.raises(guard.ProxyAuthenticationFailed):
        p.before_upstream_connection(request('8.8.8.8'))


def test_proxy_server_connection_uses_validated_ip(monkeypatch):
    from proxy.http.proxy import server
    from proxy.http.proxy.server import HttpProxyPlugin

    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])
    p = plugin()
    req = request()
    assert p.before_upstream_connection(req) is req
    # After validation the DNS name is hostile. The real proxy.py connection
    # consumer must receive the pinned numeric address, never resolve it again.
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: pytest.fail('second resolution'))
    connection = Mock()
    monkeypatch.setattr(server, 'TcpServerConnection', lambda host, port: connection)
    consumer = object.__new__(HttpProxyPlugin)
    consumer.request = req
    consumer.plugins = {'guard': p}
    consumer.flags = argparse.Namespace(enable_conn_pool=False)
    consumer.connect_upstream()
    connection.connect.assert_called_once_with(addr=('8.8.8.8', 443), source_address=None)
    assert req.host == b'example.org'


def test_unreadable_credentials_and_empty_config_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv(guard.CREDFILE_ENV, '')
    with pytest.raises(guard.ProxyAuthenticationFailed):
        plugin().before_upstream_connection(request('8.8.8.8'))
    monkeypatch.setenv(guard.CREDFILE_ENV, str(tmp_path))
    with pytest.raises(guard.ProxyAuthenticationFailed):
        plugin().before_upstream_connection(request('8.8.8.8'))


def test_pooling_cannot_bypass_pinned_ip():
    p = plugin()
    p.flags.enable_conn_pool = True
    assert p.before_upstream_connection(request('8.8.8.8')) is None


def test_dns_failure_fails_closed(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror('unavailable')
    monkeypatch.setattr(socket, 'getaddrinfo', fail)
    assert plugin().before_upstream_connection(request()) is None


def http_request(target='example.org', auth='Basic dTpw', host_header=None):
    parser = HttpParser(httpParserTypes.REQUEST_PARSER)
    auth_header = f'Proxy-Authorization: {auth}\r\n' if auth else ''
    parser.parse(memoryview(f'GET http://{target}/ HTTP/1.1\r\nHost: {host_header or target}\r\n{auth_header}\r\n'.encode()))
    return parser


def pipeline_consumer(p, initial):
    from proxy.http.proxy.server import HttpProxyPlugin
    consumer = object.__new__(HttpProxyPlugin)
    consumer.request = initial
    consumer.plugins = {'guard': p}
    consumer.pipeline_request = None
    consumer.upstream = Mock(closed=False)
    return consumer


def test_actual_pipeline_strips_proxy_credentials(tmp_path, monkeypatch):
    path = tmp_path / 'auth'
    path.write_text('username=u\npassword=p\n')
    monkeypatch.setenv(guard.CREDFILE_ENV, str(path))
    p = plugin()
    req = http_request('8.8.8.8')
    assert p.before_upstream_connection(req) is req
    assert p.handle_client_request(req) is req
    assert b'proxy-authorization' not in req.build().lower()
    consumer = pipeline_consumer(p, req)
    consumer.on_client_data(memoryview(http_request('8.8.8.8').build(for_proxy=True)))
    forwarded = bytes(consumer.upstream.queue.call_args.args[0])
    assert b'proxy-authorization' not in forwarded.lower()
    assert b'dTpw' not in forwarded


@pytest.mark.parametrize('target,host_header', [('blocked.example', None), ('8.8.8.8:81', None), ('8.8.8.8', 'blocked.example')])
def test_actual_pipeline_rejects_target_change(monkeypatch, target, host_header):
    from proxy.http.exception.http_request_rejected import HttpRequestRejected
    monkeypatch.setenv('ANIPLAYER_PROXYGUARD_FILTERED_HOSTS', '["blocked.example"]')
    p = plugin()
    req = http_request('8.8.8.8')
    assert p.before_upstream_connection(req) is req
    consumer = pipeline_consumer(p, req)
    with pytest.raises(HttpRequestRejected):
        consumer.on_client_data(memoryview(http_request(target, host_header=host_header).build(for_proxy=True)))
    consumer.upstream.queue.assert_not_called()


def test_actual_pipeline_requires_auth_on_each_request(tmp_path, monkeypatch):
    path = tmp_path / 'auth'
    path.write_text('username=u\npassword=p\n')
    monkeypatch.setenv(guard.CREDFILE_ENV, str(path))
    p = plugin()
    req = http_request('8.8.8.8')
    assert p.before_upstream_connection(req) is req
    consumer = pipeline_consumer(p, req)
    with pytest.raises(guard.ProxyAuthenticationFailed):
        consumer.on_client_data(memoryview(http_request('8.8.8.8', auth=None).build(for_proxy=True)))
    consumer.upstream.queue.assert_not_called()
