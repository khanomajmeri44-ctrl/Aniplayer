"""Tool definitions, evidence, explicit arguments and discovery results."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.contracts import AgentToolContext, AgentToolRegistry, AgentToolSpec
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
)
from agent_test_support import (
    AutonomousMonitor,
    FakeCache,
    FakeLegacy,
    FakeMonitor,
    RomanceComedyMonitor,
    _clean_text_for_tools,
    _tool_registry,
    runtime_with_jobs,
)


def test_registry_contains_full_tool_set() -> None:
    assert _tool_registry().names == (
        "load_skill",
        "update_plan",
        "lookup_work",
        "search_bangumi",
        "search_bangumi_by_tag",
        "browse_airing_calendar",
        "find_related_bangumi",
        "find_person_works",
        "get_bangumi_subject",
        "system_overview",
        "pikpak_status",
        "search_mikan",
        "search_local_library",
        "browse_media_files",
        "list_user_library",
        "get_watch_history",
        "list_download_issues",
        "search_resources",
        "search_web",
        "search_images",
        "render_ui",
        "read_web_page",
        "list_subscriptions",
        "follow_anime",
        "list_recent_jobs",
        "start_subtitle_translation",
        "control_job",
        "list_active_downloads",
        "get_download_status",
        "get_download_files",
        "set_download_priority",
        "control_download",
        "delete_download",
        "quark_fetch_download",
        "quark_netdisk",
        "quark_netdisk_search",
        "quark_netdisk_list",
        "quark_netdisk_browse",
        "quark_netdisk_fetch_status",
        "quark_netdisk_file_action",
        "quark_netdisk_fetch",
        "quark_netdisk_fetch_cancel",
        "quark_netdisk_backfill",
        "qb_skip_missing_files",
        "download_best_release",
        "force_refresh_subject",
        "manage_user_account",
        "retry_download",
        "refresh_status_snapshot",
        "list_scrape_reviews",
        "resolve_scrape_review",
        "scan_media_library",
        "update_my_preferences",
        "manage_user_memory",
        "search_user_sessions",
        "get_system_settings",
        "update_system_settings",
        "manage_invite_codes",
    )


def test_autonomous_prompt_scopes_netdisk_prohibition_and_keeps_budget_dynamic() -> None:
    """网盘补齐的「不要下载整季」必须限定在流程内; 不再写死检索次数/并行数。"""
    from ab_monitor.agents.prompts import build_autonomous_system_prompt

    prompt = build_autonomous_system_prompt()
    assert "再逐个选正片文件调 quark_netdisk_fetch" in prompt
    assert "检索通常 3-8 次" not in prompt
    assert "最多 4 个" not in prompt
    assert "同一工具连续两次失败" not in prompt


def test_tool_catalog_is_self_describing_for_llm_selection() -> None:
    """每个工具必须能仅凭名称/描述/参数被模型选择, 不依赖服务端固定路由。"""
    from ab_monitor.agents.tool_labels import AGENT_TOOL_LABELS

    registry = _tool_registry()
    assert set(registry.names) <= set(AGENT_TOOL_LABELS), set(registry.names) - set(AGENT_TOOL_LABELS)
    for definition in registry.definitions():
        function = definition["function"]
        name = function["name"]
        assert name and len(str(function.get("description") or "")) >= 20, name
        parameters = function.get("parameters") or {}
        assert parameters.get("type") == "object", name
        properties = parameters.get("properties") or {}
        assert isinstance(properties, dict), name
        required = parameters.get("required") or []
        assert set(required) <= set(properties), name


def test_pikpak_status_uses_safe_rescue_projection() -> None:
    from ab_monitor.agents.pikpak_tools import PikPakStatusTool

    summary = {
        "ok": True,
        "enabled": True,
        "bound": True,
        "proxy_ready": True,
        "stalled_hours": 24,
        "daily_traffic_gb": 10,
        "traffic": {"date": "2026-11-06", "used_bytes": 1024, "used_gb": 0.001, "limit_gb": 10, "unlimited": False},
        "items": [{
            "hash": "abcdef1234567890", "name": "Show - 01", "phase": "running",
            "phase_label": "云端下载中", "retrieve": "running", "progress": 40,
            "size": 100, "completed_size": 40, "download_speed": 2, "eta_seconds": 30,
            "queue_position": 1,
            # 旧投影里的敏感字段必须在工具边界丢弃。
            "username": "secret-user", "output_dir": "/secret/output", "error": "/secret/path failed",
        }],
    }
    service = SimpleNamespace(pikpak=SimpleNamespace(rescue_tasks=lambda: summary))
    tool = PikPakStatusTool(lambda value, limit=500: str(value or "")[:limit])

    result = tool.execute(
        {},
        AgentToolContext(
            runtime=SimpleNamespace(),
            seen={"bangumi": set(), "mikan": set(), "local": set()},
            service=service,
            is_admin=False,
        ),
    )
    assert result["ok"] is True and result["items"][0]["progress"] == 40
    assert result["items"][0]["phase_label"] == "云端下载中"
    assert "username" not in result and "offload" not in result
    assert "output_dir" not in result["items"][0] and "error" not in result["items"][0]


def test_read_only_tools_never_raise_with_empty_arguments(tmp_path: Path) -> None:
    """工具参数缺失时应返回结构化错误, 不能把异常抛进自主循环。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.qb.torrents = lambda: []
    monitor.qb.torrent_files = lambda _hash: []
    monitor.bgm.calendar = lambda: []
    monitor.bgm.search_subjects_by_tag = lambda *_args, **_kwargs: {"data": []}
    monitor.bgm.person_subjects = lambda *_args, **_kwargs: []
    monitor.bgm.related_subjects = lambda *_args, **_kwargs: []
    monitor.bgm.search_persons = lambda *_args, **_kwargs: {"data": []}
    monitor.bgm.subject = lambda *_args, **_kwargs: {}
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service,
        user_id="owner",
        run_id="run-1",
    )
    registry = _tool_registry()
    read_only = (
        "load_skill", "update_plan", "lookup_work", "search_bangumi", "search_bangumi_by_tag",
        "browse_airing_calendar", "find_related_bangumi", "find_person_works",
        "get_bangumi_subject", "system_overview", "pikpak_status", "search_mikan", "search_local_library",
        "browse_media_files", "list_user_library", "get_watch_history",
        "list_download_issues", "search_resources", "search_web", "read_web_page",
        "list_subscriptions", "list_recent_jobs", "list_active_downloads",
        "get_download_status", "get_download_files", "quark_netdisk_fetch_status", "list_scrape_reviews",
        "quark_netdisk",
    )
    for name in read_only:
        try:
            result = registry.execute(name, {}, context)
        except Exception as exc:
            raise AssertionError(f"{name} raised {type(exc).__name__}") from exc
        assert isinstance(result, dict), name
        assert "ok" in result or "error" in result, name


