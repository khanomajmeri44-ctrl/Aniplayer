from __future__ import annotations

import json
from pathlib import Path

import pytest
from ab_monitor.runtime.model import _model_execution_scope
from runtime_test_support import graph_for


def provider(cache, transport, execution=None, clock=None):
    from ab_monitor.integrations.rss import RssClient
    from rss_parity_scenarios import configuration
    # parity 夹具用 .test 假域名回放: 桩传输的 open_public 不建模钉扎, 故
    # 无真实 DNS; 真实门禁/钉扎语义由 test_rss_pinned_transport 与
    # test_security_scan_20261026 覆盖。
    return RssClient(configuration=configuration(), cache=cache, transport=transport,
                     purpose_transport=lambda purpose: transport, execution=execution, clock=clock)


def test_rss_requests_parsing_cache_and_routes_replay_actual_baseline() -> None:
    from ab_monitor.integrations.rss import RssClient
    from rss_parity_scenarios import Clock, Execution, scenarios

    def factory(config, cache, general, routed, waits):
        return RssClient(configuration=config, cache=cache, transport=general,
                         purpose_transport=lambda purpose: routed, clock=Clock(), execution=Execution(waits))

    fixture = json.loads((Path(__file__).parent / 'fixtures/rss_parity_transcript.json').read_text())
    assert scenarios(factory) == fixture


