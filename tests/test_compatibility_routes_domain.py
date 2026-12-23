"""The compatibility transport must operate without importing the old core."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_standalone_http_and_presentation_are_fixed_new_domain_facades():
    import inspect

    from ab_monitor.api.compatibility_handler import CompatibilityHandler
    from legacy_test_support import load_legacy_module

    standalone = load_legacy_module(ROOT / 'ab_bangumi_monitor.py')
    assert issubclass(standalone.Handler, CompatibilityHandler)
    for method in ('do_GET', 'do_POST', 'do_HEAD', 'serve_video', 'serve_transcode_hls'):
        assert getattr(standalone.Handler, method) is getattr(CompatibilityHandler, method)
    assert 'presentation_service.video_meta_payload' in inspect.getsource(standalone.Monitor.video_meta_payload)
    for name in ('parse_http_byte_range', 'redact_server_details', 'scrub_internal_payload'):
        assert '_http_rules.' in inspect.getsource(getattr(standalone, name))


def test_compatibility_handler_import_is_independent():
    program = """
import importlib.abc, sys
class RejectOldCore(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('old core import attempted: ' + fullname)
sys.meta_path.insert(0, RejectOldCore())
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.api.compatibility_ports import CompatibilityCapabilities
assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
assert 'monitor' not in CompatibilityHandler.__annotations__
assert not any(name.startswith('_') for name in CompatibilityCapabilities.__annotations__)
"""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "backend"))
    result = subprocess.run([sys.executable, "-c", program], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_compatibility_transport_reproduces_frozen_http_contracts():
    import json

    from ab_monitor.api.compatibility_handler import CompatibilityHandler
    from compatibility_route_scenarios import capture

    frozen = json.loads((ROOT / "tests/fixtures/compatibility-routes-d7d874a3.json").read_text())
    assert frozen["old_core_sha256"] == "f8a777b13e2e461e057a857262b19582ca81ac6e9787f2aa6aa1266acaed42fd"
    assert len(frozen["cases"]) == 711
    actual = capture(CompatibilityHandler)
    assert len(actual) == len(frozen["cases"])
    for expected, observed in zip(frozen["cases"], actual, strict=True):
        if expected.get("path") == "/api/transcode/hls/fixed/index.m3u8" and expected["status"] == 200:
            # Intentional transport change: growing EVENT manifests cannot be
            # reused from browser cache. Keep the historical fixture immutable.
            expected = {**expected, "headers": {**expected["headers"], "cache-control": "private, no-store"}}
        assert observed == expected, expected.get("case") or (expected["role"], expected["method"], expected["path"])


def test_video_presentation_and_ranges_match_real_frozen_rules():
    import copy
    import json

    from ab_monitor.api.http_rules import parse_http_byte_range
    from ab_monitor.playback.presentation import PlaybackPresentationService

    frozen = json.loads((ROOT / "tests/fixtures/compatibility-presentation-d7d874a3.json").read_text())
    for case in frozen["metadata"]:
        calls = []
        source = {
            "item": {
                "id": 3,
                "title": "fixture",
                "raw_title": "raw",
                "group_name": "fixture-group",
                "cover": "https://image.example/fixed",
                "bangumi_tv": {"subject": {"images": {"large": "https://image.example/large"}}},
            },
            "episode_status": {"state": "available"},
            "file": {
                "index": 0,
                "path": Path("/fixture/episode-1080P.mp4"),
                "name": "episode-1080P.mp4",
                "relative": "fixed.mp4",
                "size": 10,
                "source_label": "source",
                "media_info": {"fixture": True},
            },
            "files": [{"index": 0, "source_id": "fixed-source"}],
        }
        before = copy.deepcopy(source)

        def video(*args, calls=calls, source=source):
            calls.append(["video", list(args)])
            return source

        def metadata(path, calls=calls, case=case):
            calls.append(["probe", str(path)])
            return {
                "height": case["height"],
                "width": 1920,
                "codec_name": case["codec"],
                "pix_fmt": case["pixel"],
                "audio_codec": case["audio"],
                "profile": "fixture",
            }

        def duration(path, calls=calls):
            calls.append(["duration", str(path)])
            return 120.0

        def cover(url, calls=calls):
            calls.append(["cover", url, False])
            return "/static/fixed.webp"

        service = PlaybackPresentationService(
            video=video,
            metadata=metadata,
            duration=duration,
            cached_cover=cover,
            multi_variant=lambda case=case: case["multi"],
        )
        assert service.video_meta_payload(3, 1, 0) == case["result"]
        assert calls == case["calls"]
        assert source == before
    for case in frozen["ranges"]:
        if case["error"]:
            import pytest

            with pytest.raises(ValueError) as raised:
                parse_http_byte_range(case["header"], case["size"])
            assert [type(raised.value).__name__, str(raised.value)] == case["error"]
        else:
            result = parse_http_byte_range(case["header"], case["size"])
            assert (list(result) if result is not None else None) == case["result"]


def test_compatibility_server_owns_startup_and_shutdown():
    import http.client
    from types import SimpleNamespace

    from ab_monitor.api.compatibility_server import CompatibilityServer

    server = CompatibilityServer(SimpleNamespace())
    assert not server.ready()
    server.start()
    connection = http.client.HTTPConnection(*server.address, timeout=3)
    connection.request("GET", "/health")
    response = connection.getresponse()
    assert response.status == 200
    assert b'"ok":true' in response.read()
    connection.close()
    thread = server.thread
    assert thread is not None and thread.is_alive()
    server.close()
    assert not server.ready()
    assert not thread.is_alive()
    server.close()


def test_server_close_interrupts_an_incomplete_request_body(monkeypatch):
    import socket
    import threading
    from types import SimpleNamespace

    from ab_monitor.api.compatibility_handler import CompatibilityHandler
    from ab_monitor.api.compatibility_server import CompatibilityServer

    reading = threading.Event()
    original = CompatibilityHandler.read_json_body

    def read_body(handler, *args, **kwargs):
        reading.set()
        return original(handler, *args, **kwargs)

    monkeypatch.setattr(CompatibilityHandler, "read_json_body", read_body)
    auth = SimpleNamespace(COOKIE_NAME="session", verify_session=lambda cookie: None)
    server = CompatibilityServer(SimpleNamespace(web_auth=auth, private_paths=lambda: ()))
    server.start()
    client = socket.create_connection(server.address, timeout=3)
    try:
        client.sendall(b"POST /api/auth/setup HTTP/1.1\r\nHost: fixture\r\nContent-Length: 128\r\n\r\n{")
        owned = server.server
        assert owned is not None
        assert reading.wait(3), "the handler must reach the incomplete body before shutdown"
        with owned.condition:
            assert owned.active
        closed = threading.Event()
        closer = threading.Thread(target=lambda: (server.close(), closed.set()))
        closer.start()
        assert closed.wait(3), "closing must interrupt a stopped client, rather than hang on rfile.read"
        closer.join()
        assert not owned.active
        assert not server.ready()
    finally:
        client.close()
        server.close()


def test_only_declared_compatibility_routes_can_be_forwarded():
    import json

    from ab_monitor.api.compatibility_routes import EXACT_PATHS, is_declared_path

    frozen = json.loads((ROOT / "tests/fixtures/compatibility-routes-d7d874a3.json").read_text())
    paths = {case["path"].split("?")[0] for case in frozen["cases"] if "path" in case}
    for path in paths - {"/api/unknown"}:
        assert is_declared_path(path), path
    for path in [
        "/api/unknown",
        "/api/internal/anything",
        "/api/mikan/bangumi/-1",
        "/api/mikan/bangumi/nope",
        "/_legacy",
        "/legacy",
        "/api",
        "/not-static/foo",
    ]:
        assert not is_declared_path(path), path
    assert len(EXACT_PATHS) == 39
    assert is_declared_path("/api/transcode/hls/")
    assert is_declared_path("/static/")
