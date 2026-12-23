from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.capabilities.metadata import TmdbCapabilities
from ab_monitor.config import AppConfig
from ab_monitor.integrations.capabilities import LegacyNetworkAdapter
from ab_monitor.integrations.tmdb import TmdbClient
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for

import ab_bangumi_monitor as core


def test_runtime_proxy_refresh_rebuilds_only_when_route_changes(tmp_path, monkeypatch):
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.settings = core.Settings.from_env()
    monitor.app_settings = core.AppSettingsStore(tmp_path / "absent.json")
    monitor.cache = SimpleNamespace()
    monitor._build_configuration_service()
    created = []
    for name in ("BangumiClient", "RssClient", "MikanClient", "QbClient"):
        monkeypatch.setattr(core, name, lambda *args, _name=name: created.append(_name) or SimpleNamespace())
    monitor.refresh_proxy_configuration()
    count = len(created)
    monitor.refresh_proxy_configuration()
    assert len(created) == count
    monitor.app_settings.data["services"][core.CONFIG_KEY] = {"version": 1, "enabled": True, "host": "127.0.0.1", "port": 17898}
    monitor.refresh_proxy_configuration()
    assert core.proxy_for(monitor.settings, "mikan") == "http://127.0.0.1:17898"
    assert len(created) > count


def test_tmdb_uses_function_route(tmp_path, monkeypatch):
    from ab_monitor.outbound_proxy import PurposeOpener
    seen = []
    def open_request(self, request, **kwargs):
        seen.append(self.purpose)
        return io.BytesIO(b'{"ok":true}')
    monkeypatch.setattr(PurposeOpener, 'open', open_request)
    configuration = SimpleNamespace(private_payload=lambda: {"metadata": {"tmdb_bearer_token": "synthetic"}})
    network = LegacyNetworkAdapter(SimpleNamespace(proxy_config_provider=lambda: {}), lambda: 3, lambda: None)
    capabilities = TmdbCapabilities(configuration, SimpleNamespace(), network)
    assert TmdbClient(capabilities)._request("test") == {"ok": True}
    assert seen == ['tmdb']


def config_for(root):
    return AppConfig(root_dir=root, legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py", state_db=root / "state.db", frontend_dist=root / "frontend-dist", upload_dir=root / "uploads", app_releases_dir=root / "app-releases", host="127.0.0.1", port=0, public_https=False, worker_poll_seconds=0.25, worker_concurrency=2)


def test_proxy_api_rejects_bad_json_and_refreshes_routes(tmp_path):
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.get("/api/v1/server/proxy").status_code == 401
        response = client.post("/api/auth/setup", json={"username": "owner", "password": "synthetic-password"})
        assert response.status_code == 200
        response = client.post("/api/v1/server/proxy", content="{broken", headers={"content-type": "application/json"})
        assert response.status_code == 422
        response = client.post("/api/v1/server/proxy", json={"enabled": False, "use_for_app": True, "port": 17998, "auth_user": "audit", "auth_password": "synthetic-proxy-pass"})
        assert response.status_code == 200
        assert graph_for(app.state.runtime).settings.outbound_proxy is None
        assert "synthetic-proxy-pass" not in json.dumps(response.json())
        assert "synthetic-proxy-pass" not in json.dumps(client.get("/api/settings").json())
        assert client.post("/api/v1/server/proxy", json={"enabled": "false"}).status_code == 422
