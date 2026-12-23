"""Caller regressions: covered consumers run through the real metadata service.

验收 F: Web/演职员(BangumiCreditsService 经 build_runtime 组装回调)、Agent
检索工具(AgentMetadataCapabilities)、媒体库匹配(MediaCatalogCapabilities.
bangumi)与播放章节(web_playback.episodes)都走新服务的真实实现, 桩只打在
HTTP opener 层。返回字段、编号语义与缓存降级行为在此锁定。
"""
from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.builtin_tools import FindPersonWorksTool, SearchBangumiTool
from ab_monitor.capabilities.agent import AgentMetadataCapabilities, AgentResearchCapabilities
from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.main import create_app
from ab_monitor.metadata import BangumiMetadataService
from ab_monitor.services.credits import BangumiCreditsService
from capability_test_support import new_media_test_service
from fastapi.testclient import TestClient
from metadata_parity_scenarios import ScriptedOpener
from runtime_test_support import graph_for, install_metadata_transport
from test_metadata_domain import ServiceKit

ROOT = Path(__file__).resolve().parents[1]

CHARACTERS_PAYLOAD = [
    {
        "id": 1,
        "name": "角色甲",
        "relation": "主角",
        "images": {"large": "https://lain.bgm.tv/pic/crt/l/role-a.jpg"},
        "actors": [{"id": 9, "name": "声优甲", "images": {"large": "https://lain.bgm.tv/pic/crt/l/a.jpg"}}],
    }
]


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


def test_runtime_wiring_serves_all_four_caller_groups_from_the_service(tmp_path: Path, monkeypatch) -> None:
    """组装回调四组(web_playback/research/media_catalog/credits)全部抵达新服务。"""
    monkeypatch.setenv("AB_MONITOR_FETCH_EPISODE_DETAIL", "1")
    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {"items": [{"id": 8, "title": "测试作品", "bangumi_tv": {"subject": {"id": 100}}}]},
            100.0,
        )
        assert isinstance(graph_for(runtime).clients.metadata, BangumiMetadataService)

        calls: list[dict[str, Any]] = []
        episodes_payload = json.dumps({"data": [{"id": 1, "sort": 1.5, "name": "第一话"}], "total": 1}).encode("utf-8")
        install_metadata_transport(runtime, ScriptedOpener([json.dumps(CHARACTERS_PAYLOAD, ensure_ascii=False).encode('utf-8'), b'{"data": [{"id": 55, "name": "wire"}]}', episodes_payload, b'{"id": 19, "name": "subject"}', episodes_payload], calls))

        credits_payload = BangumiCreditsService(runtime).cast(8, fetch=True)
        assert credits_payload["state"] == "ready"
        assert credits_payload["items"][0]["name"] == "声优甲"
        assert credits_payload["items"][0]["roles"][0]["name"] == "角色甲"

        search_payload = runtime.research.metadata.search_subject("wire")
        assert search_payload == {"data": [{"id": 55, "name": "wire"}]}

        episode_rows = runtime.web_playback.episodes(19)
        assert episode_rows == [{"id": 1, "sort": 1.5, "name": "第一话"}]

        assert runtime.media_catalog.bangumi.subject(19) == {"id": 19, "name": "subject"}

        paths = [entry["path"] for entry in calls]
        assert paths == [
            "/v0/subjects/100/characters",
            "/v0/search/subjects",
            "/v0/episodes?subject_id=19&type=0&limit=100&offset=0",
            "/v0/subjects/19",
        ]
        # media_catalog 的章节读取命中 web_playback 刚写入的共享缓存行:
        # 四组回调共用同一服务实例与缓存适配器, 不重复拉取。
        assert runtime.media_catalog.bangumi.episodes(19) == episode_rows
        runtime.web_playback.episodes(19)
        assert len(calls) == 4
    finally:
        runtime.close()


