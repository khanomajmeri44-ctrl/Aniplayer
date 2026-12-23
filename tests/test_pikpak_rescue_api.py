"""PikPak 救种任务 API: 登录权限与普通用户安全投影。"""
from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from ab_monitor.repositories.state import StateRepository
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
HASH = "a" * 40


def config_for(root: Path) -> AppConfig:
    return AppConfig(
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        app_releases_dir=root / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
    )


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        _ = client.app.state.runtime
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        yield client


def seed_rescue_item(tmp_path: Path) -> None:
    now = time.time()
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache(
        "pikpak_offload",
        "state",
        {
            "version": 1,
            "items": {
                HASH: {
                    "name": "Show 01",
                    "magnet": "magnet:?xt=secret",
                    "task_id": "T1",
                    "phase": "running",
                    "progress": 50.0,
                    "size": 1000,
                    "download_speed": 12.5,
                    "eta_seconds": 80,
                    "submitted_at": now - 600,
                    "updated_at": now,
                    "output_dir": "/secret/path",
                    "error": "magnet:?xt=secret",
                }
            },
        },
        ts=now,
    )


def test_rescue_tasks_endpoint_returns_safe_progress(client: TestClient, tmp_path: Path) -> None:
    seed_rescue_item(tmp_path)
    response = client.get("/api/v1/pikpak/rescue-tasks")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["stalled_hours"] == 360.0
    row = payload["items"][0]
    assert row["name"] == "Show 01"
    assert row["phase_label"] == "云端下载中"
    assert row["progress"] == 50.0
    assert row["size"] == 1000
    assert row["completed_size"] == 500
    assert row["download_speed"] == 12.5
    assert row["eta_seconds"] == 80
    assert row["queue_position"] == 0
    # 普通用户任务页不得出现磁力、服务器路径或原始错误。
    assert "magnet" not in row and "output_dir" not in row and "error" not in row


def test_rescue_tasks_endpoint_requires_login(client: TestClient) -> None:
    client.cookies.clear()
    response = client.get("/api/v1/pikpak/rescue-tasks")
    assert response.status_code in (401, 403)


def create_user(client: TestClient, username: str, permissions: list[str]) -> None:
    response = client.post("/api/users", json={
        "username": username,
        "password": "viewer-pass-1",
        "permissions": permissions,
    })
    assert response.status_code == 200, response.text


def login_as(client: TestClient, username: str) -> None:
    client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        headers={"Origin": "http://testserver"},
        json={"username": username, "password": "viewer-pass-1"},
    )
    assert response.status_code == 200, response.text


def test_rescue_tasks_visible_to_plain_monitor_viewer(client: TestClient, tmp_path: Path) -> None:
    seed_rescue_item(tmp_path)
    create_user(client, "viewer", ["monitor.view"])
    login_as(client, "viewer")
    response = client.get("/api/v1/pikpak/rescue-tasks")
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["name"] == "Show 01"


def test_rescue_tasks_forbidden_without_monitor_view(client: TestClient) -> None:
    create_user(client, "browser", ["mikan.browse"])
    login_as(client, "browser")
    response = client.get("/api/v1/pikpak/rescue-tasks")
    assert response.status_code == 403


@pytest.mark.parametrize(("endpoint", "operation"), [("bind", "bind"), ("test", "test")])
def test_connection_errors_use_stable_codes_and_hide_raw_provider_messages(client: TestClient, monkeypatch, endpoint, operation):
    from ab_monitor.services.pikpak import PikPakError, PikPakService

    def blocked(*args, **kwargs):
        raise PikPakError("HTTP 400 Insufficient storage https://fixture.test/?secret=private-123")

    monkeypatch.setattr(PikPakService, operation, blocked)
    response = client.post(f"/api/v1/pikpak/{endpoint}", json={"username": "test", "password": "demo"})
    assert response.status_code == 400
    payload = response.json()
    assert payload["code"] == "pikpak.reason.storage_full"
    assert "空间不足" in payload["message"] == payload["detail"]
    assert "private-123" not in response.text


@pytest.mark.parametrize("value", [False, True])
def test_rolling_is_explicitly_switchable_without_losing_other_settings(client: TestClient, value):
    before = client.get("/api/settings").json()["services"]
    assert before["pikpak_rolling_enabled"] is True
    response = client.post("/api/settings", json={"services": {"pikpak_rolling_enabled": value}})
    assert response.status_code == 200
    after = client.get("/api/settings").json()["services"]
    assert after["pikpak_rolling_enabled"] is value
    assert after["pikpak_enabled"] == before["pikpak_enabled"]
    assert after["pikpak_stalled_hours"] == before["pikpak_stalled_hours"]
    public = client.get("/api/v1/pikpak/rescue-tasks").json()
    assert public["rolling_enabled"] is value and not public["enabled"]
    assert "username" not in public
    assert "pikpak_password" not in after and "pikpak_refresh_token" not in after


