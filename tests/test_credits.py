from __future__ import annotations

import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.metadata.contracts import CREDITS_TTL_SECONDS
from ab_monitor.mikan.parsing import mikan_search_queries
from ab_monitor.services.credits import BangumiCreditsService
from ab_monitor.worker import Worker
from runtime_test_support import graph_for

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


def test_cast_groups_roles_by_actor_and_keeps_long_lived_cache(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {
                "items": [
                    {
                        "id": 8,
                        "title": "测试作品",
                        "bangumi_tv": {"subject": {"id": 100}},
                    }
                ]
            },
            100.0,
        )
        runtime.repository.set_cache(
            "bangumi_characters",
            "100",
            [
                {
                    "id": 1,
                    "name": "角色甲",
                    "relation": "主角",
                    "images": {"large": "https://lain.bgm.tv/pic/crt/l/role-a.jpg"},
                    "actors": [{"id": 9, "name": "声优甲", "images": {"large": "https://lain.bgm.tv/pic/crt/l/a.jpg"}}],
                },
                {
                    "id": 2,
                    "name": "角色乙",
                    "relation": "配角",
                    "images": {"large": "https://lain.bgm.tv/pic/crt/l/role-b.jpg"},
                    "actors": [{"id": 9, "name": "声优甲", "images": {"large": "https://lain.bgm.tv/pic/crt/l/a.jpg"}}],
                },
            ],
        )

        payload = BangumiCreditsService(runtime).cast(8, fetch=False)

        assert payload["state"] == "ready"
        assert payload["items"] == [
            {
                "id": 9,
                "name": "声优甲",
                "name_original": "声优甲",
                "avatar": "https://lain.bgm.tv/pic/crt/l/a.jpg",
                "roles": [
                    {"id": 1, "name": "角色甲", "relation": "主角", "avatar": "https://lain.bgm.tv/pic/crt/l/role-a.jpg"},
                    {"id": 2, "name": "角色乙", "relation": "配角", "avatar": "https://lain.bgm.tv/pic/crt/l/role-b.jpg"},
                ],
            }
        ]
        assert BangumiCreditsService.CAST_TTL_SECONDS == 365 * 24 * 60 * 60
        assert CREDITS_TTL_SECONDS == 365 * 24 * 60 * 60
        assert BangumiCreditsService.ROLE_TTL_SECONDS == 365 * 24 * 60 * 60
        assert BangumiCreditsService.WORK_RESULTS_LIMIT == 256
    finally:
        runtime.close()


def test_staff_keeps_core_credits_sorted_and_uses_long_lived_cache(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {
                "items": [
                    {
                        "id": 8,
                        "title": "测试作品",
                        "bangumi_tv": {"subject": {"id": 100}},
                    }
                ]
            },
            100.0,
        )
        runtime.repository.set_cache(
            "bangumi_subject_persons",
            "100",
            [
                {
                    "id": 12,
                    "name": "创作者乙",
                    "relation": "分镜",
                    "eps": "2",
                    "type": 1,
                    "images": {"large": "https://lain.bgm.tv/pic/crt/l/b.jpg"},
                },
                {
                    "id": 11,
                    "name": "创作者甲",
                    "relation": "脚本",
                    "eps": "1",
                    "type": 1,
                },
                {
                    "id": 11,
                    "name": "创作者甲",
                    "relation": "原作",
                    "eps": "",
                    "type": 1,
                },
                {"id": 13, "name": "演唱者", "relation": "主题歌演出", "type": 1},
                {"id": 14, "name": "制片人", "relation": "制片人", "type": 1},
                {"id": 15, "name": "公司", "relation": "动画制作", "type": 2},
            ],
        )
        runtime.repository.set_cache(
            "bangumi_person",
            "11",
            {
                "id": 11,
                "name": "創作者甲",
                "infobox": [{"key": "简体中文名", "value": "创作者甲（中文）"}],
                "images": {"large": "https://lain.bgm.tv/pic/crt/l/a.jpg"},
            },
        )

        payload = BangumiCreditsService(runtime).staff(8, fetch=False)

        assert payload["state"] == "ready"
        assert [row["id"] for row in payload["items"]] == [11, 12]
        assert payload["items"][0]["name"] == "创作者甲（中文）"
        assert payload["items"][0]["avatar"] == "https://lain.bgm.tv/pic/crt/l/a.jpg"
        assert payload["items"][0]["credits"] == [
            {"relation": "原作", "episodes": ""},
            {"relation": "脚本", "episodes": "1"},
        ]
        assert payload["items"][1]["credits"] == [{"relation": "分镜", "episodes": "2"}]
        assert BangumiCreditsService.STAFF_TTL_SECONDS == 365 * 24 * 60 * 60
        assert CREDITS_TTL_SECONDS == 365 * 24 * 60 * 60
    finally:
        runtime.close()


