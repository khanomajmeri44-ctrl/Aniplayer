"""Controlled qB responses and requests, with actual provider rules executing."""
from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any


class Clock:
    def time(self) -> float:
        return 1000.0


class Transport:
    def __init__(self, replies: list[bytes | Exception]):
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def open(self, request: Any, *, timeout: float):
        if isinstance(request, str):
            record = {'url': request, 'method': 'GET', 'headers': {}, 'body': None, 'timeout': timeout}
        else:
            record = {'url': request.full_url, 'method': request.get_method(), 'headers': dict(request.header_items()),
                      'body': request.data.hex() if request.data is not None else None, 'timeout': timeout}
        self.calls.append(record)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)


def configuration(directory: Path):
    return SimpleNamespace(qb_url='http://qb.example.test:8080', qb_username='fixture-user', qb_password='fixture-password',
                           downloads_host=directory, path_aliases={})


def scenarios(factory: Any, directory: Path) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    cases: list[tuple[str, str, tuple[Any, ...], list[bytes | Exception]]] = [
        ('torrents', 'torrents', (), [b'Ok.', b'[{"hash":"example"}]']),
        ('files', 'torrent_files', ('a&b',), [b'Ok.', b'[{"name":"21.mkv"}]']),
        ('server', 'server_state', (), [b'Ok.', b'{"server_state":{"dl_info_speed":10}}']),
        ('server_empty', 'server_state', (), [b'Ok.', b'[]']),
        ('torrents_empty', 'torrents', (), [b'Ok.', b'{}']),
        ('pause', 'pause', ('hash',), [b'Ok.', b'']),
        ('delete_keep', 'delete', ('hash', False), [b'Ok.', b'']),
        ('delete_files', 'delete', ('hash', True), [b'Ok.', b'']),
        ('resume', 'resume', ('hash',), [b'Ok.', b'']),
        ('recheck', 'recheck', ('hash',), [b'Ok.', b'']),
        ('reannounce', 'reannounce', ('hash',), [b'Ok.', b'']),
        ('location', 'set_location', ('hash', '/downloads/Show'), [b'Ok.', b'']),
        ('force_start', 'force_start', ('hash', True), [b'Ok.', b'']),
        ('force_stop', 'force_start', ('hash', False), [b'Ok.', b'']),
        ('priority', 'top_priority', ('hash',), [b'Ok.', b'']),
        ('file_priority', 'set_file_priority', ('hash', 2, 0), [b'Ok.', b'']),
        ('url', 'add_url', ('magnet:?xt=urn:btih:' + 'a' * 40, '/downloads/Show'), [b'Ok.', b'Ok.']),
        ('torrent', 'add_torrent_bytes', (b'd4:infod6:lengthi1e4:name8:Show.mkvee', '%2e%2e/Show.torrent', '/downloads/Show'), [b'Ok.', b'Ok.']),
        ('url_unicode', 'add_url', ('https://example.test/a.torrent', '/downloads/示例'), [b'Ok.', b'Ok.']),
        ('login_failure', 'torrents', (), [b'Fails.']),
        ('json_failure', 'torrents', (), [b'Ok.', b'not-json']),
        ('network_failure', 'torrents', (), [OSError('offline')]),
        ('file_credentials', 'torrents', (), [b'Ok.', b'[]']),
        ('login_reuse', 'torrents', (), [b'Ok.', b'[]', b'[]']),
    ]
    result = {}
    for name, method, args, replies in cases:
        config = configuration(directory / name)
        config.downloads_host.mkdir(exist_ok=True)
        if name == 'file_credentials':
            config.qb_username = config.qb_password = ''
        transport = Transport(replies)
        client = factory(config, transport)
        try:
            payload = getattr(client, method)(*args)
            if name == 'login_reuse':
                payload = [payload, getattr(client, method)(*args)]
        except Exception as exc:
            payload = {'exception': type(exc).__name__, 'message': str(exc)}
        result[name] = {'result': payload, 'requests': transport.calls, 'authed_at': client.authed_at}
    return result
