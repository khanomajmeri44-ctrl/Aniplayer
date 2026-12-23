"""Tests for the tree-structured permission system (V2)."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _tree_leaves(nodes):
    leaves = []
    for node in nodes:
        children = node.get("children") or []
        if children:
            leaves.extend(_tree_leaves(children))
        else:
            leaves.append(node)
    return leaves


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


def _login(client: TestClient, username: str, password: str) -> None:
    assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200


def _create_user(client: TestClient, username: str, password: str, permissions: list[str]) -> None:
    response = client.post("/api/users", json={
        "username": username,
        "password": password,
        "permissions": permissions,
        "daily_traffic_limit_gb": 0,
    })
    assert response.status_code == 200, response.text
    assert client.post("/api/auth/logout", json={}).status_code == 200
    _login(client, username, password)


def test_permission_tree_consistency() -> None:
    sys.path.insert(0, str(ROOT))
    import ab_bangumi_monitor as legacy

    tree = legacy.PERMISSION_TREE
    leaves = _tree_leaves(tree)
    ids = [leaf["id"] for leaf in leaves]
    assert len(ids) == len(set(ids)), "duplicate permission id in tree"
    assert all(leaf.get("label") for leaf in leaves)
    # Every tree leaf is a valid permission and vice versa (union with legacy groups).
    assert set(ids) <= set(legacy.ALL_PERMISSIONS)
    for legacy_group in legacy.PERMISSION_GROUPS:
        for perm in legacy_group["permissions"]:
            assert perm["id"] in set(legacy.ALL_PERMISSIONS)
    # The three new fine-grained permissions exist.
    assert {"media.manage", "diagnostics.view", "quark.manage"} <= set(ids)
    assert "subscription.rss" in set(ids)


def test_manual_rss_requires_its_own_permission_and_rejects_private_targets(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        # The owner has every permission: the route is wired and SSRF preflight
        # rejects a loopback feed before any network access.
        response = client.post(
            "/api/v1/subscriptions/manual-rss",
            json={"url": "http://127.0.0.1/feed", "dry_run": True},
        )
        assert response.status_code == 422
        assert "公网" in response.json()["detail"]

        _create_user(client, "rssviewer", "rssviewer-pass-1", ["monitor.view"])
        denied = client.post(
            "/api/v1/subscriptions/manual-rss",
            json={"url": "https://example.com/feed.xml", "dry_run": True},
        )
        assert denied.status_code == 403


def test_manual_rss_habits_are_isolated_per_account(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _create_user(client, "rssuser", "rssuser-pass-1", ["monitor.view"])
        habit = {
            "requirements": "1080p 简体",
            "filters": ["RAW", "720p"],
            "download_existing": False,
        }
        saved = client.patch("/api/v1/preferences", json={"manual_rss": habit})
        assert saved.status_code == 200
        assert saved.json()["preferences"]["manual_rss"] == habit
        assert client.get("/api/v1/preferences").json()["preferences"]["manual_rss"] == habit

        assert client.post("/api/auth/logout", json={}).status_code == 200
        _login(client, "owner", "owner-password-1")
        _create_user(client, "rssuser2", "rssuser-pass-2", ["monitor.view"])
        assert "manual_rss" not in client.get("/api/v1/preferences").json()["preferences"]


def test_manual_rss_route_saves_the_account_habit(tmp_path: Path, monkeypatch) -> None:
    with _client(tmp_path) as client:
        runtime = client.app.state.runtime
        seen: dict = {}

        def fake_subscribe(payload: dict) -> dict:
            seen.update(payload)
            return {
                "ok": True,
                "dry_run": bool(payload.get("dry_run")),
                "subscribed": False,
                "already_subscribed": False,
                "title": "Show",
                "manual_rss": {
                    "requirements": payload.get("requirements", ""),
                    "filters": payload.get("filters", []),
                    "download_existing": bool(payload.get("download_existing")),
                },
            }

        monkeypatch.setattr(runtime.subscription_service, "subscribe_manual_rss_payload", fake_subscribe)
        response = client.post("/api/v1/subscriptions/manual-rss", json={
            "url": "https://example.com/feed.xml",
            "requirements": "1080p 简体",
            "filters": ["720p"],
            "download_existing": False,
            "dry_run": True,
        })
        assert response.status_code == 200
        assert seen["url"] == "https://example.com/feed.xml"
        assert seen["download_existing"] is False
        assert response.json()["preferences"]["manual_rss"] == {
            "requirements": "1080p 简体",
            "filters": ["720p"],
            "download_existing": False,
        }
        persisted = client.get("/api/v1/preferences").json()["preferences"]["manual_rss"]
        assert persisted == {"requirements": "1080p 简体", "filters": ["720p"], "download_existing": False}


def test_manual_rss_manage_routes_list_update_and_delete(tmp_path: Path, monkeypatch) -> None:
    with _client(tmp_path) as client:
        runtime = client.app.state.runtime
        monkeypatch.setattr(runtime.subscription_service, "refresh", lambda **kwargs: None)
        store = runtime.subscription_store
        rss_id = 2_000_000_001
        bangumi_id = 2_000_000_002
        store.upsert_rss({"id": rss_id, "url": "https://example.com/feed.xml", "name": "Show", "parser": "rss"})
        store.upsert_bangumi({
            "id": bangumi_id,
            "rss_link": "https://example.com/feed.xml",
            "official_title": "Show",
            "group_name": "Group",
            "season": 1,
            "filter": "720p",
            "save_path": "/downloads/Show/Season 1",
        })
        listed = client.get("/api/v1/subscriptions/manual-rss")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["rss_id"] == rss_id
        assert items[0]["source_host"] == "example.com"
        assert "url" not in items[0] and "save_path" not in items[0]

        updated = client.patch(f"/api/v1/subscriptions/manual-rss/{rss_id}", json={
            "title": "New Show",
            "group_name": "New Group",
            "season": 2,
            "filters": ["1080p", "合集"],
        })
        assert updated.status_code == 200
        assert updated.json()["item"]["title"] == "New Show"
        assert updated.json()["item"]["filters"] == ["1080p", "合集"]
        assert client.get("/api/v1/subscriptions/manual-rss").json()["items"][0]["season"] == 2

        deleted = client.delete(f"/api/v1/subscriptions/manual-rss/{rss_id}")
        assert deleted.status_code == 200
        assert "已下载" in deleted.json()["message"]
        assert client.get("/api/v1/subscriptions/manual-rss").json()["items"] == []


def test_media_manage_grants_media_root_access(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _create_user(client, "librarian", "librarian-pass-1", ["media.manage"])
        # librarian passes the media gate...
        assert client.get("/api/v1/media-roots").status_code == 200
        # A gate-passing action on a missing root surfaces 404, not 403.
        assert client.post("/api/v1/media-roots/999/validate").status_code == 404
        # ...but stays out of admin-only surfaces.
        assert client.get("/api/v1/server/port").status_code == 403
        # /api/users rides the legacy proxy: its users.manage gate must also hold.
        assert client.get("/api/users").status_code == 403


def test_diagnostics_view_grants_readonly_diagnostics(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _create_user(client, "watcher", "watcher-pass-1", ["diagnostics.view"])
        assert client.get("/api/v1/diagnostics").status_code == 200
        assert client.get("/api/v1/audit").status_code == 200
        # Read-only: settings mutations stay forbidden.
        assert client.post("/api/settings/test-ai", json={}).status_code == 403


def test_plain_viewer_keeps_blocked_from_new_permissions(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _create_user(client, "viewer", "viewer-pass-1", ["monitor.view"])
        assert client.get("/api/v1/media-roots").status_code == 403
        assert client.get("/api/v1/diagnostics").status_code == 403


def test_users_payload_exposes_permission_tree(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _create_user(client, "manager", "manager-pass-1", ["users.manage"])
        _login(client, "manager", "manager-pass-1")
        payload = client.get("/api/users").json()
        tree = payload.get("permission_tree")
        assert isinstance(tree, list) and tree
        domains = {node["id"] for node in tree}
        assert {"library", "discover", "media", "admin"} <= domains


def test_client_transcode_is_default_on_and_only_its_permission_allows_changes(tmp_path: Path) -> None:
    key = "player_client_transcode"
    edit_permission = "playback.client_transcode"
    with _client(tmp_path) as client:
        matrix = client.get("/api/users").json()
        assert edit_permission in {leaf["id"] for leaf in _tree_leaves(matrix["permission_tree"])}
        assert edit_permission not in matrix["default_permissions"]

        _create_user(client, "viewer", "viewer-password-1", ["monitor.view"])
        assert client.get("/api/v1/preferences").json()["preferences"].get(key, True) is True
        denied = client.patch("/api/v1/preferences", json={key: False, "player_muted": True})
        assert denied.status_code == 403
        preferences = client.get("/api/v1/preferences").json()["preferences"]
        assert key not in preferences
        assert not preferences.get("player_muted")

        client.post("/api/auth/logout", json={})
        _login(client, "owner", "owner-password-1")
        _create_user(client, "editor", "editor-password-1", ["monitor.view", edit_permission])
        assert client.get("/api/v1/preferences").json()["preferences"].get(key, True) is True
        assert client.patch("/api/v1/preferences", json={key: "false"}).status_code == 422
        for enabled in (False, True):
            assert client.patch("/api/v1/preferences", json={key: enabled}).status_code == 200
            assert client.get("/api/v1/preferences").json()["preferences"][key] is enabled