def test_person_works_marks_local_subjects_without_caching_library_state(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {
                "items": [
                    {
                        "id": 8,
                        "title": "本地作品",
                        "bangumi_tv": {
                            "subject": {
                                "id": 100,
                                "rating": {"score": 8.2, "total": 5000},
                            }
                        },
                    }
                ]
            },
            100.0,
        )
        runtime.repository.set_cache(
            "bangumi_person",
            "9",
            {
                "id": 9,
                "name": "声優甲",
                "infobox": [{"key": "简体中文名", "value": "声优甲"}],
                "images": {"large": "https://lain.bgm.tv/pic/crt/l/a.jpg"},
            },
        )
        runtime.repository.set_cache(
            "bangumi_person_subjects",
            "9",
            [
                {
                    "id": 200,
                    "type": 2,
                    "name": "远端作品",
                    "image": "https://lain.bgm.tv/pic/cover/l/b.jpg",
                    "staff": "主题歌演出",
                    "eps": "OP",
                },
                {
                    "id": 200,
                    "type": 2,
                    "name": "远端作品",
                    "image": "https://lain.bgm.tv/pic/cover/l/b.jpg",
                    "staff": "配角",
                    "eps": "1, 2",
                },
                {"id": 100, "type": 2, "name": "本地作品", "images": {"large": "https://lain.bgm.tv/pic/cover/l/c.jpg"}},
                {"id": 300, "type": 1, "name": "书籍"},
                {"id": "invalid", "type": "anime", "name": "异常数据", "eps": "ED"},
            ],
        )
        runtime.repository.set_cache(
            "bangumi_person_characters",
            "9",
            [
                {
                    "id": 91,
                    "name": "对应角色",
                    "subject_id": 200,
                    "subject_type": 2,
                    "staff": "主角",
                },
                {
                    "id": 92,
                    "name": "书籍角色",
                    "subject_id": 300,
                    "subject_type": 1,
                    "staff": "主角",
                },
                {
                    "id": 93,
                    "name": "本地角色",
                    "subject_name": "本地作品",
                    "subject_id": 100,
                    "subject_type": 2,
                    "staff": "主角",
                },
            ],
        )

        payload = BangumiCreditsService(runtime).person_works(9, fetch=False)

        assert payload["items"][0]["subject_id"] == 100
        assert payload["items"][0]["local_bangumi_id"] == 8
        assert payload["items"][1]["subject_id"] == 200
        assert payload["items"][1]["local_bangumi_id"] is None
        assert payload["items"][1]["cover"] == "https://lain.bgm.tv/pic/cover/l/b.jpg"
        assert payload["items"][1]["staff"] == "主题歌演出 / 配角"
        assert payload["items"][1]["participation"] == "OP / 1, 2"
        assert payload["items"][1]["episode_count"] == 0
        assert payload["items"][1]["roles"] == [{"id": 91, "name": "对应角色", "staff": "主角"}]
        assert len(payload["items"]) == 2
        assert payload["person"]["name"] == "声優甲"
        assert payload["person"]["name_cn"] == "声优甲"
    finally:
        runtime.close()


