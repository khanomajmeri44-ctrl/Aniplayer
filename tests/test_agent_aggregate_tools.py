from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.aggregate_tools import LookupWorkTool, SystemOverviewTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.fast_path import can_answer_conversation_directly
from ab_monitor.agents.recommendations import RecommendationEvidence


def _clean(value: Any, limit: int = 500) -> str:
    return str(value or "").strip()[:limit]


def _normalized(value: Any) -> str:
    return "".join(char for char in str(value or "").lower() if char.isalnum() or "\u3040" <= char <= "\u9fff")


def _runtime() -> SimpleNamespace:
    metadata = SimpleNamespace(
        search_subject=lambda _query: {
            "data": [
                {
                    "id": 1,
                    "name": "ニセコイ:",
                    "name_cn": "伪恋 第二季",
                    "date": "2015-04-10",
                    "rating": {"score": 8.1, "total": 1200},
                    "images": {"large": "https://lain.bgm.tv/pic/cover/l/1.jpg"},
                    "summary": "校园恋爱喜剧第二季。",
                }
            ]
        },
        search_mikan=lambda _query: {
            "items": [
                {
                    "id": 3905,
                    "title": "[SubGroup] 伪恋 第二季",
                    "bangumi": {"id": 1, "score": 8.0, "total": 1000},
                    "cover": "https://mikanani.me/cover/1.jpg",
                }
            ]
        },
    )
    local_item = {
        "id": 7,
        "title": "伪恋 第二季",
        "cover": "/static/local-cover.jpg",
        "bangumi_tv": {
            "subject": {
                "id": 1,
                "name": "ニセコイ:",
                "name_cn": "伪恋 第二季",
                "date": "2015-04-10",
                "rating": {"score": 8.1, "total": 1200},
                "summary": "校园恋爱喜剧第二季。",
            }
        },
        "episode_statuses": [
            {"episode": 1, "playable": True},
            {"episode": 2, "local_files": True},
            {"episode": 3, "playable": False},
        ],
    }
    catalog = SimpleNamespace(snapshot=lambda **_kwargs: {"items": [local_item]})
    return SimpleNamespace(
        research=SimpleNamespace(
            metadata=metadata,
            catalog=catalog,
            model=lambda: SimpleNamespace(available=lambda: True),
        ),
        media_library=SimpleNamespace(repository=SimpleNamespace()),
    )


def _context(runtime: Any, *, permissions: frozenset[str] | None = None, service: Any = None) -> AgentToolContext:
    return AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        permissions=permissions,
        service=service,
    )


def test_lookup_work_merges_bangumi_mikan_and_local_in_one_call() -> None:
    runtime = _runtime()
    context = _context(runtime, permissions=frozenset({"agent.use", "mikan.browse", "monitor.view"}))
    result = LookupWorkTool(_clean, _normalized).execute({"query": "伪恋 第二季"}, context)

    assert result["ok"] is True
    assert len(result["results"]) == 1
    row = result["results"][0]
    assert row["bangumi_subject_id"] == 1
    assert row["mikan_id"] == 3905
    assert row["local_id"] == 7
    assert row["playable_episodes"] == 2
    assert set(row["sources"]) == {"bangumi", "mikan", "local"}
    assert context.seen["bangumi"] == {1}
    assert context.seen["mikan"] == {3905}
    assert context.seen["local"] == {7}
    assert result["counts"] == {"bangumi": 1, "mikan": 1, "local": 1}


def test_lookup_work_omits_sources_outside_permissions() -> None:
    runtime = _runtime()
    context = _context(runtime, permissions=frozenset({"agent.use"}))
    result = LookupWorkTool(_clean, _normalized).execute({"query": "伪恋 第二季"}, context)

    assert result["ok"] is True
    row = result["results"][0]
    assert row["bangumi_subject_id"] == 1
    assert row["mikan_id"] is None
    assert row["local_id"] is None
    assert set(result["skipped"]) == {"mikan_permission", "local_permission"}
    assert context.seen["mikan"] == set()
    assert context.seen["local"] == set()


