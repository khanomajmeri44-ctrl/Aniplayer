from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.integrations.dandanplay import DandanplayError
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for

ROOT = Path(__file__).resolve().parents[1]
BASE = "/api/v1/danmaku/danmu"


def test_personal_danmu_binding_is_private_and_independent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = AppConfig.from_env()
    config.root_dir = tmp_path
    config.state_db = tmp_path / "state.db"
    config.upload_dir = tmp_path / "uploads"
    config.legacy_module = ROOT / "ab_bangumi_monitor.py"
    config.public_https = False

    provider = AsyncMock()
    provider.renew_user_token.side_effect = ["fixture-renewed-a", "fixture-renewed-b",
                                            DandanplayError("fixture sensitive provider error", auth_error=True)]
    with TestClient(create_app(config), base_url="http://testserver") as client:
        def login(username: str, password: str) -> None:
            client.cookies.clear()
            assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200

        assert client.put(f"{BASE}/account", json={"token": "fixture-a"}).status_code == 401
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "owner-password-1"}).status_code == 200
        graph_for(client.app.state.runtime).app_settings.update_from_payload(
            {"danmaku": {"user_token": "fixture-old-global"}}
        )
        assert client.get(f"{BASE}/status").json() == {"ok": True, "logged_in": False}
        monkeypatch.setattr(client.app.state.danmaku, "client", lambda: provider)

        bound = client.put(f"{BASE}/account", json={"token": "fixture-a"})
        assert bound.status_code == 200, bound.text
        assert bound.json() == {"ok": True, "logged_in": True}
        assert client.post("/api/users", json={"username": "viewer", "password": "viewer-password-1",
                                               "permissions": ["monitor.view"], "daily_traffic_limit_gb": 0}).status_code == 200
        login("viewer", "viewer-password-1")
        assert client.get(f"{BASE}/status").json() == {"ok": True, "logged_in": False}
        assert client.post(f"{BASE}/send", json={"episode_id": 10, "text": "hello"}).status_code == 409

        assert client.put(f"{BASE}/account", json={"token": "fixture-b"}).json() == {"ok": True, "logged_in": True}
        invalid = client.put(f"{BASE}/account", json={"token": "fixture-invalid"})
        assert invalid.status_code == 422
        assert "fixture" not in invalid.text
        assert client.post(f"{BASE}/send", json={"episode_id": 10, "text": "hello"}).status_code == 200
        provider.post_comment.assert_awaited_once_with(10, "fixture-renewed-b", {"p": 0.0, "v": 0, "c": 0xFFFFFF, "m": "hello"})
        assert client.delete(f"{BASE}/account").json() == {"ok": True, "logged_in": False}

        login("owner", "owner-password-1")
        assert client.get(f"{BASE}/status").json() == {"ok": True, "logged_in": True}
        provider.post_comment.side_effect = DandanplayError("expired", auth_error=True)
        assert client.post(f"{BASE}/send", json={"episode_id": 10, "text": "hello"}).status_code == 409
        assert client.get(f"{BASE}/status").json() == {"ok": True, "logged_in": False}