def test_person_works_returns_up_to_256_items(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.set_cache("bangumi_person", "9", {"id": 9, "name": "监督甲"})
        runtime.repository.set_cache(
            "bangumi_person_subjects",
            "9",
            [
                {"id": 1000 + index, "type": 2, "name": f"作品 {index}", "staff": "导演"}
                for index in range(300)
            ],
        )
        runtime.repository.set_cache("bangumi_person_characters", "9", [])

        payload = BangumiCreditsService(runtime).person_works(9, fetch=False)

        assert len(payload["items"]) == 256
    finally:
        runtime.close()


def test_person_works_prefers_voice_roles_filters_mv_and_infers_clear_sequel_role(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.set_cache(
            "bangumi_person",
            "9",
            {"id": 9, "name": "声優甲"},
        )
        runtime.repository.set_cache(
            "bangumi_person_subjects",
            "9",
            [
                {
                    "id": 501205,
                    "type": 2,
                    "name": "Unnamed Memory Act.2",
                    "name_cn": "无名记忆 第二季",
                    "staff": "主题歌作词",
                    "image": "https://lain.bgm.tv/pic/cover/l/act2.jpg",
                },
                {
                    "id": 623179,
                    "type": 2,
                    "name": "「ray 超かぐや姫！Version」MV",
                    "staff": "主题歌演出",
                },
            ],
        )
        runtime.repository.set_cache(
            "bangumi_person_characters",
            "9",
            [
                {
                    "id": 148189,
                    "name": "シルヴィア",
                    "subject_name": "Unnamed Memory",
                    "subject_name_cn": "无名记忆",
                    "subject_id": 410939,
                    "subject_type": 2,
                    "staff": "配角",
                },
                {
                    "id": 189813,
                    "name": "かぐや",
                    "subject_name": "超かぐや姫！",
                    "subject_name_cn": "超时空辉夜姬！",
                    "subject_id": 604826,
                    "subject_type": 2,
                    "staff": "主角",
                },
                {
                    "id": 189813,
                    "name": "かぐや",
                    "subject_name": "「ray 超かぐや姫！Version」MV",
                    "subject_id": 623179,
                    "subject_type": 2,
                    "staff": "主角",
                },
            ],
        )

        payload = BangumiCreditsService(runtime).person_works(9, fetch=False)
        by_id = {item["subject_id"]: item for item in payload["items"]}

        assert by_id[501205]["roles"] == [{"id": 148189, "name": "シルヴィア", "staff": "配角"}]
        assert by_id[604826]["title"] == "超时空辉夜姬！"
        assert by_id[604826]["roles"] == [{"id": 189813, "name": "かぐや", "staff": "主角"}]
        assert 623179 not in by_id
    finally:
        runtime.close()


def test_person_works_fetches_full_profile_when_actor_stub_exists(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.set_cache(
            "bangumi_characters",
            "100",
            [{"actors": [{"id": 9, "name": "声優甲"}]}],
        )
        runtime.repository.set_cache("bangumi_person_subjects", "9", [])
        runtime.repository.set_cache("bangumi_person_characters", "9", [])
        requested: list[int] = []

        def person(person_id: int) -> dict[str, object]:
            requested.append(person_id)
            return {
                "id": person_id,
                "name": "声優甲",
                "infobox": [{"key": "简体中文名", "value": "声优甲"}],
            }

        graph_for(runtime).clients.metadata.person = person

        payload = BangumiCreditsService(runtime).person_works(9)

        assert requested == [9]
        assert payload["person"]["name"] == "声優甲"
        assert payload["person"]["name_cn"] == "声优甲"
    finally:
        runtime.close()


def test_staff_works_survive_optional_character_endpoint_failure(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.set_cache(
            "bangumi_subject_persons",
            "100",
            [{"id": 9, "name": "监督甲", "relation": "导演", "type": 1}],
        )
        runtime.repository.set_cache("bangumi_person", "9", {"id": 9, "name": "监督甲"})
        runtime.repository.set_cache(
            "bangumi_person_subjects",
            "9",
            [{"id": 100, "type": 2, "name": "作品甲", "staff": "导演"}],
        )
        graph_for(runtime).clients.metadata.person_characters = lambda _person_id: (_ for _ in ()).throw(
            RuntimeError("not a voice actor")
        )

        payload = BangumiCreditsService(runtime).person_works(9)

        assert payload["person"]["kind"] == "staff"
        assert payload["items"][0]["title"] == "作品甲"
        assert payload["items"][0]["staff"] == "导演"
        assert payload["items"][0]["roles"] == []
    finally:
        runtime.close()


def test_prefetch_negative_caches_missing_related_subject(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {"items": [{"id": 8, "bangumi_tv": {"subject": {"id": 100}}}]},
            100.0,
        )
        runtime.repository.set_cache(
            "bangumi_characters",
            "100",
            [{"actors": [{"id": 9, "name": "声优甲"}]}],
        )
        runtime.repository.set_cache("bangumi_subject_persons", "100", [])
        runtime.repository.set_cache("bangumi_person", "9", {"id": 9, "name": "声优甲"})
        runtime.repository.set_cache("bangumi_person_subjects", "9", [])
        runtime.repository.set_cache(
            "bangumi_person_characters",
            "9",
            [{"subject_id": 999, "subject_type": 2, "subject_name": "已删除条目"}],
        )

        class MissingSubjectError(RuntimeError):
            code = 404

        requested: list[int] = []

        def subject(subject_id: int) -> dict[str, object]:
            requested.append(subject_id)
            raise MissingSubjectError("not found")

        graph_for(runtime).clients.metadata.subject = subject
        service = BangumiCreditsService(runtime)
        assert service.prefetch_one() is True
        assert requested == [999]
        negative = runtime.repository.get_cache_entry("bangumi_missing_subject", "999")
        assert negative and negative["value"]["status"] == 404
        assert service.prefetch_one() is False
        assert requested == [999]
    finally:
        runtime.close()


def test_prefetch_rotation_continues_past_deleted_subject_404(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {"items": [
                {"id": 8, "bangumi_tv": {"subject": {"id": 100}}},
                {"id": 9, "bangumi_tv": {"subject": {"id": 101}}},
            ]},
            100.0,
        )

        class MissingSubjectError(RuntimeError):
            code = 404

        requested: list[int] = []

        def characters(subject_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh
            requested.append(subject_id)
            if subject_id == 100:
                raise MissingSubjectError("deleted on bgm.tv")
            runtime.repository.set_cache("bangumi_characters", str(subject_id), [{"actors": []}])
            return [{"actors": []}]

        def subject_persons(subject_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh
            runtime.repository.set_cache("bangumi_subject_persons", str(subject_id), [])
            return []

        metadata = graph_for(runtime).clients.metadata
        metadata.characters = characters
        metadata.subject_persons = subject_persons
        service = BangumiCreditsService(runtime)

        # 100 的 404 只跳过并推进游标, 同一轮转继续做 101, 不抛异常不卡死。
        assert service.prefetch_one() is True
        assert requested[:2] == [100, 101]
        assert service.prefetch_one() is True
        assert service.prefetch_one() is False
    finally:
        runtime.close()


def test_prefetch_rotation_continues_past_deleted_person_404(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {"items": [{"id": 8, "bangumi_tv": {"subject": {"id": 100}}}]},
            100.0,
        )
        runtime.repository.set_cache(
            "bangumi_characters",
            "100",
            [
                {"actors": [{"id": 9, "name": "已删除声优"}, {"id": 10, "name": "声优乙"}]},
            ],
        )
        runtime.repository.set_cache("bangumi_subject_persons", "100", [])

        class MissingPersonError(RuntimeError):
            code = 404

        requested: list[int] = []

        def person(person_id: int, force_refresh: bool = False) -> dict[str, object]:
            del force_refresh
            requested.append(person_id)
            if person_id == 9:
                raise MissingPersonError("deleted on bgm.tv")
            value = {"id": person_id, "name": "声优乙", "images": {}}
            runtime.repository.set_cache("bangumi_person", str(person_id), value)
            return value

        def person_subjects(person_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh
            runtime.repository.set_cache("bangumi_person_subjects", str(person_id), [])
            return []

        def person_characters(person_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh, person_id
            return []

        metadata = graph_for(runtime).clients.metadata
        metadata.person = person
        metadata.person_subjects = person_subjects
        metadata.person_characters = person_characters
        service = BangumiCreditsService(runtime)

        # 9 的 404 跳过并推进游标, 同一轮转继续做 10。
        assert service.prefetch_one() is True
        assert requested == [9, 10]
    finally:
        runtime.close()


def test_priority_prefetch_clears_queue_when_person_deleted(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = BangumiCreditsService(runtime)
        assert service.queue_people([{"id": 9, "name": "已删除声优"}], voice_actor=True) == 1
        assert service.has_priority_prefetch() is True
        requested: list[int] = []

        class MissingPersonError(RuntimeError):
            code = 404

        def person(person_id: int, force_refresh: bool = False) -> dict[str, object]:
            del force_refresh
            requested.append(person_id)
            raise MissingPersonError("deleted on bgm.tv")

        graph_for(runtime).clients.metadata.person = person

        assert service.prefetch_one() is True
        assert requested == [9]
        # 死 id 不再占住队首: 队列条目被清除。
        assert service.has_priority_prefetch() is False
    finally:
        runtime.close()


def test_priority_prefetch_warms_person_in_stages_and_removes_queue(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = BangumiCreditsService(runtime)
        assert service.queue_people([{"id": 9, "name": "声优甲"}], voice_actor=True) == 1
        assert service.has_priority_prefetch() is True
        requested: list[str] = []

        def person(person_id: int, force_refresh: bool = False) -> dict[str, object]:
            del force_refresh
            requested.append(f"profile:{person_id}")
            value = {"id": person_id, "name": "声优甲", "images": {}}
            runtime.repository.set_cache("bangumi_person", str(person_id), value)
            return value

        def subjects(person_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh
            requested.append(f"works:{person_id}")
            runtime.repository.set_cache("bangumi_person_subjects", str(person_id), [])
            return []

        def characters(person_id: int, force_refresh: bool = False) -> list[dict[str, object]]:
            del force_refresh
            requested.append(f"roles:{person_id}")
            runtime.repository.set_cache("bangumi_person_characters", str(person_id), [])
            return []

        graph_for(runtime).clients.metadata.person = person
        graph_for(runtime).clients.metadata.person_subjects = subjects
        graph_for(runtime).clients.metadata.person_characters = characters

        assert service.prefetch_one() is True
        assert service.prefetch_one() is True
        assert service.prefetch_one() is True
        assert service.prefetch_one() is True
        assert requested == ["profile:9", "works:9", "roles:9"]
        assert service.has_priority_prefetch() is False
        assert service.queue_people([{"id": 9}], voice_actor=True) == 0
    finally:
        runtime.close()


def test_mikan_search_retries_without_season_suffix_after_empty_exact_result(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert mikan_search_queries("间谍教室 第二季") == ["间谍教室 第二季", "间谍教室"]
        assert mikan_search_queries("スパイ教室 2nd season") == [
            "スパイ教室 2nd season",
            "スパイ教室",
        ]
        requested: list[str] = []

        def request_text(url: str) -> str:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["searchstr"][0]
            requested.append(query)
            return query

        graph_for(runtime).clients.catalog._request_text = request_text
        graph_for(runtime).clients.catalog.parse_bangumi_cards = lambda raw: (
            [] if raw == "间谍教室 第二季" else [{"id": 22, "title": "间谍教室 第二季"}]
        )
        runtime.repository.set_cache(
            "mikan_search",
            "间谍教室 第二季",
            {"query": "间谍教室 第二季", "items": [], "generated_at": "old"},
        )

        payload = graph_for(runtime).clients.catalog.search("间谍教室 第二季")

        assert requested == ["间谍教室 第二季", "间谍教室"]
        assert payload["fallback_query"] == "间谍教室"
        assert payload["items"] == [{"id": 22, "title": "间谍教室 第二季"}]
    finally:
        runtime.close()


def test_prefetch_steady_state_scan_is_batched_and_completes_without_work(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {
                "items": [
                    {"id": index, "title": f"作品 {index}", "bangumi_tv": {"subject": {"id": 100 + index}}}
                    for index in range(40)
                ]
            },
            100.0,
        )
        for index in range(40):
            runtime.repository.set_cache(
                "bangumi_characters",
                str(100 + index),
                [{"actors": [{"id": 900 + index % 8, "name": "声優"}]}],
            )
            runtime.repository.set_cache("bangumi_subject_persons", str(100 + index), [])
        for person_index in range(8):
            runtime.repository.set_cache("bangumi_person", str(900 + person_index), {"id": 900 + person_index, "name": "声優"})
            runtime.repository.set_cache("bangumi_person_subjects", str(900 + person_index), [])
            runtime.repository.set_cache(
                "bangumi_person_characters",
                str(900 + person_index),
                [{"subject_id": 5000 + person_index, "subject_type": 2, "subject_name": "远端作品"}],
            )
            runtime.repository.set_cache("subjects", str(5000 + person_index), {"id": 5000 + person_index})

        def forbidden(key: str, *_args: object, **_kwargs: object) -> Any:
            raise AssertionError(f"steady-state scan must use batched reads, got per-key read: {key}")

        runtime.repository.get_cache_entry = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.characters = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.subject_persons = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.person = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.person_subjects = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.person_characters = forbidden  # type: ignore[method-assign]
        graph_for(runtime).clients.metadata.subject = forbidden  # type: ignore[method-assign]

        assert BangumiCreditsService(runtime).prefetch_one() is False
    finally:
        runtime.close()


def test_prefetch_scan_interrupts_promptly_when_stop_event_set(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        runtime.repository.save_status(
            {"items": [{"id": 8, "bangumi_tv": {"subject": {"id": 100}}}]},
            100.0,
        )
        stop = threading.Event()
        stop.set()

        with pytest.raises(InterruptedError):
            BangumiCreditsService(runtime).prefetch_one(stop=stop)
    finally:
        runtime.close()


def test_worker_credits_prefetch_backs_off_when_scan_is_idle(tmp_path: Path) -> None:
    worker = Worker(config_for(tmp_path))
    try:
        calls: list[int] = []

        class IdleCredits:
            def has_priority_prefetch(self) -> bool:
                return False

            def prefetch_one(self, *, stop: threading.Event | None = None) -> bool:
                calls.append(1)
                return False

        worker.credits = IdleCredits()  # type: ignore[assignment]
        worker.runtime.repository.acquire_lease = lambda *_args, **_kwargs: True  # type: ignore[method-assign]

        worker.prefetch_credits()
        assert len(calls) == 1
        assert worker.credits_idle_until > time.time()

        worker.last_credits_prefetch -= 120
        worker.prefetch_credits()
        assert len(calls) == 1

        worker.credits_idle_until = 0.0
        worker.prefetch_credits()
        assert len(calls) == 2
    finally:
        worker.runtime.close()


def test_cast_resolves_local_media_virtual_items(tmp_path: Path) -> None:
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        virtual = {
            "id": 1_000_000_001,
            "title": "约会大作战",
            "season": 1,
            "installment_kind": "tv",
            "bangumi_tv": {"subject_id": 100, "subject": {"id": 100}},
        }
        graph_for(runtime).catalog_snapshot.status_item_by_id = lambda bangumi_id: virtual if int(bangumi_id) == virtual["id"] else None  # type: ignore[method-assign]
        runtime.repository.set_cache(
            "bangumi_characters",
            "100",
            [{"actors": [{"id": 9, "name": "声优甲"}]}],
        )

        payload = BangumiCreditsService(runtime).cast(1_000_000_001, fetch=False)

        assert payload["ok"] is True
        assert payload["state"] == "ready"
        assert payload["items"][0]["name"] == "声优甲"
    finally:
        runtime.close()
