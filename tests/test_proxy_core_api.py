"""Proxy-core HTTP API: admin gating, masking, egress composition, node ops."""
from __future__ import annotations

import json
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for, identity_for

BASE = "/api/v1/settings/proxy-core"


def make_app(tmp_path):
    return create_app(AppConfig(root_dir=tmp_path, legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py", state_db=tmp_path / "state.db", frontend_dist=tmp_path / "frontend-dist", upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases", host="127.0.0.1", port=0, public_https=False, worker_poll_seconds=0.25, worker_concurrency=2))


def _setup_admin(client: TestClient) -> None:
    assert client.post("/api/auth/setup", json={"username": "owner", "password": "synthetic-password"}).status_code == 200


def test_endpoint_gating_and_masking(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        assert client.get(BASE).status_code == 401
        _setup_admin(client)
        initial = client.get(BASE).json()
        assert initial["ok"] is True
        assert initial["settings"]["enabled"] is False
        assert initial["settings"]["subscription_url"] == ""
        assert initial["settings"]["subscription_url_set"] is False
        assert initial["runtime"]["running"] is False
        assert initial["runtime"]["binary_installed"] is False

        # 启用但未安装核心: 409 冲突提示; 其余设置保留, 接管自动关闭避免死出口。
        saved = client.put(BASE, json={
            "enabled": True, "use_for_app": True,
            "subscription_url": "https://panel.example/sub?token=sekret",
            "port": 7896, "controller_port": 19090,
        })
        assert saved.status_code == 409
        assert "自动关闭应用接管" in saved.text
        assert "sekret" not in saved.text
        state = client.get(BASE).json()
        assert state["settings"]["enabled"] is True
        assert state["settings"]["use_for_app"] is False
        assert state["settings"]["subscription_url_set"] is True
        assert state["settings"]["subscription_host"] == "panel.example"
        assert "sekret" not in json.dumps(client.get("/api/settings").json())
        assert client.put(BASE, json={"port": 80}).status_code == 422
        assert client.put(BASE, json={"nope": 1}).status_code == 422
        assert client.post(BASE + "/nodes/select", json={"name": "A"}).status_code == 409
        assert client.post(BASE + "/test").status_code == 422

        stopped = client.put(BASE, json={"enabled": False})
        assert stopped.status_code == 200
        stopped_state = stopped.json()
        assert stopped_state["settings"]["enabled"] is False
        assert stopped_state["settings"]["use_for_app"] is False
        assert stopped_state["settings"]["subscription_url"] == ""
        assert stopped_state["settings"]["subscription_url_set"] is True
        assert "sekret" not in stopped.text
        assert stopped_state["runtime"]["running"] is False


def test_core_takeover_composes_purpose_egress(tmp_path):
    from ab_monitor.outbound_proxy import proxy_for

    with TestClient(make_app(tmp_path)) as client:
        _setup_admin(client)
        client.put("/api/v1/settings/proxy", json={
            "enabled": True, "host": "upstream.example", "port": 8080,
            "ai_domains": {"models.example": True},
        })
        # 组装期真实的 RuntimeSettings 挂着 provider; 生产路径与之一致。
        view = graph_for(client.app.state.runtime).settings
        assert str(proxy_for(view, "mikan", "https://mikanani.me/")) == "http://upstream.example:8080"
        # 仅验证接管组合本身; 实际启动失败时 apply 会自动关闭接管。
        client.app.state.proxy_core.save_settings({"enabled": True, "use_for_app": True})
        client.app.state.runtime.refresh_proxy()
        assert str(proxy_for(view, "mikan", "https://mikanani.me/")) == "http://127.0.0.1:7896"
        # 未列入 ai_domains 的 AI 域名保持直连语义; 列入的走核心。
        assert proxy_for(view, "ai_model", "https://api.other.example/v1") is None
        assert str(proxy_for(view, "ai_model", "https://models.example/v1")) == "http://127.0.0.1:7896"
        assert client.get("/api/v1/settings/proxy").json()["via_core"] is True


def test_core_takeover_makes_ai_proxy_available_without_standalone_upstream(tmp_path):
    from ab_monitor.outbound_proxy import proxy_for

    with TestClient(make_app(tmp_path)) as client:
        _setup_admin(client)
        # 只启用核心接管, 不配置「代理与网络」的独立上游。
        client.app.state.proxy_core.save_settings({"enabled": True, "use_for_app": True})
        assert client.get("/api/v1/settings/proxy").json()["can_enable_ai_proxy"] is True
        assert client.get("/api/settings").json()["ai"]["proxy_available"] is True
        saved = client.post("/api/settings", json={"ai": {"providers": [{
            "id": "core-only", "base_url": "https://models.example/v1", "model": "model",
            "api_key": "synthetic-key", "use_proxy": True,
        }]}})
        assert saved.status_code == 200
        view = graph_for(client.app.state.runtime).settings
        assert str(proxy_for(view, "ai_model", "https://models.example/v1", ai_proxy_enabled=True)) == "http://127.0.0.1:7896"


def test_non_admin_gets_forbidden(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        _setup_admin(client)
        identity_for(client.app.state.runtime).create_user("manager", "manager-password", ["settings.manage"])
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": "manager", "password": "manager-password"})
        assert client.get(BASE).status_code == 403
        assert client.put(BASE, json={}).status_code == 403


def test_node_operations_with_fake_controller(tmp_path, monkeypatch):
    class FakeController:
        def nodes_view(self):
            return {"group": "AniPlayer", "selected": "B",
                    "nodes": [{"name": "A", "type": "Shadowsocks", "alive": True, "delay": 120},
                              {"name": "B", "type": "Trojan", "alive": True, "delay": None}]}

        def select(self, name, **kwargs):
            assert name == "A"

        def delay(self, name, **kwargs):
            return {"delay": 233}

        def group_delay(self, name, **kwargs):
            return {"A": 233, "B": 500}

    with TestClient(make_app(tmp_path)) as client:
        _setup_admin(client)
        manager = client.app.state.proxy_core
        monkeypatch.setattr(manager, "is_running", lambda: True)
        monkeypatch.setattr(manager, "controller", lambda: FakeController())
        nodes = client.get(BASE + "/nodes").json()
        assert [node["name"] for node in nodes["nodes"]] == ["A", "B"]
        assert nodes["selected"] == "B"
        selected = client.post(BASE + "/nodes/select", json={"name": "A"})
        assert selected.status_code == 200
        assert selected.json()["selected"] == "A"
        assert client.post(BASE + "/nodes/select", json={"name": ""}).status_code == 422
        delay = client.post(BASE + "/nodes/delay", json={"name": "A"}).json()
        assert delay["delay"] == 233
        group = client.post(BASE + "/nodes/delay", json={}).json()
        assert group["delays"] == {"A": 233, "B": 500}


def test_install_endpoint_and_audit_trail(tmp_path, monkeypatch):
    from ab_monitor.proxy_core.installer import ProxyCoreInstallError

    with TestClient(make_app(tmp_path)) as client:
        _setup_admin(client)
        manager = client.app.state.proxy_core
        calls: list = []

        def fake_install(version=None):
            calls.append(version)
            return {"ok": True, "binary": {"version": "v1.19.32", "sha256": "a" * 64}}

        monkeypatch.setattr(manager, "install", fake_install)
        installed = client.post(BASE + "/install", json={})
        assert installed.status_code == 200
        assert installed.json()["binary"]["version"] == "v1.19.32"
        assert calls == [None]

        def failing_install(version=None):
            raise ProxyCoreInstallError("核心下载失败")

        monkeypatch.setattr(manager, "install", failing_install)
        assert client.post(BASE + "/install", json={"version": 1}).status_code == 422
        assert client.post(BASE + "/install", json={}).status_code == 502

        client.put(BASE, json={"port": 8123, "controller_port": 19091})
        events = client.get("/api/v1/audit", params={"limit": 50}).json()["events"]
        actions = [event["action"] for event in events]
        assert "proxy.core.config_change" in actions