def test_monitor_cannot_change_rolling_mode_or_read_connection_secrets(client: TestClient):
    create_user(client, "observer", ["monitor.view"])
    login_as(client, "observer")
    assert client.post("/api/settings", json={"services": {"pikpak_rolling_enabled": False}}).status_code == 403
    assert client.get("/api/v1/pikpak/status").status_code == 403
    for action in ("bind", "test", "unbind"):
        assert client.post(f"/api/v1/pikpak/{action}", json={}).status_code == 403


def test_rolling_window_is_private_and_invalidated_across_switches_and_reloads(client: TestClient):
    from runtime_test_support import graph_for

    store = graph_for(client.app.state.runtime).app_settings
    def change(patch):
        response = client.post("/api/settings", json={"services": patch})
        assert response.status_code == 200
        assert "pikpak_rolling_epoch" not in client.get("/api/settings").json()["services"]
        return store.private_payload()["services"].get("pikpak_rolling_epoch")

    first = change({"pikpak_rolling_enabled": False})
    assert first and first != "client-selected"
    assert first == change({"pikpak_rolling_enabled": False, "pikpak_rolling_epoch": "client-selected"})
    second = change({"pikpak_rolling_enabled": True})
    assert second and second != first
    assert second == change({"pikpak_stalled_hours": 2})
    store.patch_services({"pikpak_enabled": True})
    third = store.private_payload()["services"]["pikpak_rolling_epoch"]
    assert third not in {first, second}
    store.patch_services({"pikpak_refresh_token": "test-token"})
    assert change({}) == third


RETRY = "/api/v1/pikpak/rescue-tasks/retry"


def retry_fixture(client, monkeypatch):
    from ab_monitor.services.pikpak import PikPakService
    from runtime_test_support import graph_for

    graph_for(client.app.state.runtime).app_settings.patch_services({
        "pikpak_enabled": True, "pikpak_refresh_token": "fixture",
    })
    monkeypatch.setattr(PikPakService, "_proxy_ready", lambda self: True)
    app = PikPakService(client.app.state.runtime)
    now = time.time()
    # Same 12-character summary hash, different real tasks. No modern creation proof.
    rows = {key: {"phase": "complete", "name": name, "task_id": "private-task-" + name,
                  "file_id": "private-file", "retrieve_failed": True, "retrieve_attempts": 3,
                  "retrieve_error": "network https://private.invalid", "submitted_at": now - 500,
                  "updated_at": now - 100} for key, name in [(HASH, "first"), (HASH[:12] + "b" * 28, "second")]}
    app.repository.set_cache(app.namespace, app.state_key, {"version": 1, "items": rows}, ts=now)
    return app


def test_rescue_retry_is_scoped_to_one_failure_and_survives_duplicate_requests(client, monkeypatch):
    app = retry_fixture(client, monkeypatch)
    before = client.get("/api/v1/pikpak/rescue-tasks")
    assert "private" not in before.text and HASH not in before.text
    a, b = before.json()["items"]
    assert a["hash"] == b["hash"] and a["retry_id"] != b["retry_id"]
    assert client.post(RETRY, json={"retry_id": a["hash"]}).status_code == 422
    assert client.post(RETRY, json={"retry_id": "0" * 64}).status_code == 409
    body = {"retry_id": b["retry_id"]}
    for _ in range(2):
        response = client.post(RETRY, json=body)
        assert response.status_code == 202 and response.json() == {"ok": True, "queued": True}
    rows = client.get("/api/v1/pikpak/rescue-tasks").json()["items"]
    assert [bool(row.get("retry_pending")) for row in rows] == [False, True]
    app.capabilities = replace(app.capabilities, torrents=lambda: [])
    app.run_offload_cycle()
    state = list(app._load_state()["items"].values())
    assert state[0]["retrieve_failed"] and state[1]["retrieve"] == "queued"
    assert client.post(RETRY, json=body).status_code == 409


@pytest.mark.parametrize("permissions", [["monitor.view"], ["settings.manage"]])
def test_rescue_retry_needs_monitor_and_shared_account_control(client, monkeypatch, permissions):
    retry_fixture(client, monkeypatch)
    body = {"retry_id": client.get("/api/v1/pikpak/rescue-tasks").json()["items"][0]["retry_id"]}
    create_user(client, "readonly", permissions)
    login_as(client, "readonly")
    assert client.post(RETRY, json=body).status_code == 403
    client.cookies.clear()
    assert client.post(RETRY, json=body).status_code in (401, 403)
