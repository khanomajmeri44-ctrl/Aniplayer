from pathlib import Path

import pytest
from ab_monitor.catalog.media_projection import MediaCatalogProjection
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_modern_architecture import config_for


@pytest.mark.parametrize("priority,progress,speed,expected", [
    (0, 0, 100, 100), (1, 1, 80, 80), (1, 0.2, 80, None), (0, 0, 0, 0),
])
def test_live_selected_file_and_replaced_source(tmp_path: Path, priority, progress, speed, expected):
    app = create_app(config_for(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).is_success
        graph = graph_for(app.state.runtime)
        task = {
            "hash": "b" * 40, "name": "[NewTeam] Series EP07", "save_path": "/downloads/Series",
            "state": "downloading", "progress": 0.25, "size": 800, "dlspeed": speed,
        }
        old = {**task, "hash": "a" * 40, "name": "[OldTeam] Series EP07", "dlspeed": 300}
        graph.catalog_snapshot.status_snapshot = lambda **kwargs: {"items": [{
            "id": 8, "save_path": task["save_path"], "episode_statuses": [{
                "episode": 7, "status": "downloading", "playable": False, "qb_tasks": [old],
            }],
        }]}
        graph.clients.qb.torrents = lambda: [task]
        graph.clients.qb.torrent_files = lambda digest: [
            {"index": 0, "name": "Series EP07.mkv", "size": 800, "progress": 0.25, "priority": 1},
            {"index": 1, "name": "extras.zip", "size": 100, "progress": progress, "priority": priority},
        ]
        row = client.get("/api/v1/library/8/episode-downloads").json()["episodes"]["tv:7"]
        assert row["progress"]["total_size"] == 800
        assert row["progress"]["download_speed"] == (expected or 0)
        assert row["progress"]["eta_seconds"] == (600 // expected if expected else None)
        assert row["speed_available"] == (expected is not None)
        assert row["fansub_group"] == "NewTeam"
        task["name"] = "[TV版 & 无修版] Series EP07"
        assert client.get("/api/v1/library/8/episodes/7/download").json()["fansub_group"] == ""


def test_forecasts_do_not_identify_actual_sources():
    rows = [{"status": "missing", "episode": 1}]
    for i, name in enumerate(["【4月】Series.mkv", "[1080p] Series.mkv", "[Team] Series.mkv"], 2):
        rows.append({"episode": i, "status": "downloading", "qb_tasks": [
            {"name": name, "state": "downloading", "progress": 0.3},
        ]})
    MediaCatalogProjection._attach_download_cards(None, [{"episode_statuses": rows}])
    assert [row["download_card"]["group"] for row in rows] == ["Team", "", "", "Team"]
