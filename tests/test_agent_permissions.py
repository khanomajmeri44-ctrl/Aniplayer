"""Tool visibility, principal scope, redaction and account permissions."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.builtin_tools import ManageUserAccountTool
from ab_monitor.agents.contracts import AgentToolContext, AgentToolRegistry, AgentToolSpec
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
    _redact_sensitive_text,
)
from agent_test_support import AutonomousMonitor, FakeLegacy, FakeMonitor, ModelMonitor, runtime_with_jobs

import ab_bangumi_monitor as legacy_core
from ab_bangumi_monitor import AppSettingsStore


def test_scope_denial_blocks_out_of_scope_calls() -> None:
    from ab_monitor.agents.run_scope import scope_denial

    local = {"local_only": True, "backfill": False}
    assert "只查本地" in scope_denial("search_web", {}, local)
    assert scope_denial("search_local_library", {}, local) == ""

    followup = {"followup": True}
    assert "后台核对" in scope_denial("quark_netdisk_fetch", {"folder": "/x", "files": ["02.mkv"]}, followup)
    assert scope_denial("browse_media_files", {"title": "x"}, followup) == ""

    backfill = {
        "local_only": False,
        "backfill": True,
        "backfill_episode": 2,
        "backfill_bangumi_id": 7,
    }
    assert "单集" in scope_denial("download_best_release", {"query": "Show"}, backfill)
    assert "显式指定 files" in scope_denial("quark_netdisk_fetch", {"folder": "/Show", "files": []}, backfill)
    assert "不匹配" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show", "files": ["Show - 01.mkv"]}, backfill
    )
    assert scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show", "files": ["Show - 02.mkv"]}, backfill
    ) == ""
    assert "只能重试目标作品" in scope_denial(
        "retry_download", {"bangumi_id": 8, "episode": 2}, backfill
    )
    assert scope_denial("retry_download", {"bangumi_id": 7, "episode": 2}, backfill) == ""

    titled = {
        **backfill,
        "backfill_title": "目标作品",
        "backfill_episode_label": "第2集",
    }
    assert "不可提交" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/x", "files": ["另一部作品 S09E02.mkv"]}, titled
    )
    assert "不可提交" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/x", "files": ["目标作品 SP02.mkv"]}, titled
    )
    assert "不可提交" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/x", "files": ["目标作品 S02E02.mkv"]}, titled
    )
    assert scope_denial(
        "quark_netdisk_fetch", {"folder": "/x", "files": ["目标作品 - 02.mkv"]}, titled
    ) == ""

    show_scope = {
        **backfill,
        "backfill_title": "Show",
        "backfill_episode_label": "第2集",
    }
    assert "不可提交" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show", "files": ["Showtime - 02.mkv"]}, show_scope
    )
    assert "不可提交" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show/Season 02", "files": ["Show - 02.mkv"]}, show_scope
    )
    assert scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show/Season 01", "files": ["Show - 02.mkv"]}, show_scope
    ) == ""

    show_s2 = {**show_scope, "backfill_title": "Show 第二季"}
    assert scope_denial(
        "quark_netdisk_fetch", {"folder": "/Show/Season 02", "files": ["Show - 02.mkv"]}, show_s2
    ) == ""


def test_explicit_local_only_text_enters_execution_scope(tmp_path: Path) -> None:
    from ab_monitor.agents.run_scope import explicit_local_only_query

    assert explicit_local_only_query("只看本地，不要联网查找作品") is True
    assert explicit_local_only_query("不要只看本地") is False
    assert explicit_local_only_query("联网找一下") is False

    final = {"answer": "只查本地完成。", "items": []}

    class WebAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant", "content": "",
                        "tool_calls": [{
                            "id": "web", "type": "function",
                            "function": {"name": "search_web", "arguments": '{"query":"作品"}'},
                        }],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = WebAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    service._intent = lambda *_args, **_kwargs: (  # type: ignore[method-assign]
        {"local_only": False, "exclude_local": False, "conversation_only": False,
         "needs_clarification": False, "search_terms": ["作品"]},
        "json_plan",
        "",
    )
    calls: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: calls.append(name) or {"ok": True}  # type: ignore[method-assign]
    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "只看本地，不要联网查找作品",
        action_key="local-explicit",
        local_search=False,
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run and run["intent"]["local_only"] is True
    assert run["intent"]["exclude_local"] is False
    assert calls == []


def test_local_only_scope_blocks_outbound_tools_before_execution(tmp_path: Path) -> None:
    final = {"answer": "本地范围已处理。", "items": []}

    class OutboundAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "web", "type": "function", "function": {"name": "search_web", "arguments": '{"query":"测试"}'}},
                            {"id": "dl", "type": "function", "function": {"name": "download_best_release", "arguments": '{"query":"测试"}'}},
                        ],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = OutboundAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: calls.append(name) or {"ok": True}  # type: ignore[method-assign]

    service._agentic_research(
        {"search_terms": ["测试"], "local_only": True, "exclude_local": False,
         "conversation_only": False, "needs_clarification": False, "research_depth": "quick"},
        "只看本地",
        [],
    )

    assert calls == []


def test_backfill_scope_blocks_whole_season_and_empty_files(tmp_path: Path) -> None:
    final = {"answer": "单集范围已处理。", "items": []}

    class WholeSeasonAI:
        def __init__(self) -> None:
            self.rounds = 0

        def available(self) -> bool:
            return True

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "dl", "type": "function", "function": {"name": "download_best_release", "arguments": '{"query":"测试"}'}},
                            {"id": "fetch", "type": "function", "function": {"name": "quark_netdisk_fetch", "arguments": '{"folder":"/测试","title":"测试","files":[]}'}},
                            {"id": "wrong-work", "type": "function", "function": {"name": "quark_netdisk_fetch", "arguments": '{"folder":"/测试","title":"测试","files":["另一部作品 S09E02.mkv"]}'}},
                            {"id": "wrong-type", "type": "function", "function": {"name": "quark_netdisk_fetch", "arguments": '{"folder":"/测试","title":"测试","files":["目标作品 SP02.mkv"]}'}},
                        ],
                    }
            return {"role": "assistant", "content": json.dumps(final, ensure_ascii=False)}

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = AutonomousMonitor(final)
    monitor.model = WholeSeasonAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []
    service._agent_exec_tool = lambda name, *_args, **_kwargs: calls.append(name) or {"ok": True}  # type: ignore[method-assign]

    service._agentic_research(
        {"search_terms": ["测试"], "local_only": False, "exclude_local": False,
         "conversation_only": False, "needs_clarification": False, "research_depth": "quick"},
        "补齐第2集",
        [],
        backfill=True,
        backfill_detail={"episode": 2, "bangumi_id": 7, "title": "目标作品", "episode_label": "第2集"},
    )

    assert calls == []


class _StaticTool:
    def __init__(self, name: str, required_permission: str = "", risk: str = "low") -> None:
        self.spec = AgentToolSpec(
            name=name,
            description="test tool",
            parameters={"type": "object", "properties": {}},
            required_permission=required_permission,
            risk=risk,
        )
        self.calls: list[dict[str, Any]] = []

    def execute(self, arguments: dict[str, Any], context: AgentToolContext) -> dict[str, Any]:
        self.calls.append(dict(arguments))
        return {"ok": True}


class _ReviewClient:
    def __init__(self, verdict: str = "allow", available: bool = True) -> None:
        self._verdict = verdict
        self._available = available

    def available(self) -> bool:
        return self._available

    def chat_json(self, prompt: Any, max_tokens: int = 300, enable_thinking: bool = False) -> dict[str, Any]:
        if self._verdict == "broken":
            return {"oops": True}
        return {"verdict": self._verdict, "reason": "审查意见"}


def _service_for_tools(runtime: Any, registry: AgentToolRegistry) -> AgentService:
    return AgentService(runtime=runtime, tool_registry=registry)


def test_registry_permission_gate_blocks_denied_and_allows_admin() -> None:
    tool = _StaticTool("dummy_admin_tool", required_permission="users.manage")
    registry = AgentToolRegistry([tool])
    seen = {"bangumi": set(), "mikan": set(), "local": set()}
    denied = registry.execute("dummy_admin_tool", {}, AgentToolContext(
        runtime=SimpleNamespace(), seen=seen,
        permissions=frozenset({"agent.use"}), is_admin=False,
    ))
    assert denied["ok"] is False
    assert denied["permission_required"] == "users.manage"
    assert tool.calls == []
    allowed = registry.execute("dummy_admin_tool", {}, AgentToolContext(
        runtime=SimpleNamespace(), seen=seen,
        permissions=frozenset({"users.manage"}), is_admin=False,
    ))
    assert allowed["ok"] is True
    admin = registry.execute("dummy_admin_tool", {}, AgentToolContext(
        runtime=SimpleNamespace(), seen=seen, permissions=frozenset(), is_admin=True,
    ))
    assert admin["ok"] is True
    system = registry.execute("dummy_admin_tool", {}, AgentToolContext(
        runtime=SimpleNamespace(), seen=seen,
    ))
    assert system["ok"] is True


def test_registry_definitions_for_hides_tools_outside_scope() -> None:
    registry = AgentToolRegistry([
        _StaticTool("open_tool"),
        _StaticTool("scoped_tool", required_permission="mikan.browse"),
    ])
    names = lambda defs: {d["function"]["name"] for d in defs}  # noqa: E731
    assert names(registry.definitions_for(frozenset({"agent.use"}), False)) == {"open_tool"}
    assert names(registry.definitions_for(frozenset({"agent.use", "mikan.browse"}), False)) == {"open_tool", "scoped_tool"}
    assert names(registry.definitions_for(frozenset(), True)) == {"open_tool", "scoped_tool"}
    assert names(registry.definitions()) == {"open_tool", "scoped_tool"}


def test_agent_exec_tool_reviews_high_risk_and_blocks_on_deny() -> None:
    tool = _StaticTool("high_risk_tool", risk="high")
    client = _ReviewClient(verdict="deny")
    runtime = runtime_with_jobs(repository=SimpleNamespace(), monitor=SimpleNamespace(ai_client=lambda: client))
    service = _service_for_tools(runtime, AgentToolRegistry([tool]))
    result = service._agent_exec_tool(
        "high_risk_tool", {}, {"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner", principal={"is_admin": True, "permissions": frozenset()},
    )
    assert result["ok"] is False
    assert "自动审查拦截" in result["error"]
    assert result["risk_review"]["verdict"] == "deny"
    assert tool.calls == []

    allow_client = _ReviewClient(verdict="allow")
    runtime_allow = runtime_with_jobs(repository=SimpleNamespace(), monitor=SimpleNamespace(ai_client=lambda: allow_client))
    service_allow = _service_for_tools(runtime_allow, AgentToolRegistry([tool]))
    ok = service_allow._agent_exec_tool(
        "high_risk_tool", {}, {"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner", principal={"is_admin": True, "permissions": frozenset()},
    )
    assert ok["ok"] is True
    assert ok["risk_review"]["verdict"] == "allow"
    assert len(tool.calls) == 1


def test_agent_exec_tool_fails_closed_when_reviewer_unavailable() -> None:
    tool = _StaticTool("high_risk_tool", risk="high")
    broken = _ReviewClient(available=False)
    runtime = runtime_with_jobs(repository=SimpleNamespace(), monitor=SimpleNamespace(ai_client=lambda: broken))
    service = _service_for_tools(runtime, AgentToolRegistry([tool]))
    result = service._agent_exec_tool(
        "high_risk_tool", {}, {"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner", principal={"is_admin": True, "permissions": frozenset()},
    )
    assert result["ok"] is False
    assert tool.calls == []


def test_manage_user_account_tool_guards_and_updates() -> None:
    class FakeAuth:
        def __init__(self) -> None:
            self.users = [
                {"id": "u1", "username": "alice", "role": "user", "enabled": True, "permissions": ["agent.use"]},
                {"id": "admin1", "username": "root", "role": "admin", "enabled": True},
            ]
            self.updates: list[dict[str, Any]] = []

        def list_users(self) -> list[dict[str, Any]]:
            return self.users

        def update_user(self, user_id: str, permissions: Any = None, enabled: Any = None, actor_id: Any = None, **_kwargs: Any) -> dict[str, Any]:
            target = next(u for u in self.users if u["id"] == user_id)
            if enabled is not None:
                if enabled is False and target.get("role") == "admin":
                    raise ValueError("不能停用管理员账户")
                target["enabled"] = bool(enabled)
            if permissions is not None:
                target["permissions"] = list(permissions)
            self.updates.append({"user_id": user_id, "permissions": permissions, "enabled": enabled, "actor_id": actor_id})
            return target

    auth = FakeAuth()
    tool = ManageUserAccountTool(lambda value, limit=500: str(value or "")[:limit])
    context = AgentToolContext(
        runtime=runtime_with_jobs(auth=auth), seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="admin1",
    )
    missing = tool.execute({"username": "ghost", "action": "disable"}, context)
    assert missing["ok"] is False
    admin_disable = tool.execute({"username": "root", "action": "disable"}, context)
    assert admin_disable["ok"] is False
    context_alice = AgentToolContext(
        runtime=runtime_with_jobs(auth=auth), seen={"bangumi": set(), "mikan": set(), "local": set()}, user_id="u1",
    )
    self_disable = tool.execute({"username": "alice", "action": "disable"}, context_alice)
    assert self_disable["ok"] is False
    disable = tool.execute({"username": "alice", "action": "disable"}, context)
    assert disable["ok"] is True
    assert disable["user"]["enabled"] is False
    grant = tool.execute(
        {"username": "alice", "action": "set_permissions", "permissions": ["agent.use", "monitor.view"]},
        context,
    )
    assert grant["ok"] is True
    assert grant["user"]["permissions"] == ["agent.use", "monitor.view"]
    assert len(auth.updates) == 2


def test_redact_sensitive_text_masks_paths_and_lan_addresses() -> None:
    text = r"媒体在 /opt/ab-bangumi-monitor/media/番剧 目录，代理在 http://10.220.110.30:7894/ 与 C:\media\subs。"
    cleaned = _redact_sensitive_text(text)
    assert "/opt/" not in cleaned
    assert "10.220.110.30" not in cleaned
    assert "C:" not in cleaned
    assert "[本地路径]" in cleaned
    assert "[内网地址]" in cleaned
    assert _redact_sensitive_text("https://bgm.tv/subject/1") == "https://bgm.tv/subject/1"


def test_redact_sensitive_text_masks_private_ipv6_but_keeps_public() -> None:
    cleaned = _redact_sensitive_text("内网直连 http://[fd12:3456::1]:8080 与 fe80::1 及回环 ::1。")
    assert "fd12:3456::1" not in cleaned
    assert "fe80::1" not in cleaned
    assert "::1" not in cleaned
    assert "[内网地址]" in cleaned
    assert _redact_sensitive_text("公网地址 2606:4700::1111 保持原样") == "公网地址 2606:4700::1111 保持原样"
    # 形似 IPv6 的时间必须原样保留。
    assert _redact_sensitive_text("更新于 10:07:22 完成") == "更新于 10:07:22 完成"


def test_apply_user_visibility_keeps_admin_text_and_redacts_normal_user() -> None:
    result = {
        "answer": "路径在 /opt/ab/data 下",
        "model_warning": "",
        "items": [{"title": "A", "reason": "见 10.0.0.2", "summary": "fine"}],
        "resources": [{"url": "magnet:?xt=abc", "reason": "存于 /srv/torrents"}],
    }
    service = AgentService.__new__(AgentService)
    service._apply_user_visibility(result, {"is_admin": True, "permissions": frozenset()})
    assert "/opt/ab/data" in result["answer"]
    service._apply_user_visibility(result, {"is_admin": False, "permissions": frozenset({"agent.use"})})
    assert "/opt/ab/data" not in result["answer"]
    assert "10.0.0.2" not in result["items"][0]["reason"]
    assert "/srv/torrents" not in result["resources"][0]["reason"]
    assert result["resources"][0]["url"] == "magnet:?xt=abc"


def test_run_principal_loads_role_and_permissions() -> None:
    class FakeAuth:
        def __init__(self) -> None:
            self.users = {
                "admin1": {"id": "admin1", "role": "admin"},
                "u1": {"id": "u1", "role": "user", "permissions": ["agent.use"]},
            }

        def user_by_id(self, user_id: str) -> Any:
            return self.users.get(user_id)

        def is_admin(self, user: Any) -> bool:
            return bool(user and user.get("role") == "admin")

        def effective_permissions(self, user: Any) -> list[str]:
            if self.is_admin(user):
                return ["users.manage", "agent.use", "monitor.view"]
            return list(user.get("permissions") or [])

    runtime = runtime_with_jobs(auth=FakeAuth())
    service = AgentService.__new__(AgentService)
    service.runtime = runtime
    admin = service._run_principal("admin1")
    assert admin is not None and admin["is_admin"] is True and "users.manage" in admin["permissions"]
    normal = service._run_principal("u1")
    assert normal is not None and normal["is_admin"] is False and normal["permissions"] == frozenset({"agent.use"})
    assert service._run_principal("ghost") is None
    none_auth = AgentService.__new__(AgentService)
    none_auth.runtime = SimpleNamespace(identity=None)
    assert none_auth._run_principal("u1") is None


# ---- 2026-09-25 安全修复回归 (VULN-022/023/024/025/026) ----


class FakeAuth:
    """Minimal AuthStore stand-in for principal resolution tests."""

    def __init__(self, user: dict[str, Any] | None) -> None:
        self._user = user

    def user_by_id(self, user_id: str) -> dict[str, Any] | None:
        if self._user is None:
            return None
        return self._user

    @staticmethod
    def is_admin(user: dict[str, Any]) -> bool:
        return bool(user.get("is_admin"))

    @staticmethod
    def effective_permissions(user: dict[str, Any]) -> list[str]:
        return list(user.get("permissions") or [])


def test_run_job_fails_closed_when_owner_deleted(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=monitor,
        legacy=FakeLegacy(),
        auth=FakeAuth(None),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    queued = service.enqueue({"id": "owner", "username": "owner"}, "想看轻音少女")

    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert "已删除或停用" in str(run.get("error") or "")
    assert monitor.jobs[queued["job"]["id"]]["status"] == "failed"


def test_run_job_fails_closed_when_owner_disabled(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=FakeMonitor(),
        legacy=FakeLegacy(),
        auth=FakeAuth({"id": "owner", "username": "owner", "enabled": False}),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    queued = service.enqueue({"id": "owner", "username": "owner"}, "想看轻音少女")

    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "failed"
    assert "已删除或停用" in str(run.get("error") or "")


def test_run_job_executes_for_enabled_owner_with_auth(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=ModelMonitor(),
        legacy=FakeLegacy(),
        auth=FakeAuth({"id": "owner", "username": "owner", "enabled": True, "permissions": ["monitor.view"]}),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service, "_intent",
        lambda *_args, **_kwargs: ({"conversation_only": False, "needs_clarification": False}, "fast_plan", ""),
    )
    monkeypatch.setattr(
        service, "_agentic_research",
        lambda *_args, **_kwargs: {"answer": "可以，先看看片库。", "items": [], "retrieval_stats": {"tool_calls": {}}},
    )
    queued = service.enqueue({"id": "owner", "username": "owner"}, "想看轻音少女")

    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"


def test_default_settings_contain_no_hardcoded_webdav_password(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "app-settings.json")
    defaults = store.default_data()
    assert defaults["services"]["quark_webdav_password"] == ""


def test_quark_settings_no_longer_fall_back_to_fixed_password(tmp_path: Path) -> None:
    from ab_monitor.services.quark import QuarkCliService

    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(
            app_settings=SimpleNamespace(private_payload=lambda: {"services": {}})
        ),
        repository=None,
    )
    settings = QuarkCliService(runtime).settings()  # type: ignore[arg-type]
    assert settings.openlist_admin_password == ""
    assert settings.webdav_password == ""


def test_limited_settings_payload_keeps_only_user_facing_keys() -> None:
    full = {
        "ok": True,
        "follow": {"requirements_default": "1080p", "quick_auto_default": True},
        "subtitles": {"font_family": "微软雅黑", "fonts": [{"family": "msyh"}], "opensubtitles_enabled": True},
        "services": {
            "effective_qb_url": "http://127.0.0.1:8080",
            "effective_qb_username": "admin",
            "effective_downloads_host": "/mnt/nas-download/bangumi",
            "ab_config_path": "/opt/ab/config",
        },
        "ai": {"enabled": True, "model": "deepseek-chat"},
    }
    limited = legacy_core.limited_settings_payload(full)

    assert limited["ok"] is True
    assert limited["follow"] == {"requirements_default": "1080p"}
    assert limited["subtitles"]["font_family"] == "微软雅黑"
    assert limited["subtitles"]["fonts"] == [{"family": "msyh"}]
    assert "services" not in limited
    assert "ai" not in limited
    serialized = json.dumps(limited)
    for secret in ("effective_qb_url", "effective_downloads_host", "ab_config_path", "127.0.0.1:8080"):
        assert secret not in serialized


def test_limited_settings_payload_tolerates_missing_sections() -> None:
    limited = legacy_core.limited_settings_payload({"ok": True})
    # auto_refresh_download 是「自动刷新下载」开关键的脱敏视图(默认开),
    # 前端设置页需要它——键随 662fe786 批次进入脱敏白名单, 断言同步。
    assert limited == {
        "ok": True,
        "auto_refresh_download": True,
        "follow": {"requirements_default": None},
        "subtitles": {"font_family": None, "fonts": []},
        # 弹弹play 发送登录态标志随 71defa99 进入脱敏白名单(token 本体不回读)。
        "danmaku": {"user_token_set": False},
    }
