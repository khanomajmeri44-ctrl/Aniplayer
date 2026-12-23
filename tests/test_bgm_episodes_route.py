"""bgm 分集代理端点: metadata 域统一链路接入与失败映射。"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path):
    from ab_monitor.config import AppConfig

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
def client(tmp_path: Path) -> TestClient:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        yield client


def test_bgm_episodes_serves_metadata_chain_and_caches(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = client.app.state.runtime
    calls: list[int] = []

    def fake_episodes(subject_id: int) -> list[dict[str, object]]:
        calls.append(subject_id)
        return [{"id": 11, "type": 0, "ep": 1, "name": "first"}]

    monkeypatch.setattr(runtime, "web_playback", dataclasses.replace(runtime.web_playback, episodes=fake_episodes))
    first = client.get("/api/v1/bgm/episodes?subject_id=77")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["data"][0]["id"] == 11 and body["total"] == 1
    second = client.get("/api/v1/bgm/episodes?subject_id=77")
    assert second.json() == body
    # 第二次命中进程内缓存, 不再触达 metadata 链路。
    assert calls == [77]


def test_bgm_episodes_maps_metadata_failure_to_502(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = client.app.state.runtime

    def boom(subject_id: int) -> list[dict[str, object]]:
        raise RuntimeError("bgm.tv unreachable")

    monkeypatch.setattr(runtime, "web_playback", dataclasses.replace(runtime.web_playback, episodes=boom))
    response = client.get("/api/v1/bgm/episodes?subject_id=77")
    assert response.status_code == 502
    assert "bgm.tv" in response.json()["detail"]


def test_bgm_episodes_rejects_invalid_subject(client: TestClient) -> None:
    assert client.get("/api/v1/bgm/episodes?subject_id=0").status_code == 400