def test_renew_checks_real_client_protocol_and_disallows_redirects() -> None:
    import asyncio

    import httpx
    from ab_monitor.integrations.dandanplay import DandanplayClient, DandanplayConfig

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "api.dandanplay.net"
        assert request.url.path == "/api/v2/login/renew"
        assert request.headers["X-AppId"] == "fixture-app"
        assert request.headers["X-Signature"]
        if request.headers["Authorization"] == "Bearer fixture-valid":
            return httpx.Response(200, json={"success": True, "token": "fixture-renewed"})
        return httpx.Response(307, headers={"Location": "https://elsewhere.invalid/"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            provider = DandanplayClient(client, DandanplayConfig(True, "fixture-app", ("fixture",), "", "1.0"))
            assert await provider.renew_user_token("fixture-valid") == "fixture-renewed"
            with pytest.raises(DandanplayError) as error:
                await provider.renew_user_token("fixture-redirect")
            assert error.value.status_code == 307

    asyncio.run(run())


def test_danmu_match_scores_title_and_episode_instead_of_first_result(tmp_path: Path) -> None:
    from typing import Any

    from ab_monitor.api.danmu_account import build_danmu_account_router
    from ab_monitor.repositories.state import StateRepository
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()

    class StubClient:
        async def search_episodes(self, anime: str, episode: str) -> dict[str, Any]:
            assert anime == "学生会也有洞！"
            assert episode == "8"
            return {
                "animes": [
                    {"animeTitle": "学生会也有洞！ OVA", "episodes": [{"episodeId": 1001, "episodeTitle": "第8话 OVA"}]},
                    {"animeTitle": "学生会也有洞！", "episodes": [{"episodeId": 2008, "episodeTitle": "第8话"}]},
                ]
            }

    class StubService:
        def client(self) -> StubClient:
            return StubClient()

    rt = type("RT", (), {"repository": repo})()
    app = FastAPI()
    app.include_router(
        build_danmu_account_router(
            lambda: rt,
            lambda: StubService(),
            lambda: {"id": "u1", "role": "user"},
            lambda: {"id": "u1", "role": "user"},
        )
    )
    client = TestClient(app)
    resp = client.post("/api/v1/danmaku/danmu/match", json={"title": "学生会也有洞！", "episode": 8})
    assert resp.status_code == 200
    assert resp.json()["episodeId"] == 2008


def test_title_match_requires_one_exact_ordinary_episode_and_never_rounds(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ab_monitor.api.danmu_account import build_danmu_account_router
    from ab_monitor.repositories.state import StateRepository
    from fastapi import FastAPI

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    repo.set_cache("danmu_play", "match:Season:2", {"episodeId": 9876}, expires_at=4_000_000_000)
    provider = AsyncMock()
    app = FastAPI()
    app.include_router(build_danmu_account_router(
        lambda: SimpleNamespace(repository=repo), lambda: SimpleNamespace(client=lambda: provider),
        lambda: {"id": "u1"}, lambda: {"id": "u1"},
    ))
    with TestClient(app) as client:
        def rows(title: str, *episodes: tuple[object, str]) -> dict:
            return {"animeTitle": title, "episodes": [
                {"episodeId": number, "episodeTitle": label} for number, label in episodes
            ]}

        def lookup(episode: float, **extra: object):
            return client.post(f"{BASE}/match", json={"title": "Season", "episode": episode, **extra})

        provider.search_episodes.return_value = {"animes": [
            rows("Other", (5, "第2话")), rows("Season OVA", (15, "第2话")),
            rows("Season", (0, "第2话"), ("bad", "第2话"), (10, "第2话 SP1"), (20, "第2.5话")),
            rows("Season", (True, "第2话"), (2.1, "第2话"), (2**53, "第2话")),
        ]}
        assert lookup(2).status_code == 404
        assert lookup(2.5).json()["episodeId"] == 20
        provider.search_episodes.assert_awaited_with("Season", "2.5")
        assert lookup(2.5).json()["cached"] is True
        assert lookup(2.5, episode_kind="sp").status_code in (404, 422)
        assert lookup(2.5, episode_kind="other").status_code == 422
        assert lookup(2.5, file=2).status_code == 422
        assert lookup(2.5, bangumi_id=123).status_code == 422
        assert provider.search_episodes.await_count == 2
        provider.search_episodes.return_value = {"animes": [rows("Season", (41, "第4集"), (42, "EP4"))]}
        assert lookup(4).status_code == 404
        provider.search_episodes.return_value = {"animes": [rows("Season", (41, "第4集"), (41, "EP4"))]}
        assert lookup(4).json()["episodeId"] == 41
        provider.search_episodes.return_value = {"animes": [rows("Season", (24, "第2话"))]}
        assert lookup(2.0005).status_code == 404


def test_danmu_match_delegates_media_identity_and_user_without_title_fallback(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ab_monitor.api.danmu_account import build_danmu_account_router
    from ab_monitor.repositories.state import StateRepository
    from fastapi import FastAPI

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    service = AsyncMock()
    service.send_episode_id.side_effect = [86, None, FileNotFoundError(), DandanplayError("private detail")]
    app = FastAPI()
    app.include_router(build_danmu_account_router(
        lambda: SimpleNamespace(repository=repo), lambda: service, lambda: {"id": "u1"}, lambda: {"id": "u1"},
    ))
    with TestClient(app) as client:
        request = {"bangumi_id": 42, "file": 3, "episode_kind": "sp", "episode": 2.5, "title": "Other title"}
        assert client.post(f"{BASE}/match", json=request).json()["episodeId"] == 86
        service.send_episode_id.assert_awaited_once_with("u1", 42, 2.5, 3, "sp")
        for code in (404, 404, 502):
            response = client.post(f"{BASE}/match", json=request)
            assert response.status_code == code
            assert "private detail" not in response.text
        service.client.assert_not_called()
