from __future__ import annotations

import time
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import identity_for

ROOT = Path(__file__).resolve().parents[1]


def _config(root: Path) -> AppConfig:
    return AppConfig(
        app_releases_dir=root / "app-releases",
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )


def test_cookie_mobile_playback_contract(tmp_path: Path) -> None:
    with TestClient(create_app(_config(tmp_path)), base_url="http://testserver") as client:
        setup = client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200
        assert "ab_monitor_session=" in setup.headers["set-cookie"]
        assert client.get("/api/v1/auth/state").json()["authenticated"] is True

        runtime = client.app.state.runtime
        runtime.repository.save_status(
            {
                "items": [
                    {
                        "id": 7,
                        "title": "Mobile Contract Show",
                        "host_save_path": "/private/media/path",
                        "rss_link": "https://private.invalid/feed",
                        "episode_statuses": [
                            {
                                "episode": 1,
                                "status": "complete",
                                "video_files": [{"index": 0, "name": "episode.mkv"}],
                            }
                        ],
                    }
                ]
            },
            time.time(),
        )
        identity_for(runtime).create_user("viewer", "viewer-password", ["monitor.view"])
        assert client.post("/api/auth/logout").status_code == 200
        login = client.post(
            "/api/auth/login",
            json={"username": "viewer", "password": "viewer-password"},
        )
        assert login.status_code == 200

        catalog = client.get("/api/v1/catalog")
        assert catalog.status_code == 200
        assert "/private/media/path" not in catalog.text
        assert "private.invalid" not in catalog.text

        saved = client.put(
            "/api/v1/watch-progress",
            json={"bangumi_id": 7, "episode": 1, "file": 0, "position": 120, "duration": 1200},
        )
        assert saved.status_code == 200
        assert client.get("/api/v1/watch-progress").json()["items"]["7:1:0"]["position"] == 120

        video = tmp_path / "episode.mkv"
        video.write_bytes(b"0123456789")
        runtime.playback_sources.video_payload = lambda *_args: {
            "item": {"id": 7, "title": "Mobile Contract Show"},
            "file": {"path": video, "name": video.name, "relative": video.name, "index": 0, "size": 10},
            "files": [],
            "episode_status": {},
        }
        ranged = client.get(
            "/api/video?bangumi_id=7&episode=1&file=0",
            headers={"Range": "bytes=2-5"},
        )
        assert ranged.status_code == 206
        assert ranged.content == b"2345"
        assert ranged.headers["accept-ranges"] == "bytes"

        runtime.transcode_playback.start_transcode_payload = lambda body: {
            "ok": True,
            "key": "mobile-contract",
            "status": "ready",
            "ready": True,
            "playlist_url": "/api/transcode/hls/mobile-contract/index.m3u8",
            "source": {"start_time": body["start_time"], "duration": 1200},
        }
        runtime.transcode_playback.transcode_status_payload = lambda key, client_id=None: {
            "ok": True,
            "key": key,
            "status": "ready",
            "ready": True,
        }
        runtime.transcode_playback.transcode_heartbeat_payload = lambda body: {
            "ok": True,
            "key": body["key"],
            "status": "ready",
            "ready": True,
        }
        runtime.transcode_playback.stop_transcode_payload = lambda body: {"ok": True, "key": body["key"], "stopped": True}
        transcode_body = {
            "bangumi_id": 7,
            "episode": 1,
            "file": 0,
            "start_time": 300,
            "client_id": "mobile-client-1",
        }
        started = client.post("/api/transcode/start", json=transcode_body)
        assert started.status_code == 200
        assert started.json()["source"]["start_time"] == 300
        assert client.get("/api/transcode/status?key=mobile-contract&client_id=mobile-client-1").status_code == 200
        assert client.post(
            "/api/transcode/heartbeat",
            json={"key": "mobile-contract", "client_id": "mobile-client-1"},
        ).status_code == 200
        assert client.post(
            "/api/transcode/stop",
            json={"key": "mobile-contract", "client_id": "mobile-client-1"},
        ).json()["stopped"] is True

        assert client.get("/api/v1/media-roots").status_code == 403
        client.cookies.clear()
        assert client.get("/api/v1/catalog").status_code == 401
        assert client.get("/api/video?bangumi_id=7&episode=1&file=0").status_code == 401
