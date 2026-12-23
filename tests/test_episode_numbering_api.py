import time
from pathlib import Path

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for

ROOT = Path(__file__).resolve().parents[1]


def test_season_display_keeps_provider_metadata_links_and_saved_progress(tmp_path):
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py",
                       state_db=tmp_path / "state.db", frontend_dist=ROOT / "frontend-dist",
                       upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, public_https=False,
                       worker_poll_seconds=0.25, worker_concurrency=2)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).status_code == 200
        runtime = client.app.state.runtime
        runtime.repository.save_status({"items": [{
            "id": 7, "title": "Show 第四季", "season": 4,
            "bangumi_tv": {"subject": {"id": 99}},
            "episode_statuses": [{"episode": 83, "display_episode": 11, "official_episode": 11,
                                  "status": "complete", "video_files": [{"index": 0, "name": "S04E11.mkv"}]}],
        }]}, time.time())
        graph_for(runtime).cache.set("episodes", "99", [{"sort": 11, "name": "Original", "name_cn": "重逢", "airdate": "2026-01-01"}])
        saved = client.put("/api/v1/watch-progress", json={"bangumi_id": 7, "episode": 83, "file": 0, "position": 420, "duration": 1440})
        assert saved.status_code == 200
        response = client.get("/api/v1/library/7/episodes")
        assert response.status_code == 200
        row = response.json()["items"][0]
        assert (row["episode"], row["display_episode"], row["official_episode"]) == (83, 11, 11)
        assert row["name"] == "重逢"
        # sync85 SP-kind 穿透后, 缩略图链接带 kind 参数(tv/SP 分流烧录字幕与缩略图)。
        assert row["thumbnail"].endswith("/episodes/83/thumbnail?file=0&kind=tv&v=2")
        assert client.get("/api/v1/watch-progress").json()["items"]["7:83:0"]["position"] == 420


def test_zero_and_combined_card_round_trip(tmp_path):
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py",
                       state_db=tmp_path / "state.db", frontend_dist=ROOT / "frontend-dist",
                       upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, public_https=False,
                       worker_poll_seconds=0.25, worker_concurrency=2)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).is_success
        client.app.state.runtime.repository.save_status({"items": [{
            "id": 7, "title": "Show", "episode_statuses": [
                {"episode": 0, "status": "complete", "video_files": [{"index": 0}]},
                {"episode": 1, "episode_end": 3, "status": "complete", "video_files": [{"index": 0}]},
            ],
        }]}, time.time())
        rows = client.get("/api/v1/library/7/episodes").json()["items"]
        assert [e["episode"] for e in rows] == [0, 1]
        assert rows[0]["playable"] and rows[1]["episode_end"] == 3
        body = {"bangumi_id": 7, "episode": 0, "file": 0, "position": 36, "duration": 1440}
        assert client.put("/api/v1/watch-progress", json=body).is_success
        assert client.get("/api/v1/watch-progress").json()["items"]["7:0:0"]["position"] == 36
        assert not client.put("/api/v1/watch-progress", json={**body, "episode": -1}).is_success


def test_scanned_zero_and_combined_range_stream_through_real_routes(tmp_path):
    config = AppConfig(root_dir=tmp_path, legacy_module=ROOT / "ab_bangumi_monitor.py",
                       state_db=tmp_path / "state.db", frontend_dist=ROOT / "frontend-dist",
                       upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases",
                       host="127.0.0.1", port=0, public_https=False,
                       worker_poll_seconds=0.25, worker_concurrency=2)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).is_success
        runtime = client.app.state.runtime
        repo = runtime.media_library.repository
        base = tmp_path / "media"
        (base / "Show").mkdir(parents=True)
        root_id = repo.list_roots()[0]["id"]
        repo.patch_root(root_id, {"host_path": str(base), "downloader_path": "/downloads", "enabled": True})
        runtime.media_library.apply_primary_to_runtime(sync_external=False)
        item = repo.upsert_item(root_id, "Show", {"title": "Show", "season": 1, "folder_name": "Show"})
        repo.apply_item_metadata(item["id"], {"metadata": {"eps": 4, "episodes": [
            {"episode": i} for i in range(4)]}}, state="matched", confidence=1)
        names = ["Show S01E00.mkv", "Show [01-03].mp4"]
        for index, name in enumerate(names):
            path = base / "Show" / name
            path.write_bytes(bytes([index]) * 100)
            repo.upsert_file(item["id"], name, dict(
                filename=name, size=100, mtime_ns=path.stat().st_mtime_ns, fingerprint=name,
                episode=None, episode_kind="tv" if index else "sp", media_info={"duration": 60},
            ))
        runtime.repository.save_status({"items": []}, time.time())
        runtime.catalog_snapshot.latest_status = {"items": []}
        local = next(i for i in client.get("/api/v1/catalog").json()["items"] if i.get("library_key") == item["library_key"])
        assert local["summary"]["landed_count"] == 4
        number = local["id"]
        rows = client.get(f"/api/v1/library/{number}/episodes").json()["items"]
        assert [e["episode"] for e in rows] == [0, 1]
        assert rows[1]["episode_end"] == 3
        for index, name in enumerate(names):
            query = f"?bangumi_id={number}&episode={index}&file=0"
            assert client.get("/api/video/meta" + query).json()["file"]["name"] == name
            response = client.get("/api/video" + query, headers={"Range": "bytes=0-4"})
            assert response.status_code == 206 and response.content == bytes([index]) * 5
        assert not client.get(f"/api/video?bangumi_id={number}&episode=2").is_success
        response = client.post("/api/v1/media-roots/rescrape-all", json={})
        assert response.is_success and response.json()["job"]["title"] == "全部重新刮削媒体元数据"
