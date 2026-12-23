from __future__ import annotations

import http.server
import threading
import urllib.request
from pathlib import Path

import pytest
from ab_monitor.integrations.rss import RssClient
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions import manual_rss as manual_rss_module
from ab_monitor.subscriptions.store import SqliteSubscriptionStore
from rss_parity_scenarios import Cache, configuration
from test_subscription_execution_domain import LocalInputs


class FeedHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if not self.path.startswith("/feed.xml"):
            self.send_error(404)
            return
        body = self.server.feed_body  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/rss+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def test_manual_rss_real_http_fetch_parse_cover_and_subscribe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FeedHandler)
    port = server.server_port
    server.feed_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Demo Feed</title><image><url>http://127.0.0.1:{port}/cover.jpg</url></image>
<item><title>[Group] Show - 01 [1080p][CHS]</title><enclosure type="application/x-bittorrent" url="https://example.test/1.torrent" /></item>
<item><title>[Group] Show - 02 [1080p][CHS]</title><enclosure type="application/x-bittorrent" url="https://example.test/2.torrent" /></item>
<item><title>[Group] Show - 03 [1080p][CHS]</title><enclosure type="application/x-bittorrent" url="https://example.test/3.torrent" /></item>
</channel></rss>""".encode()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    try:
        monkeypatch.setattr(manual_rss_module, "is_private_target", lambda host: (False, "public"))
        opener = urllib.request.build_opener()

        class _LoopbackTransport:
            """回环回放适配器: open_public 语义桩(本测试不做门禁语义,
            生产钉扎/公网由 test_rss_pinned_transport 独立回归)。"""

            def open(self, request, *, timeout=20):
                return opener.open(request, timeout=timeout)

            def open_public(self, request, *, timeout=20, pin_target=None):
                return opener.open(request, timeout=timeout)

        client = RssClient(
            configuration=configuration(),
            cache=Cache(),
            transport=_LoopbackTransport(),
            purpose_transport=lambda purpose: _LoopbackTransport(),
        )
        store = SqliteSubscriptionStore(repository)
        inputs = LocalInputs()
        inputs.feed = lambda url, **options: client.feed_items(url, **options)  # type: ignore[method-assign]
        service = inputs.make(store)
        url = f"http://127.0.0.1:{port}/feed.xml"

        preview = service.subscribe_manual_rss_payload({
            "url": url,
            "title": "Show",
            "group_name": "Group",
            "download_existing": False,
            "dry_run": True,
        })
        assert preview["item_count"] == 3
        assert preview["samples"][0].startswith("[Group] Show - 01")
        assert preview["cover"].startswith("/api/v1/media/image?")
        assert preview["initial_download_plan"]

        response = service.subscribe_manual_rss_payload({
            "url": url,
            "title": "Show",
            "group_name": "Group",
            "download_existing": True,
        })
        assert response["subscribed"] is True
        assert response["initial_downloads"]["submitted_count"] == 3
        bangumi = store.bangumi_by_rss(url)[0]
        assert bangumi["cover"].startswith("/api/v1/media/image?")
        assert bangumi["cover_remote"] == f"http://127.0.0.1:{port}/cover.jpg"
        assert bangumi["save_path"].endswith("/Season 1")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        repository.engine.dispose()
