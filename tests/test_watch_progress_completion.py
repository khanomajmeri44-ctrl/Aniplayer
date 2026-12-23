"""短片不得在被立即标记为已看完; 余量规则必须与客户端一致."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ab_monitor.domain.watch_progress import watch_progress_completed
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path) -> Any:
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


def test_watch_progress_route_keeps_short_clips_resumable(tmp_path: Path) -> None:
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text

        def save(position: float, duration: float) -> bool:
            response = client.put(
                "/api/v1/watch-progress",
                headers={"Origin": "http://testserver"},
                json={
                    "bangumi_id": 1,
                    "episode": 1,
                    "file": 0,
                    "position": position,
                    "duration": duration,
                },
            )
            assert response.status_code == 200, response.text
            return response.json()["item"]["completed"]

        assert save(10, 60) is False
        assert save(48, 60) is True
        assert save(500, 600) is False
        assert save(510, 600) is True


@pytest.mark.parametrize(
    ("position", "duration", "expected"),
    [
        # 60 秒短片: 20% 余量 = 12 秒, 48 秒后才算看完。
        (0.0, 60.0, False),
        (10.0, 60.0, False),
        (47.9, 60.0, False),
        (48.0, 60.0, True),
        (60.0, 60.0, True),
        # 30 秒短片: 余量 6 秒。
        (23.9, 30.0, False),
        (24.0, 30.0, True),
        # 长片继续使用 90 秒固定余量。
        (509.9, 600.0, False),
        (510.0, 600.0, True),
        # 非法/缺失时长不产生“已看完”。
        (100.0, 0.0, False),
        (100.0, -1.0, False),
        (float("nan"), 60.0, False),
    ],
)
def test_watch_progress_completion(position: float, duration: float, expected: bool) -> None:
    assert watch_progress_completed(position, duration) is expected


def test_progress_kind_and_revision_survive_whole_route(tmp_path: Path) -> None:
    from types import SimpleNamespace

    app = create_app(config_for(tmp_path))
    headers = {"Origin": "http://testserver"}
    syncs = []
    with TestClient(app, base_url=headers["Origin"]) as client:
        setup = client.post("/api/auth/setup", headers=headers, json={"username": "owner", "password": "correct-password"})
        assert setup.status_code == 200
        app.state.bgm_progress_sync = SimpleNamespace(maybe_sync=lambda *args: syncs.append(args))
        media = {"bangumi_id": 3, "episode": 2.5, "file": 1}
        def save(kind, revision, position):
            response = client.put("/api/v1/watch-progress", headers=headers, json={
                **media, "episode_kind": kind, "revision": revision, "position": position, "duration": 600,
            })
            assert response.status_code == 200
            return response.json()

        tv = save("tv", 2000, 40)
        for revision in (1000, 2000):
            stale = save("tv", revision, 596)
            assert stale["conflict"] == "stale-revision" and stale["item"] == tv["item"]
        special = save("sp", 1000, 517)
        assert len(syncs) == 1 and syncs[0][-2:] == (40, 600)
        assert special["item"]["episode_kind"] == "sp"
        assert client.get("/api/v1/watch-progress").json()["items"] == {
            "3:2.5:1": tv["item"], "3:2.5:1::sp": special["item"],
        }
        for kind, expected in (("tv", tv), ("sp", special)):
            item = client.get("/api/v1/watch-progress/item", params={**media, "kind": kind})
            assert item.json()["item"] == expected["item"]
        assert client.get("/api/v1/watch-progress/item", params={**media, "kind": "unknown"}).status_code == 422
