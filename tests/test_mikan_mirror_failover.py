from __future__ import annotations

import io
import urllib.error
from pathlib import Path
from typing import Any

from ab_monitor.downloads.execution import DownloadExecutionService
from ab_monitor.images.gate import MikanRequestGate
from ab_monitor.images.ports import ContextImageExecution
from ab_monitor.images.service import ImageAssetService
from ab_monitor.integrations.rss import RssClient
from ab_monitor.mikan.service import MikanCatalogService
from ab_monitor.rules.sources import mikan_url_candidates, torrent_url_candidates
from mikan_parity_scenarios import Cache, Clock, Metadata
from mikan_parity_scenarios import configuration as mikan_config
from rss_parity_scenarios import configuration as rss_config

MIAOMENG_EP7_FEED = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Mikan Project - 学生会也有洞！</title>
<item>
  <title>【喵萌奶茶屋】★10月新番★[学生会也有洞 / Seitokai ni mo Ana wa Aru!][07][1080p][简日双语]</title>
  <link>https://mikanime.tv/Home/Episode/abc123</link>
  <enclosure url="https://mikanime.tv/Download/20261116/0123456789abcdef0123456789abcdef01234567.torrent" type="application/x-bittorrent" />
</item>
</channel></rss>""".encode()

MIKAN_DETAIL_HTML = """
<html><body>
<p class="bangumi-title">学生会也有洞！</p>
<ul>
  <li class="leftbar-item"><a class="subgroup-name subgroup-382">喵萌奶茶屋</a><span class="date">11/17/2026</span></li>