def test_provider_child_imports_current_source_without_old_core(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from test_rss_provider import test_rss_requests_parsing_cache_and_routes_replay_actual_baseline
test_rss_requests_parsing_cache_and_routes_replay_actual_baseline()
from ab_monitor.integrations.rss import RssClient
assert Path(inspect.getfile(RssClient)).resolve() == Path(sys.argv[1]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
'''
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'backend'), str(root / 'tests')]))
    result = subprocess.run([sys.executable, '-c', script, str(root / 'backend/ab_monitor/integrations/rss.py')],
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_canceled_cache_hit_does_not_register_purpose_or_request() -> None:
    from ab_monitor.capabilities.external import external_execution
    from rss_parity_scenarios import URL, Cache, Transport
    cache = Cache()
    cache.seed('rss', URL, [{'name': 'Demo - 01'}])
    transport = Transport([])
    client = provider(cache, transport)
    armed = False

    def check():
        if armed:
            raise InterruptedError('canceled')

    with external_execution(check):
        armed = True
        try:
            with pytest.raises(InterruptedError):
                client.feed_items(URL, purpose='mikan')
        finally:
            armed = False
    assert cache.writes == [] and transport.calls == []


@pytest.mark.parametrize('torrent', [False, True])
def test_lost_execution_during_body_close_cannot_commit_or_fallback(torrent: bool) -> None:
    import io

    from ab_monitor.capabilities.external import external_execution
    from rss_parity_scenarios import FEED, URL, Cache
    cache = Cache()
    cache.seed('rss', URL, [{'name': 'stale'}], age=4000)
    canceled = False

    class Response(io.BytesIO):
        def close(self):
            nonlocal canceled
            super().close()
            canceled = True

    class Transport:
        def open(self, request, *, timeout):
            return Response(b'fixture-torrent' if torrent else FEED)

        def open_public(self, request, *, timeout, pin_target=None):
            return self.open(request, timeout=timeout)

    def check():
        if canceled:
            raise InterruptedError('lost on close')

    client = provider(cache, Transport())
    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                (client.fetch_bytes if torrent else client.feed_items)(URL)
        finally:
            canceled = False
    assert cache.writes == [] and client.torrent_memory_cache == {}


def test_rejected_lease_commit_cannot_save_torrent_memory() -> None:
    from rss_parity_scenarios import URL, Cache, Execution, Transport

    class LostLease(Execution):
        def commit(self, callback):
            raise InterruptedError('expired lease')

    client = provider(Cache(), Transport([b'fixture-torrent']), execution=LostLease([]))
    with pytest.raises(InterruptedError):
        client.fetch_bytes(URL)
    assert client.torrent_memory_cache == {}


def test_retry_wait_cancellation_stops_second_request() -> None:
    from rss_parity_scenarios import FEED, URL, Cache, Execution, Transport

    class CanceledWait(Execution):
        def wait(self, seconds):
            raise InterruptedError('canceled retry')

    transport = Transport([TimeoutError('offline'), FEED])
    cache = Cache()
    client = provider(cache, transport, execution=CanceledWait([]))
    with pytest.raises(InterruptedError):
        client.feed_items(URL)
    assert len(transport.calls) == 1 and cache.writes == []


def test_historical_sqlite_cache_reads_do_not_rewrite_any_namespace(tmp_path: Path) -> None:
    from ab_monitor.capabilities.cache import MetadataCacheView
    from ab_monitor.repositories.state import StateRepository
    from rss_parity_scenarios import URL, Transport

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    try:
        repository.set_cache('rss', URL, [{'name': 'Demo - 12', 'url': 'https://example.test/12.torrent'}])
        repository.set_cache('background_jobs', 'items', {'keep': {'id': 'keep'}})
        rss_before = repository.get_cache_entry('rss', URL)
        jobs_before = repository.get_cache_entry('background_jobs', 'items')
        writes = []

        def read(section, key):
            value = repository.get_cache_entry(section, key)
            return value['value'] if value else None

        cache = MetadataCacheView(lambda section, key, ttl: read(section, key), read,
                                  lambda *args: writes.append(args))
        transport = Transport([])
        client = provider(cache, transport)
        for _ in range(100):
            assert client.feed_items(URL)[0]['episode'] == 12
        assert writes == [] and transport.calls == []
        assert repository.get_cache_entry('rss', URL) == rss_before
        assert repository.get_cache_entry('background_jobs', 'items') == jobs_before
    finally:
        repository.engine.dispose()


def test_torrent_memory_ttl_and_fifo_preserve_old_boundaries() -> None:
    from rss_parity_scenarios import Cache, Transport

    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    clock = Clock()
    transport = Transport([b'first', b'second', b'third'])
    client = provider(Cache(), transport, clock=clock)
    client.TORRENT_MEMORY_CACHE_ITEMS = 1
    one, two = 'https://example.test/one', 'https://example.test/two'
    assert client.fetch_bytes(one) == b'first'
    clock.now += 600
    assert client.fetch_bytes(one) == b'first'
    clock.now += 0.1
    assert client.fetch_bytes(one) == b'second'
    assert client.fetch_bytes(two) == b'third'
    assert list(client.torrent_memory_cache) == [two]


def test_runtime_rebuilt_rss_uses_current_timeout_and_route_provider(tmp_path: Path, monkeypatch) -> None:
    import inspect

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.integrations.rss import RssClient
    from rss_parity_scenarios import FEED, URL, Transport
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        current = graph_for(runtime).clients.rss
        assert isinstance(current, RssClient)
        assert Path(inspect.getfile(current.feed_items)).resolve() == Path(__file__).resolve().parents[1] / 'backend/ab_monitor/integrations/rss.py'
        current.opener = Transport([FEED])
        # 本用例断言超时/路由传播; 桩 open_public 不建模钉扎, 保持离线确定性。
        assert current.feed_items(URL, force_refresh=True)[0]['episode'] == 21
        graph_for(runtime).settings.bgm_timeout_seconds = 17
        routed = Transport([FEED])
        purposes = []

        def opener(settings, purpose):
            purposes.append(purpose)
            return routed

        monkeypatch.setattr('ab_monitor.runtime.clients.build_purpose_opener', opener)
        runtime.refresh_clients()
        rebuilt = graph_for(runtime).clients.rss
        assert rebuilt is not current
        # 与 current 同因: 断言路由/purpose 传播(桩 open_public 无 DNS 依赖)。
        purposes.clear()
        assert rebuilt.feed_items(URL, force_refresh=True, purpose='mikan')[0]['episode'] == 21
        assert purposes == ['mikan']
        assert routed.calls[-1][-1] == 17
        assert graph_for(runtime).cache.get_any('rss_proxy_purpose', URL) == 'mikan'
    finally:
        runtime.close()


@pytest.mark.parametrize('payload', [
    b' ' * 65537 + b'<!DOCTYPE rss [<!ENTITY x "Expanded">]><rss><item><title>&x;</title></item></rss>',
    '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE rss [<!ENTITY x "Expanded">]><rss><item><title>&x;</title></item></rss>'.encode('utf-16'),
    '<bad &><!DOCTYPE rss [<!ENTITY x "Expanded">]><rss><item><title>Demo - 03</title></item></rss>'.encode('utf-16'),
    '<rss></rss><!DOCTYPE rss [<!ENTITY x "Expanded">]><rss><item><title>Demo - 03</title></item></rss>'.encode('utf-16'),
])
def test_xml_dtd_cannot_hide_after_prefix_or_inside_utf16(payload: bytes) -> None:
    from ab_monitor.rules.xml import parse_untrusted_xml
    from rss_parity_scenarios import Cache, Transport

    with pytest.raises(ValueError, match='DTD declarations'):
        parse_untrusted_xml(payload)
    with pytest.raises(ValueError, match='DTD declarations'):
        provider(Cache(), Transport([])).parse_feed(payload)


def test_parse_feed_extracts_item_and_feed_covers() -> None:
    from rss_parity_scenarios import Cache, Transport

    raw = b'''<rss xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Demo</title><image><url>https://example.test/channel.jpg</url></image>
    <item><title>Demo - 01</title><link>https://example.test/1</link><description><![CDATA[<p><img src="/covers/1.jpg"></p>]]></description></item>
    <item><title>Demo - 02</title><link>https://example.test/2</link><media:thumbnail url="https://example.test/2.jpg" /></item>
    </channel></rss>'''
    client = provider(Cache(), Transport([]))
    items = client.parse_feed(raw, base_url="https://example.test/feed.xml")
    assert items[0]["image"] == "https://example.test/covers/1.jpg"
    assert items[1]["image"] == "https://example.test/2.jpg"
    assert client._feed_cover(raw, base_url="https://example.test/feed.xml") == "https://example.test/channel.jpg"

    plain = b'<rss><channel><item><title>Demo - 03</title><link>https://example.test/3</link></item></channel></rss>'
    assert "image" not in client.parse_feed(plain)[0]


def test_parse_atom_entries_links_and_logo_cover() -> None:
    from rss_parity_scenarios import Cache, Transport

    raw = b'''<feed xmlns="http://www.w3.org/2005/Atom"><title>Demo</title><logo>https://example.test/logo.png</logo>
    <entry><title>[Group] Demo - 01 [1080p][CHS]</title><link rel="alternate" href="https://example.test/1" /><link rel="enclosure" type="application/x-bittorrent" href="https://example.test/1.torrent" /><id>tag:demo,2026:1</id><updated>2026-01-01T00:00:00Z</updated><content type="html">&lt;img src="https://example.test/1.jpg" /&gt;</content></entry>
    <entry><title>[Group] Demo - 02 [1080p][CHS]</title><link rel="enclosure" type="application/x-bittorrent" href="https://example.test/2.torrent" /><id>tag:demo,2026:2</id><updated>2026-01-02T00:00:00Z</updated></entry>
    </feed>'''
    client = provider(Cache(), Transport([]))
    items = client.parse_feed(raw, base_url="https://example.test/atom.xml")
    assert len(items) == 2
    assert items[0]["url"] == "https://example.test/1.torrent"
    assert items[0]["guid"] == "tag:demo,2026:1"
    assert items[0]["pubdate"] == "2026-01-01T00:00:00Z"
    assert items[0]["episode"] == 1
    assert items[0]["image"] == "https://example.test/1.jpg"
    assert client._feed_cover(raw, base_url="https://example.test/atom.xml") == "https://example.test/logo.png"


def test_utf16_rss_without_dtd_remains_supported() -> None:
    from rss_parity_scenarios import Cache, Transport

    raw = '<?xml version="1.0" encoding="utf-16"?><rss><item><title>Demo - 03</title><link>https://example.test/3</link></item></rss>'.encode('utf-16')
    assert provider(Cache(), Transport([])).parse_feed(raw)[0]['episode'] == 3


@pytest.mark.parametrize('legacy_context', [False, True])
def test_actual_runtime_facade_wait_checks_cancel_during_backoff(tmp_path: Path, monkeypatch, legacy_context: bool) -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    canceled = False
    sleeps = []

    def check():
        if canceled:
            raise InterruptedError('lost in actual facade backoff')

    def sleep(seconds):
        nonlocal canceled
        sleeps.append(seconds)
        canceled = True

    scope = _model_execution_scope(check) if legacy_context else external_execution(check)
    try:
        monkeypatch.setattr(graph_for(runtime).execution._stopped, 'wait', sleep)
        with scope:
            try:
                with pytest.raises(InterruptedError):
                    graph_for(runtime).clients.rss.execution.wait(5)
            finally:
                canceled = False
        assert sleeps == [0.1]
    finally:
        runtime.close()
