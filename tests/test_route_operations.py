"""Public operation IDs must identify a single verb, even on shared handlers."""

from __future__ import annotations

import warnings

from ab_monitor.main import create_app


def test_application_exposes_unique_operations_including_head():
    with warnings.catch_warnings():
        warnings.filterwarnings("error", message="Duplicate Operation ID.*")
        schema = create_app().openapi()
    methods = {"get", "put", "post", "patch", "delete", "head", "options", "trace"}
    operations = [(path, method, endpoint["operationId"]) for path, row in schema["paths"].items()
                  for method, endpoint in row.items() if method in methods]
    assert len(operations) == len({op for _, _, op in operations})
    for path in ("/legacy", "/api/v1/library/{bangumi_id}/extras/{key}"):
        for method in ("get", "head"):
            assert schema["paths"][path][method]["operationId"].endswith("_" + method)


def test_account_and_provider_routes_keep_their_distinct_permissions(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    from ab_monitor import main
    from ab_monitor.config import AppConfig
    from fastapi.testclient import TestClient

    config = AppConfig(
        root_dir=tmp_path, legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py",
        state_db=tmp_path / "test.db", frontend_dist=tmp_path / "dist", upload_dir=tmp_path / "uploads",
        app_releases_dir=tmp_path / "releases", host="127.0.0.1", port=0,
        worker_poll_seconds=0.25, worker_concurrency=1, public_https=False,
    )
    calls = []

    def qr():
        calls.append("qr")
        return {"ready": True}

    def status():
        calls.append("status")
        return {"ok": True, "bound": False}

    origin = {"Origin": "http://testserver"}
    app = create_app(config)
    principal = None
    monkeypatch.setattr(main, "_public_user", lambda *_: principal)
    with TestClient(app) as client:
        agent = app.state.agent
        monkeypatch.setattr(agent, "quark", SimpleNamespace(tv_login_qr=qr))
        monkeypatch.setattr(agent, "pikpak", SimpleNamespace(status_summary=status))
        for path in ("/api/v1/account/email", "/api/v1/invites", "/api/v1/bgm/session", "/api/v1/pikpak/status"):
            assert client.get(path).status_code == 401
        assert client.post("/api/v1/quark/login/tv/qr", headers=origin).status_code == 401
        principal = {"id": "tester", "role": "user", "permissions": ["monitor.view"]}
        assert client.get("/api/v1/bgm/session").json()["bound"] is False
        assert client.get("/api/v1/invites").status_code == 403
        assert client.get("/api/v1/pikpak/status").status_code == 403
        assert client.post("/api/v1/quark/login/tv/qr", headers=origin).status_code == 403
        assert not calls
        principal["permissions"] = ["quark.manage"]
        assert client.post("/api/v1/quark/login/tv/qr", headers=origin).json()["ready"] is True
        assert client.get("/api/v1/pikpak/status").status_code == 403
        principal["permissions"] = ["settings.manage"]
        assert client.post("/api/v1/quark/login/tv/qr", headers=origin).json()["ready"] is True
        assert client.get("/api/v1/pikpak/status").json()["bound"] is False
        assert calls == ["qr", "qr", "status"]
        assert client.get("/legacy").status_code == client.head("/legacy").status_code == 410
