"""声优关系图服务与路由: 共演边计算、名称/头像投影、快照缓存与权限。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.main import create_app
from ab_monitor.voice_graph.service import VoiceGraphService
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path) -> AppConfig:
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
        worker_concurrency=1,
        public_https=False,
    )


def _actor(person_id: int, name: str, name_cn: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": person_id,
        "name": name,
        "images": {"large": f"https://lain.bgm.tv/pic/crt/l/person-{person_id}.jpg"},
    }
    if name_cn:
        row["name_cn"] = name_cn
    return row


def _character(role_id: int, name: str, relation: str, actors: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": role_id, "name": name, "relation": relation, "images": {}, "actors": actors}


def _seed_catalog(runtime: Any, subject_ids: list[int]) -> None:
    runtime.repository.save_status(
        {
            "items": [
                {
                    "id": subject_id,
                    "title": f"作品{subject_id}",
                    "bangumi_tv": {
                        "subject": {
                            "id": subject_id,
                            "name": f"Subject {subject_id}",
                            "name_cn": f"作品{subject_id}",
                            "images": {"large": f"https://lain.bgm.tv/pic/cover/l/{subject_id}.jpg"},
                        }
                    },
                }
                for subject_id in subject_ids
            ]
        },
        100.0,
    )


def _seed_cast(runtime: Any, subject_id: int, characters: list[dict[str, Any]]) -> None:
    runtime.repository.set_cache("bangumi_characters", str(subject_id), characters)


def test_co_work_edges_weight_and_subject_records(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        _seed_catalog(runtime, [100, 200])
        _seed_cast(runtime, 100, [
            _character(1, "角色甲", "主角", [_actor(1, "Alice", "声优甲")]),
            _character(2, "角色乙", "配角", [_actor(2, "Bob", "声优乙")]),
        ])
        _seed_cast(runtime, 200, [
            _character(3, "角色丙", "配角", [_actor(1, "Alice", "声优甲"), _actor(2, "Bob", "声优乙")]),
        ])

        payload = VoiceGraphService(runtime).build()

        assert payload["ok"] is True
        # 两个作品 < MIN_READY_SUBJECTS → 预热中
        assert payload["state"] == "warming"
        assert payload["subject_count"] == 2
        assert payload["library_subjects"] == 2
        by_id = {node["id"]: node for node in payload["nodes"]}
        assert set(by_id) == {1, 2}
        assert by_id[1]["works"] == 2 and by_id[2]["works"] == 2
        assert by_id[1]["lead_roles"] == 1 and by_id[2]["lead_roles"] == 0
        # 中文名优先于原名
        assert by_id[1]["name"] == "声优甲"
        assert by_id[1]["name_original"] == "Alice"
        # 未落盘头像投影为认证代理路由, 不裸链 lain.bgm.tv(编码在 url= 参数里是预期)
        assert by_id[1]["avatar"].startswith("/api/v1/media/image?purpose=bangumi&url=")
        assert not by_id[1]["avatar"].startswith("https://lain.bgm.tv")
        # 共演边: 同作品两两合作, weight = 共同作品数, subjects 记录作品 id
        assert payload["edges"] == [{"a": 1, "b": 2, "weight": 2, "subjects": [100, 200]}]
        # 作品元数据含标题与代理封面
        assert payload["subjects"]["100"]["title"] == "作品100"
        assert payload["subjects"]["100"]["cover"].startswith("/api/v1/media/image?purpose=bangumi&url=")
        # 首次构建: 快照未命中
        assert payload["cache"]["hit"] is False
    finally:
        runtime.close()


def test_ready_state_uses_profile_name_cn(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        _seed_catalog(runtime, [1, 2, 3])
        for subject_id in (1, 2, 3):
            _seed_cast(runtime, subject_id, [
                _character(10 + subject_id, "角色", "主角", [_actor(7, "Original Name")]),
            ])
        runtime.repository.set_cache(
            "bangumi_person",
            "7",
            {"name": "Original Name", "name_cn": "中文名七", "images": {}},
        )

        payload = VoiceGraphService(runtime).build()

        assert payload["state"] == "ready"
        assert payload["nodes"][0]["name"] == "中文名七"
        assert payload["nodes"][0]["works"] == 3
        assert payload["nodes"][0]["top_works"] == [1, 2, 3]
    finally:
        runtime.close()


def test_limit_projection_slices_nodes_and_filters_edges(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        _seed_catalog(runtime, [1, 2, 3])
        # 三个作品各自: 声优 1+2 共演, 声优 3 独演(与 1/2 无边)
        for subject_id in (1, 2, 3):
            _seed_cast(runtime, subject_id, [
                _character(subject_id, "角色", "主角", [_actor(1, "A"), _actor(2, "B"), _actor(3, "C")]),
            ])

        service = VoiceGraphService(runtime)
        full = service.build(limit=0)
        assert len(full["nodes"]) == 3
        assert {node["id"] for node in full["nodes"]} == {1, 2, 3}
        assert len(full["edges"]) == 3  # (1,2) (1,3) (2,3) 各 weight 3

        small = service.build(limit=1)
        assert small["total_nodes"] == 3
        assert len(small["nodes"]) == 1
        assert small["edges"] == []  # 单节点无边
        assert small["cache"]["hit"] is True  # 快照复用, 不重算

        # 快照复用: 两次构建 generated_at 一致
        assert full["generated_at"] == small["generated_at"]
    finally:
        runtime.close()


def test_snapshot_cache_shields_from_underlying_cache_updates(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        _seed_catalog(runtime, [1, 2, 3])
        for subject_id in (1, 2, 3):
            _seed_cast(runtime, subject_id, [
                _character(subject_id, "角色", "主角", [_actor(1, "A"), _actor(2, "B")]),
            ])
        service = VoiceGraphService(runtime)
        first = service.build()
        # 底层缓存变化(新增声优)在快照 TTL 内不可见
        _seed_cast(runtime, 1, [
            _character(1, "角色", "主角", [_actor(1, "A"), _actor(2, "B"), _actor(9, "New")]),
        ])
        second = service.build()
        assert second["cache"]["hit"] is True
        assert second["generated_at"] == first["generated_at"]
        assert {node["id"] for node in second["nodes"]} == {1, 2}
    finally:
        runtime.close()


def test_empty_library_returns_warming_payload(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        payload = VoiceGraphService(runtime).build()
        assert payload["ok"] is True
        assert payload["state"] == "warming"
        assert payload["nodes"] == [] and payload["edges"] == []
        assert payload["subject_count"] == 0
    finally:
        runtime.close()


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(config_for(tmp_path)), base_url="http://testserver")


def test_voice_graph_route_requires_login(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        response = client.get("/api/v1/voice-graph")
        assert response.status_code == 401


def test_voice_graph_route_returns_payload_for_owner(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        runtime = client.app.state.runtime
        _seed_catalog(runtime, [100, 200, 300])
        for subject_id in (100, 200, 300):
            _seed_cast(runtime, subject_id, [
                _character(subject_id, "角色", "主角", [_actor(1, "Alice", "声优甲"), _actor(2, "Bob", "声优乙")]),
            ])

        response = client.get("/api/v1/voice-graph?limit=2")
        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["state"] == "ready"
        assert payload["total_nodes"] == 2
        assert len(payload["nodes"]) == 2
        assert response.headers["cache-control"].startswith("private, max-age=300")
