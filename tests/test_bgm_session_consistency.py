"""Owner-scoped session lifecycle and preference response boundaries, with no upstream traffic."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from ab_monitor import main
from ab_monitor.api.bangumi import build_bangumi_router
from ab_monitor.repositories.state import StateRepository
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_modern_architecture import config_for

SESSION = "/api/v1/bgm/session"
OWNER = "viewer"
SYNC = {"Origin": "http://testserver"}
ORIGINAL = {"cookie": "chii_auth=original", "ua": "sample", "bound_at": 42}
FRESH = {"cookie": "foo=1; chii_auth=fresh==; other=3", "ua": "client"}


@pytest.mark.parametrize("method", ["get", "patch", "rss"])
def test_preference_responses_expose_only_client_fields(tmp_path, monkeypatch, method):
    app = main.create_app(config_for(tmp_path))
    user = {"id": OWNER, "role": "user", "permissions": ["subscription.rss"]}
    monkeypatch.setattr(main, "_public_user", lambda *_: user)
    with TestClient(app, headers=SYNC) as client:
        rt = app.state.runtime
        private = {"bgm_session": ORIGINAL, "future_internal_record": {"key": "internal"}, "expected_user_id": "stale"}
        rt.repository.patch_preferences(OWNER, {**private, "ui_language": "ja", "player_volume": 0.65})
        expected = {"ui_language": "ja", "player_volume": 0.65}
        if method == "get":
            response = client.get("/api/v1/preferences")
        elif method == "patch":
            expected["mine_only"] = True
            response = client.patch("/api/v1/preferences", json={"mine_only": True})
        else:
            expected["manual_rss"] = {"filters": ["abc"], "requirements": "1080p", "download_existing": False}
            monkeypatch.setattr(rt.subscription_service, "subscribe_manual_rss_payload",
                                lambda _payload: {"ok": True, "manual_rss": expected["manual_rss"]})
            response = client.post("/api/v1/subscriptions/manual-rss", json={"url": "https://example.invalid/rss"})
        assert response.status_code == 200
        assert response.json()["preferences"] == expected
        assert "chii_auth" not in response.text
        assert rt.repository.get_preferences(OWNER) == {**private, **expected}


class Identity:
    def __init__(self, result="success"):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.result = result
        self.calls = 0

    @asynccontextmanager
    async def client(self, *args, **kwargs):
        yield self

    async def get(self, url, **kwargs):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await self.release.wait()
            if self.result == "timeout":
                raise TimeoutError
            if self.result == "empty":
                return SimpleNamespace(status_code=503, text="")
            if self.result == "partial":
                return SimpleNamespace(status_code=200, text='<h1>Hi! <a href="/user/a">First</a></h1>')
            name = "First"
        else:
            name = "Next"
        return SimpleNamespace(
            status_code=200,
            text=(f'<h1>Hi! <a href="/user/a">{name}</a></h1>'
                  f'<span class="avatarNeue" style="background-image:url(\'//lain.bgm.tv/pic/user/{name}.jpg\')">'),
        )


def app_with_storage(root, network):
    repo = StateRepository(root / "state.db")
    repo.initialize()
    app = FastAPI()
    runtime = SimpleNamespace(
        repository=repo, web_network=network,
        images=SimpleNamespace(bgm_proxied_url=lambda url: url and "/image/" + url.rsplit("/", 1)[1]),
    )
    app.include_router(build_bangumi_router(lambda: runtime, lambda: {"id": OWNER}))
    return app, repo


@pytest.mark.parametrize("result", ["success", "empty", "timeout", "partial"])
@pytest.mark.parametrize("replacement", ["unbind", "replace"])
def test_late_lookup_never_restores_or_replaces_a_binding(tmp_path, result, replacement):
    async def check():
        network = Identity(result)
        app, repo = app_with_storage(tmp_path, network)
        repo.patch_preferences(OWNER, {"bgm_session": ORIGINAL})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://app") as client:
            stale = asyncio.create_task(client.get(SESSION))
            await asyncio.wait_for(network.started.wait(), 5)
            if replacement == "unbind":
                assert (await client.delete(SESSION)).json()["bound"] is False
            else:
                assert (await client.post(SESSION, json=FRESH)).json()["nickname"] == "Next"
            same_db = StateRepository(tmp_path / "state.db")
            latest = same_db.patch_preferences(OWNER, {"ui_language": "ja"})
            same_db.engine.dispose()
            network.release.set()
            response = await stale
            assert response.status_code == 200
            assert repo.get_preferences(OWNER) == latest
            assert response.json() == (await client.get(SESSION)).json()
            assert "First" not in response.text and "chii_auth" not in response.text
            assert network.calls == (1 if replacement == "unbind" else 2)

    asyncio.run(check())


@pytest.mark.parametrize("prior", [None, {}, ORIGINAL])
@pytest.mark.parametrize("replacement", ["unbind", "replace"])
def test_pending_bind_cannot_undo_a_newer_completed_decision(tmp_path, prior, replacement):
    async def check():
        network = Identity()
        app, repo = app_with_storage(tmp_path, network)
        if prior is not None:
            repo.patch_preferences(OWNER, {"bgm_session": prior})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://app") as client:
            pending = asyncio.create_task(client.post(SESSION, json=ORIGINAL))
            await asyncio.wait_for(network.started.wait(), 5)
            if replacement == "unbind":
                await client.delete(SESSION)
            else:
                await client.post(SESSION, json=FRESH)
            latest = repo.get_preferences(OWNER)
            network.release.set()
            response = await pending
            assert response.status_code == 409
            assert repo.get_preferences(OWNER) == latest
            assert "chii_auth" not in response.text

    asyncio.run(check())


@pytest.mark.parametrize("result", ["partial", "empty", "timeout"])
def test_incomplete_identity_preserves_known_fields_and_cools_down(tmp_path, result):
    network = Identity(result)
    network.release.set()
    app, repo = app_with_storage(tmp_path, network)
    repo.patch_preferences(OWNER, {"bgm_session": {**ORIGINAL, "avatar": "https://example.invalid/pic.jpg"}})
    with TestClient(app) as client:
        for _ in range(2):
            body = client.get(SESSION).json()
            assert body["avatar"] == "/image/pic.jpg"
            assert body["nickname"] == ("First" if result == "partial" else None)
        assert network.calls == 1


@pytest.mark.parametrize("method", ["GET", "DELETE", "POST"])
def test_stale_owner_is_rejected_before_storage_or_network(tmp_path, method):
    network = Identity()
    network.release.set()
    app, repo = app_with_storage(tmp_path, network)
    before = repo.patch_preferences(OWNER, {"bgm_session": ORIGINAL})
    with TestClient(app) as client:
        response = client.request(method, SESSION, headers={"X-Expected-User-Id": "old-account"}, json=FRESH)
        assert response.status_code == 409
        assert repo.get_preferences(OWNER) == before
        assert not network.calls


@pytest.mark.parametrize("raw", [
    "chii_auth=", "other_chii_auth=name", 'chii_auth=""', "other=chii_auth=value",
    "chii_auth=one; chii_auth =two", "chii_auth; chii_auth=two",
    "chii_auth=first; chii_auth=second", "chii_auth=one\nother=two", "chii_auth=\t",
])
def test_binding_requires_one_nonempty_auth_value(tmp_path, raw):
    network = Identity()
    network.release.set()
    app, repo = app_with_storage(tmp_path, network)
    with TestClient(app) as client:
        response = client.post(SESSION, json={"cookie": raw})
        assert response.status_code == 400
        assert repo.get_preferences(OWNER) == {} and not network.calls
        assert raw not in response.text


@pytest.mark.parametrize("outcome", ["success", "partial", "empty", "timeout"])
def test_login_preserves_ordinary_changes_and_clears_only_binding_on_logout(tmp_path, outcome):
    async def check():
        network = Identity(outcome)
        app, repo = app_with_storage(tmp_path, network)
        headers = {"X-Expected-User-Id": OWNER}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://app", headers=headers) as client:
            pending = asyncio.create_task(client.post(SESSION, json=FRESH))
            await asyncio.wait_for(network.started.wait(), 5)
            repo.patch_preferences(OWNER, {"ui_language": "ja"})
            network.release.set()
            response = await pending
            assert response.status_code == 200 and response.json()["bound"]
            assert response.json()["verified"] == (outcome in {"success", "partial"})
            view = await client.get(SESSION)
            assert view.json()["bound"] and network.calls == 1
            assert "chii_auth" not in view.text + response.text
            assert repo.get_preferences(OWNER)["bgm_session"]["cookie"] == FRESH["cookie"]
            assert not (await client.delete(SESSION)).json()["bound"]
            assert not (await client.get(SESSION)).json()["bound"]
            stored = repo.get_preferences(OWNER)
            assert stored["ui_language"] == "ja"
            assert set(stored["bgm_session"]) == {"revision"}
            assert repo.get_preferences("unrelated") == {}

    asyncio.run(check())


@pytest.mark.parametrize(("method", "url", "payload"), [
    ("POST", SESSION, {"cookie": ["synthetic-sensitive"]}),
    ("POST", SESSION, {"cookie": "synthetic-sensitive" * 500}),
    ("POST", SESSION, {"ua": "synthetic-sensitive"}),
    ("PATCH", "/api/v1/preferences", {"player_volume": "synthetic-sensitive"}),
])
def test_invalid_requests_keep_field_diagnostics_without_reflecting_request_data(
    tmp_path, monkeypatch, method, url, payload,
):
    app = main.create_app(config_for(tmp_path))
    monkeypatch.setattr(main, "_public_user", lambda *_: {"id": OWNER, "role": "user", "permissions": []})
    with TestClient(app, headers=SYNC) as client:
        response = client.request(method, url, json=payload)
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail and all(item["loc"][0] == "body" and item["type"] for item in detail)
        assert "synthetic-sensitive" not in response.text
        assert all("input" not in item and "ctx" not in item for item in detail)


@pytest.mark.parametrize("method", ["GET", "DELETE", "POST"])
def test_conflicting_owner_headers_never_select_a_binding(tmp_path, method):
    network = Identity()
    network.release.set()
    app, repo = app_with_storage(tmp_path, network)
    before = repo.patch_preferences(OWNER, {"bgm_session": ORIGINAL})
    with TestClient(app) as client:
        response = client.request(method, SESSION, headers=[
            ("X-Expected-User-Id", OWNER), ("X-Expected-User-Id", "other-user"),
        ], json=FRESH)
        assert response.status_code == 409
        assert repo.get_preferences(OWNER) == before
        assert not network.calls
