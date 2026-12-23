"""Passwordless visitor sessions: watch-only scope and immediate revocation."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def _client(tmp_path: Path):
    config = AppConfig.from_env()
    config.root_dir = tmp_path
    config.state_db = tmp_path / "state.db"
    config.upload_dir = tmp_path / "uploads"
    config.legacy_module = ROOT / "ab_bangumi_monitor.py"
    client = TestClient(create_app(config), base_url="http://testserver")
    with client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "owner-password-1"}).status_code == 200
        yield client


def _create_user(client: TestClient, username: str, password: str, permissions: list[str]) -> None:
    response = client.post("/api/users", json={
        "username": username,
        "password": password,
        "permissions": permissions,
        "daily_traffic_limit_gb": 0,
    })
    assert response.status_code == 200, response.text


def _guest_login(client: TestClient) -> str:
    assert client.post("/api/auth/logout", json={}).status_code == 200
    response = client.post("/api/v1/auth/guest", json={})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["authenticated"] is True
    assert payload["user"]["role"] == "guest"
    assert payload["user"]["permissions"] == []
    token = client.cookies.get("ab_monitor_session")
    assert token
    assert client.cookies.get("ab_monitor_guest_device")
    assert str(payload["user"]["id"]).startswith("guest:")
    return token


def test_guest_access_toggle_and_watch_only_scope(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert client.get("/api/v1/auth/guest").json() == {
            "ok": True,
            "initialized": True,
            "enabled": False,
        }
        assert client.post("/api/v1/auth/guest", json={}).status_code == 403

        enabled = client.post("/api/v1/users/guest-access", json={"enabled": True})
        assert enabled.status_code == 200
        assert enabled.json() == {"ok": True, "guest_access": True}
        assert client.get("/api/v1/users/guest-access").json() == {"ok": True, "guest_access": True}
        assert client.get("/api/v1/auth/guest").json()["enabled"] is True

        _guest_login(client)
        assert client.get("/api/v1/auth/state").json()["user"]["role"] == "guest"

        # Library and playback metadata remain readable.
        assert client.get("/api/v1/catalog").status_code == 200
        assert client.get("/api/v1/library/1/episodes").status_code != 403
        assert client.get("/api/v1/preferences").json() == {"ok": True, "preferences": {}}
        assert client.get("/api/v1/watch-progress").json() == {"ok": True, "items": {}}
        progress_item = client.get("/api/v1/watch-progress/item?bangumi_id=1&episode=1&file=0")
        assert progress_item.status_code == 200 and progress_item.json()["item"] is None
        # Playback compatibility accepts the guest (missing media is a 400, not 403).
        assert client.get("/api/video/meta?bangumi_id=1&episode=1&file=0").status_code != 403
        assert client.get("/api/subtitles?bangumi_id=1&episode=1&file=0").status_code != 403

        # Everything outside watching is denied.
        assert client.get("/api/v1/watch-rooms").status_code == 403
        assert client.get("/api/v1/users/guest-access").status_code == 403
        assert client.get("/api/users").status_code == 403
        assert client.get("/api/jobs").status_code == 403
        assert client.get("/api/settings").status_code == 403
        assert client.patch("/api/v1/preferences", json={"player_volume": 0.5}).status_code == 403
        saved = client.put("/api/v1/watch-progress", json={
            "bangumi_id": 1, "episode": 1, "file": 0, "position": 10, "duration": 100,
        })
        assert saved.status_code == 200, saved.text
        assert client.get("/api/v1/watch-progress").json()["items"]["1:1:0"]["position"] == 10
        assert client.get("/api/v1/watch-progress/item?bangumi_id=1&episode=1&file=0").json()["item"]["position"] == 10
        assert client.post("/api/user-follow", json={"bangumi_id": 1, "follow": True}).status_code == 403

        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.get("/api/v1/auth/state").json()["authenticated"] is False


def test_disabling_guest_access_revokes_existing_guest_sessions(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert client.post("/api/v1/users/guest-access", json={"enabled": True}).status_code == 200
        guest_token = _guest_login(client)

        # A normal account can still sign in from the same browser and manage access.
        assert client.post("/api/auth/login", json={
            "username": "owner", "password": "owner-password-1",
        }).status_code == 200
        assert client.post("/api/v1/users/guest-access", json={"enabled": False}).status_code == 200

        client.cookies.set("ab_monitor_session", guest_token, path="/")
        assert client.get("/api/v1/auth/state").json()["authenticated"] is False
        assert client.get("/api/v1/catalog").status_code == 401

        # Re-enabling must not resurrect the old cookie.
        client.cookies.clear()
        assert client.post("/api/auth/login", json={
            "username": "owner", "password": "owner-password-1",
        }).status_code == 200
        assert client.post("/api/v1/users/guest-access", json={"enabled": True}).status_code == 200
        client.cookies.set("ab_monitor_session", guest_token, path="/")
        assert client.get("/api/v1/catalog").status_code == 401


def test_guest_progress_is_per_device_and_survives_relogin(tmp_path: Path) -> None:
    with _client(tmp_path) as admin:
        assert admin.post("/api/v1/users/guest-access", json={"enabled": True}).status_code == 200
        guest_a = TestClient(admin.app, base_url="http://testserver")
        guest_b = TestClient(admin.app, base_url="http://testserver")
        try:
            _guest_login(guest_a)
            device_a = guest_a.cookies.get("ab_monitor_guest_device")
            saved = guest_a.put("/api/v1/watch-progress", json={
                "bangumi_id": 7, "episode": 2, "file": 0, "position": 42, "duration": 100,
            })
            assert saved.status_code == 200, saved.text
            assert guest_a.get("/api/v1/watch-progress").json()["items"]["7:2:0"]["position"] == 42

            _guest_login(guest_b)
            device_b = guest_b.cookies.get("ab_monitor_guest_device")
            assert device_a and device_b and device_a != device_b
            assert guest_b.get("/api/v1/watch-progress").json()["items"] == {}

            assert guest_a.post("/api/auth/logout", json={}).status_code == 200
            _guest_login(guest_a)
            assert guest_a.cookies.get("ab_monitor_guest_device") == device_a
            assert guest_a.get("/api/v1/watch-progress").json()["items"]["7:2:0"]["position"] == 42
        finally:
            guest_a.close()
            guest_b.close()


def test_guest_access_requires_accounts_and_manage_permission(tmp_path: Path) -> None:
    config = AppConfig.from_env()
    config.root_dir = tmp_path
    config.state_db = tmp_path / "state.db"
    config.upload_dir = tmp_path / "uploads"
    config.legacy_module = ROOT / "ab_bangumi_monitor.py"
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.get("/api/v1/auth/guest").json()["initialized"] is False
        assert client.post("/api/v1/auth/guest", json={}).status_code == 400
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "owner-password-1"}).status_code == 200
        _create_user(client, "viewer", "viewer-pass-1", ["monitor.view"])
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.post("/api/auth/login", json={"username": "viewer", "password": "viewer-pass-1"}).status_code == 200
        assert client.post("/api/v1/users/guest-access", json={"enabled": True}).status_code == 403


def test_guest_setting_and_session_survive_sqlite_reload(tmp_path: Path) -> None:
    from ab_monitor.identity.sqlite import SqliteAuthStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteAuthStore(repository, tmp_path / "auth.json", lock_path=tmp_path / "auth.lock")
    store.create_first_user("owner", "owner-password-1")
    store.set_guest_access(True)
    device_id = "0123456789abcdef0123456789abcdef"
    token = store.make_guest_session(device_id)

    restarted = SqliteAuthStore(repository, tmp_path / "auth.json", lock_path=tmp_path / "auth.lock")
    assert restarted.guest_access_enabled() is True
    guest = restarted.verify_session(token)
    assert guest["role"] == "guest"
    assert guest["id"] == f"guest:{device_id}"
    assert guest["guest_device"] == device_id
