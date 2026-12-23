"""Loopback controller client against a fake mihomo external controller."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ab_monitor.proxy_core.controller import CoreController, CoreControllerError


class FakeCore:
    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.requests: list[tuple[str, str, dict | None]] = []
        handler = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _json(self, payload: object, code: int = 200) -> None:
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {handler.secret}"

            def do_GET(self) -> None:
                handler.requests.append(("GET", self.path, None))
                if not self._authorized():
                    self._json({"message": "unauthorized"}, 401)
                    return
                if self.path == "/version":
                    self._json({"version": "v1.19.32", "meta": True})
                elif self.path == "/proxies":
                    self._json({"proxies": {
                        "AniPlayer": {"name": "AniPlayer", "type": "Selector", "now": "B", "all": ["A", "B", "DIRECT"]},
                        "A": {"name": "A", "type": "Shadowsocks", "history": [{"delay": 120}]},
                        "B": {"name": "B", "type": "Trojan", "history": []},
                        "DIRECT": {"name": "DIRECT", "type": "Direct", "history": []},
                    }})
                elif self.path == "/proxies/AniPlayer":
                    self._json({"name": "AniPlayer", "type": "Selector", "now": "B", "all": ["A", "B", "DIRECT"]})
                elif self.path.startswith("/proxies/A/delay"):
                    self._json({"delay": 240})
                else:
                    self._json({}, 404)

            def do_PUT(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                handler.requests.append(("PUT", self.path, body))
                if not self._authorized():
                    self._json({"message": "unauthorized"}, 401)
                    return
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_PATCH(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                handler.requests.append(("PATCH", self.path, body))
                if not self._authorized():
                    self._json({"message": "unauthorized"}, 401)
                    return
                self._json({}, 204)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_core() -> FakeCore:
    core = FakeCore("stub-secret")
    yield core
    core.close()


def test_version_requires_secret(fake_core: FakeCore) -> None:
    good = CoreController(fake_core.port, "stub-secret")
    assert good.version() == {"version": "v1.19.32", "meta": True}
    bad = CoreController(fake_core.port, "wrong-secret")
    with pytest.raises(CoreControllerError, match="拒绝"):
        bad.version()
    closed = CoreController(fake_core.port + 1, "stub-secret")
    with pytest.raises(CoreControllerError, match="无响应"):
        closed.version()


def test_nodes_view_parses_group_and_delays(fake_core: FakeCore) -> None:
    controller = CoreController(fake_core.port, "stub-secret")
    view = controller.nodes_view()
    assert view["group"] == "AniPlayer"
    assert view["selected"] == "B"
    names = [node["name"] for node in view["nodes"]]
    assert names == ["A", "B", "DIRECT"]
    delays = {node["name"]: node["delay"] for node in view["nodes"]}
    assert delays["A"] == 120
    assert delays["B"] is None


def test_select_validates_membership_and_sends_body(fake_core: FakeCore) -> None:
    controller = CoreController(fake_core.port, "stub-secret")
    with pytest.raises(CoreControllerError, match="不在当前策略组"):
        controller.select("C")
    controller.select("A")
    puts = [item for item in fake_core.requests if item[0] == "PUT"]
    assert puts[-1][1].startswith("/proxies/AniPlayer")
    assert puts[-1][2] == {"name": "A"}


def test_delay_provider_and_mode(fake_core: FakeCore) -> None:
    controller = CoreController(fake_core.port, "stub-secret")
    assert controller.delay("A") == {"delay": 240}
    controller.update_provider()
    controller.set_mode("global")
    patched = [item for item in fake_core.requests if item[0] == "PATCH"]
    assert patched[-1][2] == {"mode": "global"}