def test_authenticated_http_cast_and_episode_numbers_use_metadata_service(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AB_MONITOR_FETCH_EPISODE_DETAIL", "1")
    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.get("/api/v1/library/8/cast").status_code == 401
        assert client.get("/api/v1/library/8/episodes").status_code == 401
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-password"}).status_code == 200
        runtime = client.app.state.runtime
        runtime.repository.save_status({"items": [{
            "id": 8, "title": "Fixture", "bangumi_tv": {"subject": {"id": 100}},
            "episode_statuses": [{"episode": 83, "display_episode": 11, "official_episode": 83,
                "status": "upcoming", "video_files": []}],
        }]}, time.time())
        calls: list[dict[str, Any]] = []
        install_metadata_transport(runtime, ScriptedOpener([json.dumps(CHARACTERS_PAYLOAD, ensure_ascii=False).encode(), b'{"data": [{"id": 1, "sort": 83, "name_cn": "Chapter 83"}], "total": 1}'], calls))
        cast = client.get("/api/v1/library/8/cast")
        assert cast.status_code == 200
        assert cast.json()["items"][0]["name"] == "声优甲"
        assert cast.headers["cache-control"].startswith("private")
        episodes = client.get("/api/v1/library/8/episodes")
        assert episodes.status_code == 200
        row = episodes.json()["items"][0]
        assert (row["episode"], row["official_episode"], row["display_episode"]) == (83, 83, 11)
        assert row["name"] == "Chapter 83"
        assert [call["path"] for call in calls] == [
            "/v0/subjects/100/characters",
            "/v0/episodes?subject_id=100&type=0&limit=100&offset=0",
        ]


def test_runtime_metadata_callbacks_follow_rebuilt_client(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        first = graph_for(runtime).clients.metadata
        install_metadata_transport(runtime, ScriptedOpener([b'{"id": 19, "name": "before"}'], []))
        assert runtime.media_catalog.bangumi.subject(19, force_refresh=True)["name"] == "before"
        runtime.refresh_clients()
        assert graph_for(runtime).clients.metadata is not first
        install_metadata_transport(runtime, ScriptedOpener([b'{"id": 19, "name": "after"}'], []))
        assert runtime.media_catalog.bangumi.subject(19, force_refresh=True)["name"] == "after"
    finally:
        runtime.close()


def test_media_library_matching_maps_provider_episodes_to_keys(tmp_path: Path) -> None:
    """媒体匹配链: provider 章节 sort 浮点成为 episode 键, 展示字段独立。"""
    kit = ServiceKit()
    subject_payload = json.dumps(
        {"id": 19, "name": "Original", "name_cn": "译名", "date": "2024-04-01", "eps": 2, "total_episodes": 2},
        ensure_ascii=False,
    ).encode("utf-8")
    episodes_payload = json.dumps(
        {"data": [{"id": 1, "sort": 1.5, "name": "ep", "name_cn": "第1.5话", "airdate": "2024-04-08"},
                  {"id": 2, "sort": 2.0, "name": "ep2", "name_cn": "第2话", "airdate": "2030-01-01"}],
         "total": 2},
    ).encode("utf-8")
    kit.script([subject_payload, episodes_payload])

    service = new_media_test_service()
    service.runtime.media_catalog = replace(service.runtime.media_catalog, bangumi=kit.service)
    metadata = service._metadata_from_candidate({"provider": "bangumi", "provider_id": "19"}, {"title": "本地目录", "year": 2020})

    assert metadata["bangumi_subject_id"] == 19
    assert metadata["title"] == "译名"
    assert metadata["original_title"] == "Original"
    episode_rows = metadata["metadata"]["episodes"]
    assert [row["episode"] for row in episode_rows] == [1.5, 2.0]
    assert episode_rows[0]["title"] == "第1.5话"
    assert [row["airdate"] for row in episode_rows] == ["2024-04-08", "2030-01-01"]
    # 2030 未播出 => 官方未完结判定保持保守。
    assert metadata["metadata"]["official_completed"] is False
    assert [entry["path"] for entry in kit.calls] == ["/v0/subjects/19", "/v0/episodes?subject_id=19&type=0&limit=100&offset=0"]


def test_agent_search_and_person_tools_run_over_the_service() -> None:
    kit = ServiceKit()
    kit.script(
        [
            '{"data": [{"id": 77, "name": "Tool Subject", "name_cn": "工具条目", "rating": {"score": 7.5}, "date": "2024-01-01"}]}'.encode(),
            b'{"data": [{"id": 9, "name": "Person"}]}',
            '[{"id": 1, "subject_id": 77, "staff": "导演"}]'.encode(),
        ]
    )

    metadata = AgentMetadataCapabilities(
        kit.service.search_subject,
        lambda value, refresh: kit.service.subject(value, force_refresh=True) if refresh else kit.service.subject(value),
        kit.service.related_subjects,
        kit.service.calendar,
        kit.service.search_subjects_by_tag,
        kit.service.search_persons,
        kit.service.person_subjects,
        lambda query: {"data": []},
    )
    runtime_stub = SimpleNamespace(
        research=AgentResearchCapabilities(
            metadata=metadata,
            catalog=SimpleNamespace(snapshot=lambda **_kwargs: {"items": []}),
            model=lambda: None,
            public_proxy=lambda: None,
            covers=None,
            model_trace=lambda: "",
        )
    )
    context = SimpleNamespace(runtime=runtime_stub, seen={"bangumi": set()})

    def clean_text(value: Any, limit: int) -> str:
        return str(value or "")[:limit]

    search_result = SearchBangumiTool(clean_text).execute({"query": "工具"}, context)  # type: ignore[arg-type]
    assert search_result["ok"] is True
    assert search_result["results"][0]["bangumi_subject_id"] == 77
    assert search_result["results"][0]["name_cn"] == "工具条目"

    person_result = FindPersonWorksTool(clean_text).execute({"name": "Person"}, context)  # type: ignore[arg-type]
    assert person_result["ok"] is True
    assert person_result["persons"] == [{"person_id": 9, "name": "Person", "name_cn": ""}]
    assert 77 in context.seen["bangumi"]
    assert [entry["path"] for entry in kit.calls] == [
        "/v0/search/subjects",
        "/v0/search/persons",
        "/v0/persons/9/subjects",
    ]


def test_cached_related_subjects_reads_cache_without_provider_call() -> None:
    kit = ServiceKit()

    assert kit.service.cached_related_subjects(77) is None
    kit.cache.set("related_subjects", "77", [{"id": 7150, "type": 2, "relation": "续集"}])

    assert kit.service.cached_related_subjects(77) == [{"id": 7150, "type": 2, "relation": "续集"}]
    assert kit.calls == []