</ul>
<a href="/RSS/Bangumi?bangumiId=4064&amp;subgroupid=382">RSS</a>
</body></html>
""".encode()


class _RouteTransport:
    def __init__(self, name: str, handler):
        self.name = name
        self.handler = handler
        self.calls: list[str] = []

    def open(self, request, *, timeout):
        self.calls.append(request.full_url)
        return self.handler(request.full_url)

    def open_public(self, request, *, timeout, pin_target=None):
        return self.open(request, timeout=timeout)


def test_mikan_url_candidates_prioritize_mirrors_and_preserve_tangbai_parity() -> None:
    assert mikan_url_candidates("https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382") == [
        "https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382",
        "https://mikanime.tv/RSS/Bangumi?bangumiId=4064&subgroupid=382",
        "https://mikan.tangbai.cc/RSS/Bangumi?bangumiId=4064&subgroupid=382",
    ]
    assert torrent_url_candidates("https://mikan.tangbai.cc/Download/a.torrent") == [
        "https://mikan.tangbai.cc/Download/a.torrent",
        "https://mikanani.me/Download/a.torrent",
        "https://mikanime.tv/Download/a.torrent",
    ]
    assert mikan_url_candidates("https://example.com/feed.xml") == ["https://example.com/feed.xml"]


def test_rss_feed_items_fails_over_to_direct_mirror_when_mikanani_unreachable() -> None:
    cache = Cache()
    canonical = "https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382"
    # Seed 17-day-old stale cache with only episode 5.
    cache.seed("rss", canonical, [{"name": "【喵萌奶茶屋】[学生会也有洞][05][1080p]", "episode": 5}], age=14 * 86400)

    def fail_proxy(_url: str):
        raise urllib.error.URLError("proxy unreachable")

    def direct_ok(url: str):
        if "mikanime.tv" in url:
            return io.BytesIO(MIAOMENG_EP7_FEED)
        raise urllib.error.URLError("blocked")

    direct = _RouteTransport("direct", direct_ok)
    proxied = _RouteTransport("proxy", fail_proxy)
    client = RssClient(
        configuration=rss_config(),
        cache=cache,
        transport=direct,
        purpose_transport=lambda _purpose: proxied,
        clock=Clock(),
    )

    items = client.feed_items(canonical, force_refresh=True, purpose="mikan")
    assert len(items) == 1
    assert items[0]["episode"] == 7
    status = client.last_feed_status(canonical)
    assert status is not None and status["stale"] is False and status["host"] == "mikanime.tv"
    # Second force_refresh hits preferred healthy direct mirror immediately without retrying dead proxy first.
    proxied.calls.clear()
    direct.calls.clear()
    items2 = client.feed_items(canonical, force_refresh=True, purpose="mikan")
    assert items2[0]["episode"] == 7
    assert proxied.calls == []
    assert direct.calls == ["https://mikanime.tv/RSS/Bangumi?bangumiId=4064&subgroupid=382"]


def test_rss_feed_items_marks_stale_status_when_all_mikan_routes_fail() -> None:
    cache = Cache()
    canonical = "https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382"
    cache.seed("rss", canonical, [{"name": "【喵萌奶茶屋】[学生会也有洞][05][1080p]", "episode": 5}], age=14 * 86400)

    def always_fail(_url: str):
        raise urllib.error.URLError("all down")

    direct = _RouteTransport("direct", always_fail)
    proxied = _RouteTransport("proxy", always_fail)
    client = RssClient(
        configuration=rss_config(),
        cache=cache,
        transport=direct,
        purpose_transport=lambda _purpose: proxied,
        clock=Clock(),
    )
    items = client.feed_items(canonical, force_refresh=True, purpose="mikan")
    assert len(items) == 1 and items[0]["episode"] == 5
    status = client.last_feed_status(canonical)
    assert status is not None and status["stale"] is True
    assert "URLError" in str(status["error"])


def test_rss_fetch_bytes_fails_over_to_direct_mirror() -> None:
    cache = Cache()
    direct = _RouteTransport("direct", lambda url: io.BytesIO(b"torrent-bytes") if "mikanime.tv" in url else (_ for _ in ()).throw(urllib.error.URLError("nope")))
    proxied = _RouteTransport("proxy", lambda _url: (_ for _ in ()).throw(urllib.error.URLError("proxy down")))
    client = RssClient(
        configuration=rss_config(),
        cache=cache,
        transport=direct,
        purpose_transport=lambda _purpose: proxied,
        clock=Clock(),
    )
    data = client.fetch_bytes("https://mikanani.me/Download/abc.torrent", purpose="mikan")
    assert data == b"torrent-bytes"
    assert any("mikanime.tv" in u for u in direct.calls)


def test_mikan_catalog_detail_fails_over_to_direct_mirror(tmp_path: Path) -> None:
    cache = Cache()
    config = mikan_config(tmp_path)
    execution = ContextImageExecution()
    clock = Clock()
    gate = MikanRequestGate(execution=execution, clock=clock, interval=0)
    proxied = _RouteTransport("proxy", lambda _url: (_ for _ in ()).throw(urllib.error.URLError("proxy down")))
    direct = _RouteTransport("direct", lambda url: io.BytesIO(MIKAN_DETAIL_HTML) if "mikanime.tv" in url else (_ for _ in ()).throw(urllib.error.URLError("nope")))
    images = ImageAssetService(configuration=config, transport=proxied, gate_provider=lambda: gate, execution=execution)
    service = MikanCatalogService(
        configuration=config,
        cache=cache,
        transport=proxied,
        direct_transport=direct,
        metadata=Metadata(),
        images=images,
        gate=gate,
        execution=execution,
        clock=clock,
    )
    detail = service.detail(4064, force_refresh=True)
    assert detail["title"] == "学生会也有洞！"
    assert detail["groups"][0]["id"] == 382
    assert detail["groups"][0]["rss_url"] == "https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382"
    assert "stale_error" not in detail


def test_replacement_sources_does_not_pin_stale_rss_in_preview_cache() -> None:
    class _StaleRss:
        def __init__(self) -> None:
            self.calls = 0

        def registered_purpose(self, url: str) -> str:
            return "mikan"

        def fetch_bytes(self, url: str, purpose: str | None = None) -> bytes:
            return b""

        def feed_items(self, url: str, *, force_refresh: bool = False, purpose: str | None = None) -> list[dict[str, Any]]:
            self.calls += 1
            return [{"name": "【喵萌奶茶屋】[学生会也有洞][05][1080p]", "episode": 5, "episode_kind": "tv", "url": "https://mikanani.me/a.torrent"}]

        def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
            return []

        def last_feed_status(self, url: str) -> dict[str, Any]:
            return {"stale": True, "error": "URLError: unreachable", "host": None}

    rss = _StaleRss()
    svc = DownloadExecutionService(
        qb=lambda: None,  # type: ignore[arg-type,return-value]
        rss=lambda: rss,  # type: ignore[arg-type,return-value]
        read_model=None,  # type: ignore[arg-type]
        detail=lambda *a, **kw: {},
        filters=lambda: [],
        history_sources=lambda _ab: [],
        record_history=lambda _ab, _group, _submitted: None,
        cached_status=lambda: {},
        refresh=lambda **kw: None,
        downloader_path=lambda: "/downloads",
        clock=Clock(),
    )
    group = {"id": 382, "name": "喵萌奶茶屋", "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=4064&subgroupid=382"}
    ab = {"id": 1}
    matched1, dbg1 = svc.replacement_sources(ab, group, [7], [], use_preview_cache=True)
    assert matched1 == {}
    assert dbg1["rss_stale"] is True
    assert "URLError" in str(dbg1["rss_error"])
    # Because the first result was stale, a second preview call MUST NOT hit _preview_rss_cache.
    _matched2, _dbg2 = svc.replacement_sources(ab, group, [7], [], use_preview_cache=True)
    assert rss.calls == 2