def test_lookup_work_rows_resolve_through_evidence() -> None:
    runtime = _runtime()
    context = _context(runtime, permissions=frozenset({"agent.use", "mikan.browse", "monitor.view"}))
    payload = LookupWorkTool(_clean, _normalized).execute({"query": "伪恋 第二季"}, context)
    evidence = RecommendationEvidence()
    evidence.record("lookup_work", payload)

    item = evidence.resolve({"bangumi_subject_id": 1, "reason": "同一部作品"})

    assert item is not None
    assert item["bangumi_subject_id"] == 1
    assert item["mikan_id"] == 3905
    assert item["local_bangumi_id"] == 7
    assert set(item["sources"]) == {"bangumi", "mikan", "local"}
    assert item["locally_available"] is True


def test_system_overview_reports_state_and_tool_availability() -> None:
    snapshot = {
        "items": [
            {
                "id": 7,
                "title": "伪恋 第二季",
                "finished": False,
                "episode_statuses": [
                    {"episode": 1, "playable": True},
                    {"episode": 2, "status": "missing", "can_retry_download": True},
                    {"episode": 3, "status": "missing", "can_retry_download": False},
                ],
            }
        ]
    }
    runtime = SimpleNamespace(
        research=SimpleNamespace(
            metadata=SimpleNamespace(),
            catalog=SimpleNamespace(snapshot=lambda **_kwargs: snapshot),
            model=lambda: SimpleNamespace(available=lambda: True),
        ),
        media_library=SimpleNamespace(repository=SimpleNamespace()),
    )
    service = SimpleNamespace(
        download_overview=lambda **_kwargs: {
            "qb_ok": True,
            "tracked": 2,
            "items": [{"title": "伪恋 第二季 - 01", "source": "qb", "state": "downloading", "progress": 42.0, "speed": "1.2 MB/s"}],
        },
        jobs=SimpleNamespace(queries=SimpleNamespace(list_for_user=lambda _actor: {"jobs": [
            {"title": "AI 找番", "type": "agent_search", "status": "succeeded", "percent": 100, "message": "完成"},
        ]})),
        quark=SimpleNamespace(settings=lambda: SimpleNamespace(enabled=True)),
        pikpak=SimpleNamespace(settings=lambda: SimpleNamespace(enabled=False)),
    )
    context = _context(runtime, permissions=frozenset({"monitor.view"}), service=service)
    result = SystemOverviewTool(_clean).execute({"limit": 5}, context)

    assert result["ok"] is True
    assert result["library"]["subscriptions"] == 1
    assert result["library"]["playable_episodes"] == 1
    assert result["issues"]["count"] == 1
    assert result["downloads"]["tracked"] == 2
    assert result["jobs"][0]["type"] == "agent_search"
    assert result["capabilities"] == {
        "ai": True,
        "metadata": True,
        "qb": True,
        "quark": True,
        "pikpak": False,
        "media_library": True,
        "jobs": True,
    }
    assert result["degraded"] == ["pikpak"]


def test_system_overview_marks_qb_unavailable() -> None:
    runtime = SimpleNamespace(
        research=SimpleNamespace(
            metadata=SimpleNamespace(),
            catalog=SimpleNamespace(snapshot=lambda **_kwargs: {"items": []}),
            model=lambda: SimpleNamespace(available=lambda: True),
        ),
        media_library=None,
    )
    service = SimpleNamespace(
        download_overview=lambda **_kwargs: {"qb_ok": False, "tracked": 0, "items": []},
        jobs=SimpleNamespace(queries=SimpleNamespace(list_for_user=lambda _actor: {"jobs": []})),
        quark=SimpleNamespace(settings=lambda: SimpleNamespace(enabled=False)),
        pikpak=SimpleNamespace(settings=lambda: SimpleNamespace(enabled=False)),
    )
    result = SystemOverviewTool(_clean).execute({}, _context(runtime, service=service))

    assert result["downloads"]["qb_ok"] is False
    assert "qb" in result["degraded"]


def test_conversation_direct_answer_policy() -> None:
    assert can_answer_conversation_directly(conversation_only=True, has_images=False)
    assert not can_answer_conversation_directly(conversation_only=True, has_images=True)
    assert not can_answer_conversation_directly(conversation_only=False, has_images=False)