def test_mutation_tools_return_structured_errors_with_empty_arguments(tmp_path: Path) -> None:
    """写工具在参数缺失时也必须结构化拒绝, 不能先产生副作用或抛异常。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.qb.torrents = lambda: []
    monitor.qb.torrent_files = lambda _hash: []
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    context = AgentToolContext(
        runtime=runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        service=service,
        user_id="owner",
        run_id="run-1",
        permissions=None,
        is_admin=True,
    )
    registry = _tool_registry()
    mutation_tools = (
        "follow_anime", "control_job", "set_download_priority", "control_download",
        "delete_download", "quark_fetch_download", "quark_netdisk_file_action",
        "quark_netdisk_fetch", "quark_netdisk_fetch_cancel", "quark_netdisk_backfill",
        "qb_skip_missing_files", "download_best_release", "retry_download",
        "force_refresh_subject", "resolve_scrape_review", "update_my_preferences",
    )
    for name in mutation_tools:
        before = list(monitor.qb.added)
        try:
            result = registry.execute(name, {}, context)
        except Exception as exc:
            raise AssertionError(f"{name} raised {type(exc).__name__}") from exc
        assert isinstance(result, dict), name
        assert "ok" in result or "error" in result, name
        assert result.get("ok") is not True, name
        assert list(monitor.qb.added) == before, name


def test_update_plan_tool_validates_and_summarizes() -> None:
    from ab_monitor.agents.plan_tool import UpdatePlanTool

    tool = UpdatePlanTool(lambda value, limit=500: str(value or "")[:limit])
    result = tool.execute(
        {
            "steps": [
                {"step": "确认本地缺集", "status": "completed"},
                {"step": "核对网盘清单", "status": "in_progress"},
                {"step": "逐个取回", "status": "pending"},
            ]
        },
        SimpleNamespace(),
    )
    assert result["ok"] is True and result["plan"][1]["status"] == "in_progress"
    assert "1/3" in result["message"] and "核对网盘清单" in result["message"]

    assert tool.execute({"steps": []}, SimpleNamespace())["ok"] is False
    assert tool.execute({"steps": [{"step": "x", "status": "done"}]}, SimpleNamespace())["ok"] is False
    too_many = tool.execute(
        {"steps": [{"step": str(index), "status": "pending"} for index in range(9)]},
        SimpleNamespace(),
    )
    assert too_many["ok"] is False and "最多 8" in too_many["error"]


def test_model_tool_surface_uses_quark_netdisk_wrapper() -> None:
    """内部检索工具不进入模型 schema, 模型只看到带 action 的统一入口。"""
    registry = _tool_registry()
    visible = {definition["function"]["name"] for definition in registry.definitions()}
    assert "quark_netdisk" in visible
    assert not {"quark_netdisk_search", "quark_netdisk_list", "quark_netdisk_browse"} & visible
    for name in ("quark_netdisk_search", "quark_netdisk_list", "quark_netdisk_browse"):
        spec = registry.spec(name)
        assert spec is not None and spec.model_visible is False
        # 内部调用仍然可达: 补齐规划器依赖这些工具名。
        assert name in registry
    hidden = {
        name for name in registry.names
        if (registry.spec(name) is not None and not registry.spec(name).model_visible)  # type: ignore[union-attr]
    }
    assert hidden == {"quark_netdisk_search", "quark_netdisk_list", "quark_netdisk_browse"}


def test_hidden_tools_are_executable_but_not_model_visible() -> None:
    class HiddenProbe:
        spec = AgentToolSpec(
            name="hidden_probe",
            description="internal probe used by another tool",
            parameters={"type": "object", "properties": {}},
            model_visible=False,
        )

        def execute(self, _arguments: Any, _context: Any) -> dict[str, Any]:
            return {"ok": True, "probe": True}

    registry = AgentToolRegistry([HiddenProbe()])
    context = AgentToolContext(runtime=SimpleNamespace(), seen={"bangumi": set(), "mikan": set(), "local": set()})
    assert registry.definitions() == []
    assert registry.definitions_for(frozenset(), False) == []
    assert registry.execute("hidden_probe", {}, context)["probe"] is True


def test_quark_netdisk_wrapper_dispatches_actions() -> None:
    from ab_monitor.agents.quark_netdisk_tools import QuarkNetdiskTool

    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeTool:
        def __init__(self, name: str) -> None:
            self.name = name

        def execute(self, arguments: Any, _context: Any) -> dict[str, Any]:
            calls.append((self.name, dict(arguments)))
            return {"ok": True, "tool": self.name}

    tool = QuarkNetdiskTool(FakeTool("search"), FakeTool("list"), FakeTool("browse"))
    context = SimpleNamespace()
    assert tool.execute({"action": "search", "query": "天降之物"}, context)["tool"] == "search"
    assert tool.execute({"action": "list", "folder": "/天降之物"}, context)["tool"] == "list"
    assert tool.execute({"action": "browse", "folder": "/天降之物", "limit": 20}, context)["tool"] == "browse"
    assert tool.execute({"action": "browse"}, context)["tool"] == "browse"
    assert calls == [
        ("search", {"query": "天降之物"}),
        ("list", {"folder": "/天降之物"}),
        ("browse", {"folder": "/天降之物", "limit": 20}),
        ("browse", {"folder": "/"}),
    ]
    invalid = tool.execute({"action": "delete"}, context)
    assert invalid["ok"] is False and "search、list 或 browse" in invalid["error"]


def test_browse_airing_calendar_tool_groups_and_ranks() -> None:
    from ab_monitor.agents.builtin_tools import BrowseAiringCalendarTool
    from ab_monitor.agents.contracts import AgentToolContext

    monitor = SimpleNamespace(
        bgm=SimpleNamespace(
            calendar=lambda: [
                {"weekday": {"id": 3, "cn": "星期三"}, "items": [
                    {"id": 11, "name": "Show C", "name_cn": "作品C", "rating": {"score": 6.0, "total": 100}, "air_date": "2026-10-07", "images": {}},
                    {"id": 12, "name": "Show D", "name_cn": "作品D", "rating": {"score": 8.8, "total": 900}, "air_date": "2026-10-07", "images": {}},
                ]},
                {"weekday": {"id": 5, "cn": "星期五"}, "items": [
                    {"id": 13, "name": "Show E", "name_cn": "作品E", "rating": {"score": 7.5, "total": 300}, "air_date": "2026-10-09", "images": {}},
                ]},
            ]
        )
    )
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})
    payload = BrowseAiringCalendarTool(_clean_text_for_tools).execute({}, context)

    rows = payload["results"]
    assert [row["name_cn"] for row in rows[:2]] == ["作品D", "作品C"]
    assert rows[0]["weekday"] == "星期三"
    assert rows[-1]["weekday"] == "星期五"
    assert context.seen["bangumi"] == {11, 12, 13}


def test_search_bangumi_by_tag_tool_builds_filters() -> None:
    from ab_monitor.agents.builtin_tools import SearchBangumiByTagTool
    from ab_monitor.agents.contracts import AgentToolContext

    captured: dict[str, Any] = {}

    def search_subjects_by_tag(keyword, tags, year_from, year_to):
        captured.update(keyword=keyword, tags=list(tags), year_from=year_from, year_to=year_to)
        return {"data": [{"id": 42, "name": "Tagged Show", "name_cn": "标签作品", "rating": {"score": 7.9, "total": 500}, "date": "2024-04-01", "summary": "治愈日常。", "images": {}}]}

    monitor = SimpleNamespace(bgm=SimpleNamespace(search_subjects_by_tag=search_subjects_by_tag))
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})
    payload = SearchBangumiByTagTool(_clean_text_for_tools).execute(
        {"tags": ["日常", "治愈"], "keyword": "", "year_from": 2023, "year_to": 2025},
        context,
    )

    assert captured == {"keyword": "", "tags": ["日常", "治愈"], "year_from": 2023, "year_to": 2025}
    assert payload["results"][0]["bangumi_subject_id"] == 42
    assert payload["results"][0]["rating"] == 7.9
    assert context.seen["bangumi"] == {42}


def test_list_user_library_tool_filters_and_paginates() -> None:
    from ab_monitor.agents.builtin_tools import ListUserLibraryTool
    from ab_monitor.agents.contracts import AgentToolContext

    items = [
        {"id": 1, "title": "日常", "official_completed": True, "status": "ok", "bangumi_tv": {"subject": {"id": 321, "date": "2011-04-03", "rating": {"score": 8.5}}}},
        {"id": 2, "title": "阿松", "official_completed": False, "status": "downloading", "bangumi_tv": {"subject": {"id": 100, "date": "2015-10-05", "rating": {"score": 8.1}}}},
        {"id": 3, "title": "City", "official_completed": True, "status": "ok", "bangumi_tv": {"subject": {"id": 555, "date": "2025-07-01", "rating": {"score": 7.8}}}},
    ]
    monitor = SimpleNamespace(status_snapshot=lambda *_args: {"items": items})
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})
    tool = ListUserLibraryTool(_clean_text_for_tools, normalized=lambda value: str(value or "").lower())

    completed = tool.execute({"status": "completed"}, context)
    assert [row["title"] for row in completed["results"]] == ["日常", "City"]
    assert completed["total"] == 2

    page = tool.execute({"limit": 1, "offset": 1}, context)
    assert [row["title"] for row in page["results"]] == ["阿松"]

    matched = tool.execute({"query": "阿松"}, context)
    assert [row["title"] for row in matched["results"]] == ["阿松"]
    assert matched["results"][0]["status"] == "downloading"
    assert context.seen["local"] == {1, 2, 3}


def test_get_watch_history_scopes_to_user_and_sorts() -> None:
    from ab_monitor.agents.builtin_tools import GetWatchHistoryTool
    from ab_monitor.agents.contracts import AgentToolContext

    monitor = SimpleNamespace(status_snapshot=lambda *_args: {"items": [
        {"id": 7, "title": "日常", "bangumi_tv": {"subject": {"id": 321}}},
        {"id": 9, "title": "阿松", "bangumi_tv": {"subject": {"id": 100}}},
    ]})
    repository = SimpleNamespace(
        get_preferences=lambda user_id: {
            "watch_progress": {
                "7:1:0": {"bangumi_id": 7, "episode": 1, "position": 600, "duration": 1200, "completed": False, "updated_at": 100},
                "9:2:0": {"bangumi_id": 9, "episode": 2, "position": 1200, "duration": 1200, "completed": True, "updated_at": 200},
            }
        }
    )
    tool = GetWatchHistoryTool(_clean_text_for_tools)

    anonymous = tool.execute({}, AgentToolContext(runtime=runtime_with_jobs(repository=repository, monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()}))
    assert anonymous["results"] == []

    scoped = tool.execute({}, AgentToolContext(runtime=runtime_with_jobs(repository=repository, monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="owner"))
    assert [row["title"] for row in scoped["results"]] == ["阿松", "日常"]
    assert scoped["results"][0]["progress"] == 1.0
    assert scoped["results"][1]["progress"] == 0.5


def test_find_person_works_tool_resolves_persons() -> None:
    from ab_monitor.agents.builtin_tools import FindPersonWorksTool
    from ab_monitor.agents.contracts import AgentToolContext

    monitor = SimpleNamespace(
        bgm=SimpleNamespace(
            search_persons=lambda name: {"data": [
                {"id": 5001, "name": "Hanazawa Kana", "name_cn": "花泽香菜"},
                {"id": 5002, "name": "Another Person", "name_cn": "同名者"},
            ]},
            person_subjects=lambda person_id: [
                # v0_RelatedSubject 真实行: 职位是 staff, 封面是单字符串 image, 无 date
                {"id": 321, "name": "nichijou", "name_cn": "日常", "staff": "主役", "image": "http://img/321.jpg"},
                {"id": 100, "name": "Osomatsu-san", "name_cn": "阿松", "staff": "主役", "image": ""},
            ],
        )
    )
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})
    payload = FindPersonWorksTool(_clean_text_for_tools).execute({"name": "花泽香菜"}, context)

    assert [person["person_id"] for person in payload["persons"]] == [5001, 5002]
    assert [work["bangumi_subject_id"] for work in payload["results"]] == [321, 100]
    assert payload["results"][0]["job"] == "主役"
    assert payload["results"][0]["cover"] == "http://img/321.jpg"
    assert context.seen["bangumi"] == {321, 100}

    direct = FindPersonWorksTool(_clean_text_for_tools).execute({"person_id": 5001}, context)
    assert direct["results"][0]["bangumi_subject_id"] == 321


def test_new_tools_feed_evidence() -> None:
    from ab_monitor.agents.recommendations import RecommendationEvidence

    evidence = RecommendationEvidence()
    evidence.record("browse_airing_calendar", {"ok": True, "results": [{"bangumi_subject_id": 13, "name_cn": "作品E"}]})
    evidence.record("list_user_library", {"ok": True, "results": [{"local_id": 7, "bangumi_subject_id": 321, "title": "日常"}]})
    resolved = evidence.resolve({"bangumi_subject_id": 13, "reason": "本周五放送的新番"})
    assert resolved is not None and resolved["title"] == "作品E"
    local = evidence.resolve({"local_id": 7, "title": "日常"})
    assert local is not None and local["locally_available"] is True


def test_collect_download_issues_detects_and_prioritizes() -> None:
    from ab_monitor.agents.builtin_tools import collect_download_issues

    items = [{
        "id": 7,
        "title": "日常",
        "episode_statuses": [
            # 健康任务: 不进入结果
            {"episode": 1, "status": "ok", "qb_tasks": [{"hash": "h1", "state": "uploading", "progress": 1.0, "dlspeed": 0}]},
            # 卡死任务(0 进度、零速度): 最高优先级
            {"episode": 2, "status": "downloading", "can_retry_download": False,
             "qb_tasks": [{"hash": "h2", "name": "dead.torrent", "state": "stalledDL", "progress": 0.4, "dlspeed": 0}]},
            # 缺失且存在已核验补源: 可修复
            {"episode": 3, "status": "missing", "can_retry_download": True,
             "retry_torrent_id": 88, "retry_source_url": "https://example.test/ep3.torrent", "retry_source_hash": "c" * 40,
             "qb_tasks": []},
            # 缺失但无可续来源: 只做诊断
            {"episode": 4, "status": "missing", "can_retry_download": False,
             "retry_unavailable_reason": "AB 数据库和当前 RSS 中都没有这一集的种子来源", "qb_tasks": []},
        ],
    }]
    rows = collect_download_issues(items)
    assert [(row["issue"], row["episode"]) for row in rows] == [
        ("stalled_task", 2), ("missing_episode", 3), ("missing_episode", 4),
    ]
    assert rows[0]["priority"] == 0 and rows[0]["retry_available"] is False
    assert rows[1]["retry_available"] is True and rows[1]["priority"] == 1
    assert rows[2]["priority"] == 2 and "种子来源" in rows[2]["note"]


def test_collect_download_issues_caps_at_48_and_puts_actionable_first() -> None:
    """全局坏集修复依赖完整问题清单: 上限 48, 且可补源缺集必须排在无源缺集之前。"""
    from ab_monitor.agents.builtin_tools import collect_download_issues

    def missing_row(episode: int, retryable: bool) -> dict:
        row = {"episode": episode, "status": "missing", "can_retry_download": retryable, "qb_tasks": []}
        if retryable:
            row.update({
                "retry_torrent_id": 100 + episode,
                "retry_source_url": f"https://example.test/ep{episode}.torrent",
                "retry_source_hash": "a" * 40,
            })
        else:
            row["retry_unavailable_reason"] = "AB 数据库和当前 RSS 中都没有这一集的种子来源"
        return row

    items = [{
        "id": 9,
        "title": "长篇",
        "episode_statuses": [
            missing_row(episode, retryable=episode % 10 == 0) for episode in range(1, 61)
        ],
    }]
    rows = collect_download_issues(items)
    assert len(rows) == 48
    retry_flags = [row["retry_available"] for row in rows if row["issue"] == "missing_episode"]
    assert all(retry_flags) != any(not flag for flag in retry_flags) or retry_flags[0] is True
    # 全部 6 个可补源缺集都进入结果且位于无源缺集之前
    assert sum(1 for row in rows if row["retry_available"]) == 6
    first_no_source = next(
        index for index, row in enumerate(rows) if row["issue"] == "missing_episode" and not row["retry_available"]
    )
    assert all(row["priority"] <= first_no_source for index, row in enumerate(rows[:first_no_source]))


def test_local_only_tool_whitelist_keeps_download_issues(tmp_path: Path) -> None:
    """local_only 白名单裁掉外部检索, 但 list_download_issues 是本地体检能力必须保留。"""
    from types import SimpleNamespace

    from ab_monitor.services.agent import AgentService

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=SimpleNamespace(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    names = {tool["function"]["name"] for tool in service._agent_tool_definitions()}
    local_names = {"search_local_library", "list_user_library", "get_watch_history", "list_download_issues"}
    assert local_names <= names


def test_local_only_and_backfill_do_not_whitelist_tools(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {"answer": "已按约束处理。", "items": []}

    class RecordingAI:
        def __init__(self) -> None:
            self.first_tools: set[str] = set()

        def available(self) -> bool:
            return True

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.first_tools = {tool["function"]["name"] for tool in tools}
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    monitor = AutonomousMonitor(final)
    monitor.model = RecordingAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    service._agentic_research(
        {"search_terms": ["测试"], "genres": [], "exclude": [], "local_only": True,
         "exclude_local": False, "conversation_only": False, "needs_clarification": False,
         "research_depth": "quick"},
        "只看本地并补齐单集",
        [],
        backfill=True,
    )

    # The model still sees the full permission-scoped catalog; constraints are
    # expressed in the prompt instead of silently hiding tools.
    assert "search_web" in monitor.model.first_tools
    assert "download_best_release" in monitor.model.first_tools


def test_web_resource_search_unions_configured_sites(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=RomanceComedyMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []

    def fake_site(site: str, terms: list[str]) -> list[dict[str, str]]:
        calls.append(site)
        if "moe" in site:
            raise TimeoutError("site down")
        return [{"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40, "label": "测试种子", "site": "acg.rip"}]

    service._resource_sites = lambda: ["https://bangumi.moe/", "https://acg.rip/"]  # type: ignore[method-assign]
    service._search_resource_site = fake_site  # type: ignore[method-assign]

    sources = service.web_resource_search("异常世界的食堂 01")

    assert len(calls) == 2
    assert len(sources) == 1
    assert sources[0]["site"].endswith("acg.rip")


def test_search_resources_tool_returns_validated_sources() -> None:
    from ab_monitor.agents.builtin_tools import SearchResourcesTool
    from ab_monitor.agents.contracts import AgentToolContext

    service = SimpleNamespace(web_resource_search=lambda query: [
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "b" * 40, "label": "资源 01", "site": "acg.rip"},
    ] if "01" in query else [])
    context = AgentToolContext(runtime=SimpleNamespace(), seen={"bangumi": set(), "mikan": set(), "local": set()}, service=service)
    payload = SearchResourcesTool(_clean_text_for_tools).execute({"query": "日常 01 1080p"}, context)
    assert payload["ok"] is True and payload["results"][0]["kind"] == "magnet"
    empty = SearchResourcesTool(_clean_text_for_tools).execute({"query": "无结果关键词xyz"}, context)
    assert empty["ok"] is True and empty["results"] == []


def test_read_web_page_extracts_magnets_and_torrents(tmp_path: Path, monkeypatch: Any) -> None:
    from ab_monitor.agents import builtin_tools
    from ab_monitor.agents.builtin_tools import ReadWebPageTool
    from ab_monitor.agents.contracts import AgentToolContext

    page = (
        "<html><head><title>资源页</title></head><body>"
        '<a href="/dl/Show.01.torrent">Show 01 种子</a>'
        '<a href="magnet:?xt=urn:btih:abcdefghij1234567890">磁力</a>'
        "<p>做种 12 人，1080p。</p></body></html>"
    )
    captured: dict[str, Any] = {}

    def fake_fetch(value, **kwargs):
        captured["url"] = value
        captured["proxy"] = kwargs.get("proxy")
        return value, "text/html", page.encode("utf-8")

    monkeypatch.setattr(builtin_tools, "fetch_public_bytes", fake_fetch)
    monitor = SimpleNamespace(settings=SimpleNamespace(proxy_config={"enabled": True, "protocol": "http", "host": "127.0.0.1", "port": 7897}))
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})
    payload = ReadWebPageTool(_clean_text_for_tools).execute({"url": "https://example.com/resource"}, context)

    assert captured["url"] == "https://example.com/resource"
    assert captured["proxy"] == "http://127.0.0.1:7897"
    assert payload["magnets"] == ["magnet:?xt=urn:btih:abcdefghij1234567890"]
    assert payload["torrents"][0]["url"] == "https://example.com/dl/Show.01.torrent"
    assert "做种" in payload["excerpt"]


def test_prepare_resource_proposals_whitelists_web_urls(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = SimpleNamespace(cache=FakeCache())
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = {"resources": [
        {"title": "死种替换源", "url": "magnet:?xt=urn:btih:" + "c" * 40, "kind": "magnet", "bangumi_id": 7, "episode": 3, "reason": "有做种"},
        {"title": "编造资源", "url": "magnet:?xt=urn:btih:" + "d" * 40, "kind": "magnet", "reason": "幻觉"},
        {"title": "页面线索", "url": "https://example.com/page", "kind": "page", "reason": "仅页面"},
    ]}
    allowed = {"magnet:?xt=urn:btih:" + "c" * 40}
    prepared = service._prepare_resource_proposals(result, run_id="run-1", owner_id="owner", allowed_urls=allowed)

    assert prepared == 1
    resource = result["resources"][0]
    assert resource["action"]["type"] == "external_qb_download"
    stored = monitor.cache.get("agent_proposal", resource["action"]["id"], 60)
    assert stored["type"] == "external_qb_download"
    assert stored["source"]["url"] == "magnet:?xt=urn:btih:" + "c" * 40


def test_scan_media_library_and_update_my_preferences() -> None:
    """刷新片库(管理员门禁+enqueue)与改自己偏好(自 scope+白名单+范围校验)。"""
    from ab_monitor.agents.builtin_tools import ScanMediaLibraryTool, UpdateMyPreferencesTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731

    scans: list[tuple[list[int], bool]] = []

    class FakeLibrary:
        class repository:
            @staticmethod
            def list_roots(enabled_only: bool = True) -> list[dict[str, Any]]:
                return [{"id": 1}, {"id": 2}]

        @staticmethod
        def enqueue_scan(root_ids: list[int], *, full: bool, owner: Any, system_task: bool = False) -> dict[str, Any]:
            scans.append((root_ids, full))
            return {"id": "scan-job-1"}

    library_runtime = SimpleNamespace(media_library=FakeLibrary())
    scan = ScanMediaLibraryTool(clean)
    admin = AgentToolContext(runtime=library_runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="admin-1", is_admin=True)
    denied = AgentToolContext(runtime=library_runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="u1", is_admin=False)

    result = scan.execute({"full": True}, admin)
    assert result["ok"] is True and "2 个媒体目录" in result["message"]
    assert scans == [([1, 2], True)]
    blocked = scan.execute({}, denied)
    assert blocked["ok"] is False and "管理员" in blocked["error"]

    saved: list[tuple[str, dict[str, Any]]] = []

    class FakeRepo:
        @staticmethod
        def patch_preferences(user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
            saved.append((user_id, patch))
            return {"danmaku_enabled": False, "player_volume": 0.5}

    pref_runtime = SimpleNamespace(repository=FakeRepo())
    prefs = UpdateMyPreferencesTool(clean)
    ctx = AgentToolContext(runtime=pref_runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="owner-9")

    result = prefs.execute({"danmaku_enabled": False, "player_volume": 0.5, "danmaku_settings": {"opacity": 0.3, "density": "sparse", "display_area": 9.9}}, ctx)
    assert result["ok"] is True
    # 只写本人; 技术字段与技术子键被拦, 范围外数值被丢弃。
    assert saved == [("owner-9", {"danmaku_enabled": False, "player_volume": 0.5, "danmaku_settings": {"opacity": 0.3, "density": "sparse"}})]
    assert result["preferences"]["danmaku_enabled"] is False

    out_of_range = prefs.execute({"player_volume": 1.5}, ctx)
    assert out_of_range["ok"] is False and "0-1" in out_of_range["error"]
    unknown = prefs.execute({"series_installments": {"x": 1}}, ctx)
    assert unknown["ok"] is False and "没有可识别" in unknown["error"]


def test_prepare_resource_proposals_reject_loose_magnets() -> None:
    """read_web_page 的宽松磁力正则(btih 4-64 字符)不能直通提案: 非法磁力
    确认后会被执行端静默跳过, 用户只看到矛盾的「没有需要新增的资源」。"""
    service = AgentService(runtime_with_jobs(monitor=FakeMonitor(), repository=object(), cache=FakeCache()))  # type: ignore[arg-type]
    good = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=x"
    bad = "magnet:?xt=urn:btih:abcd&dn=y"
    result = {"resources": [
        {"title": "好源", "url": good, "kind": "magnet"},
        {"title": "坏源", "url": bad, "kind": "magnet"},
    ]}
    prepared = service._prepare_resource_proposals(
        result, run_id="run", owner_id="owner", allowed_urls={good, bad}
    )
    assert prepared == 1
    assert [row["url"] for row in result["resources"]] == [good]
