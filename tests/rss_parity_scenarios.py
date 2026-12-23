"""Frozen RSS inputs and I/O recorders; parsing and source rules run in provider."""
from __future__ import annotations

import hashlib
import io
import urllib.error
from types import SimpleNamespace
from typing import Any

from mikan_parity_scenarios import Cache
from mikan_parity_scenarios import Clock as Clock

URL = 'https://feed.example.test/rss'
FEED = b'''<rss><channel><item><title>[Group] Demo - 21 [1080p]</title><enclosure url="https://example.test/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.torrent"/><guid>g21</guid><pubDate>today</pubDate></item><item><title>[Group] Demo [01-24]</title><link>https://example.test/pack.torrent</link></item><item><title>Demo SP1</title><link>https://example.test/sp.torrent</link></item><item><title>Movie</title><link>https://example.test/movie.torrent</link></item></channel></rss>'''


class Transport:
    def __init__(self, replies: list[bytes | Exception]) -> None:
        self.replies = list(replies)
        self.calls: list[Any] = []

    def open(self, request: Any, *, timeout: float):
        self.calls.append([request.full_url, request.get_method(), dict(request.header_items()), timeout])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)

    def open_public(self, request: Any, *, timeout: float, pin_target: Any = None):
        # parity 桩不建模钉扎/重定向(真实传输语义由 test_rss_pinned_transport 覆盖),
        # 记录形状与 open 完全一致以保持冻结夹具逐字节稳定。
        return self.open(request, timeout=timeout)


class Execution:
    def __init__(self, waits: list[float]) -> None:
        self.waits = waits

    def checkpoint(self) -> None:
        pass

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)

    def commit(self, callback) -> None:
        callback()


def configuration():
    return SimpleNamespace(cache_ttl_seconds=3600, bgm_retries=2, bgm_retry_delay_seconds=0.3, bgm_timeout_seconds=12)


def scenarios(factory) -> dict[str, Any]:
    results = {}
    names = ['feed', 'feed_hit', 'feed_force', 'feed_stale', 'retry_429', 'retry_503', 'no_retry_404',
             'retry_timeout', 'feed_empty', 'feed_limit', 'feed_truncated', 'feed_namespace', 'feed_dtd',
             'feed_mikan', 'source_provenance', 'collections', 'episodes', 'single', 'filtered',
             'torrent', 'torrent_reuse', 'torrent_mirror', 'torrent_limit', 'torrent_file_scheme', 'normalize']
    for name in names:
        config = configuration()
        cache = Cache()
        waits = []
        replies: list[bytes | Exception] = [FEED]
        if name.startswith('retry_') or name == 'no_retry_404':
            code = {'retry_429': 429, 'retry_503': 503, 'no_retry_404': 404}.get(name)
            error = urllib.error.HTTPError(URL, code, 'fixture-status', {}, None) if code else TimeoutError('fixture-timeout')
            replies = [error, FEED]
        if name == 'feed_stale':
            cache.seed('rss', URL, [{'name': 'Demo - 11', 'url': 'https://example.test/11.torrent'}], age=3601)
            replies = [ValueError('fixture-invalid')]
        if name in {'feed_hit', 'feed_force'}:
            cache.seed('rss', URL, [{'name': 'Demo - 11', 'url': 'https://example.test/11.torrent'}])
        if name == 'feed_empty':
            replies = [b'']
        if name == 'feed_limit':
            replies = [b'oversized']
        if name == 'feed_truncated':
            replies = [b'<rss><channel><item><title>Demo & A - 07</title><link>https://example.test/7.torrent</link></item><item>']
        if name == 'feed_namespace':
            replies = [b'<r:rss xmlns:r="urn:r"><r:item><r:title>Demo - 02</r:title><r:enclosure url="https://example.test/2.torrent"/></r:item></r:rss>']
        if name == 'feed_dtd':
            replies = [b'<!DOCTYPE rss [<!ENTITY x "Demo">]><rss><item><title>&x;</title></item></rss>']
        if name.startswith('torrent'):
            replies = [b'fixture-torrent']
        if name == 'torrent_mirror':
            replies = [urllib.error.HTTPError(URL, 404, 'missing', {}, None), b'fixture-torrent']
        general, routed = Transport(replies), Transport(replies)
        client = factory(config, cache, general, routed, waits)
        if name == 'feed_limit':
            client.MAX_FEED_BYTES = 4
        if name == 'torrent_limit':
            client.MAX_TORRENT_BYTES = 4
        try:
            if name.startswith('torrent'):
                url = 'file:///etc/fixture' if name == 'torrent_file_scheme' else ('https://mikan.tangbai.cc/Download/a.torrent' if name == 'torrent_mirror' else 'https://example.test/a.torrent')
                value = client.fetch_bytes(url)
                if name == 'torrent_reuse':
                    assert client.fetch_bytes(url) == value
                payload: Any = {'bytes': len(value), 'sha256': hashlib.sha256(value).hexdigest()}
            elif name in {'collections', 'episodes', 'single', 'filtered', 'source_provenance'}:
                ab = {'id': 42, 'rss_link': URL, 'filter': ['1080p'] if name == 'filtered' else ''}
                if name == 'source_provenance':
                    ab['rss_link'] = 'https://custom.example.test/RSS/Bangumi?bangumiId=42&subgroupid=9'
                method = 'collection_sources' if name == 'collections' else ('single_episode_sources' if name == 'single' else 'episode_sources')
                payload = getattr(client, method)(ab)
            elif name == 'normalize':
                payload = client.normalize_items([{'name': 'Demo E11.5'}, {'name': 'Demo [1-12]'}, None])
            else:
                payload = client.feed_items(URL, force_refresh=name == 'feed_force', purpose='mikan' if name == 'feed_mikan' else 'general')
        except Exception as exc:
            payload = {'exception': type(exc).__name__, 'message': str(exc)}
        results[name] = {'result': payload, 'general': general.calls, 'routed': routed.calls, 'writes': cache.writes, 'waits': waits}
    return results
