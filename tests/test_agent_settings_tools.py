"""Settings/invite agent tools: permission parity with the requesting account.

覆盖四条边界: 注册表层面的权限隐藏与硬门禁、读路径密钥脱敏、写路径复用
update_from_payload 真实校验链、邀请码管理与缺集补全 scope 的写拦截。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from ab_monitor.agents.contracts import AgentToolContext, AgentToolRegistry
from ab_monitor.agents.settings_tools import (
    GetSystemSettingsTool,
    ManageInviteCodesTool,
    UpdateSystemSettingsTool,
)
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.repositories.state import StateRepository


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _context(runtime: Any, *, permissions: frozenset[str] | None, is_admin: bool = False) -> AgentToolContext:
    return AgentToolContext(
        runtime=runtime,
        seen={},
        user_id="user-1" if permissions is not None else "",
        permissions=permissions,
        is_admin=is_admin,
    )


def _registry() -> AgentToolRegistry:
    from ab_monitor.agents.builtin_tools import build_builtin_tool_registry

    return build_builtin_tool_registry(clean_text=_clean, normalized=lambda value: str(value or "").lower())


def _store(tmp_path: Any, **overrides: Any) -> AppSettingsStore:
    store = AppSettingsStore(tmp_path / "app-settings.json")
    if overrides:
        store.update_from_payload(overrides)
    return store


def _runtime(tmp_path: Any) -> Any:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = AppSettingsStore(tmp_path / "app-settings.json")
    from ab_monitor.capabilities.configuration import AgentSettingsCapabilities

    return SimpleNamespace(
        repository=repository,
        settings_admin=AgentSettingsCapabilities(store.public_payload, store.update_from_payload),
        _store=store,
    )


def test_settings_tools_hidden_and_hard_gated_without_permissions(tmp_path: Any) -> None:
    registry = _registry()
    user_permissions = frozenset({"agent.use", "monitor.view"})

    names = {spec["function"]["name"] for spec in registry.definitions_for(user_permissions, False)}
    assert "get_system_settings" not in names
    assert "update_system_settings" not in names
    assert "manage_invite_codes" not in names

    admin_names = {spec["function"]["name"] for spec in registry.definitions_for(frozenset({"agent.use"}), True)}
    assert {"get_system_settings", "update_system_settings", "manage_invite_codes"} <= admin_names

    holder_names = {
        spec["function"]["name"]
        for spec in registry.definitions_for(frozenset({"agent.use", "settings.manage", "users.manage"}), False)
    }
    assert {"get_system_settings", "update_system_settings", "manage_invite_codes"} <= holder_names

    # 硬门禁: 无权限账户即使伪造调用也被注册表拒绝。
    runtime = _runtime(tmp_path)
    denied = registry.execute(
        "update_system_settings",
        {"section": "ai", "patch": {"enabled": True}},
        _context(runtime, permissions=user_permissions),
    )
    assert denied["ok"] is False
    assert "权限不足" in str(denied["error"])
    assert denied["permission_required"] == "settings.manage"


def test_get_system_settings_returns_redacted_view(tmp_path: Any) -> None:
    runtime = _runtime(tmp_path)
    store = runtime._store
    store.update_from_payload({"ai": {"api_key": "sk-super-secret", "enabled": True}})

    tool = GetSystemSettingsTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "settings.manage"}))

    result = tool.execute({"section": "ai"}, context)
    assert result["ok"] is True
    serialized = json.dumps(result, ensure_ascii=False)
    assert "sk-super-secret" not in serialized
    assert result["settings"]["api_key_set"] is True
    assert "api_key" not in result["settings"]

    overview = tool.execute({}, context)
    assert overview["ok"] is True
    assert set(overview["settings"]) >= {"ai", "services", "metadata"}
    # 明文密钥键被剥掉, 只剩 *_set 布尔掩码。
    services_view = overview["settings"]["services"]
    assert "qb_password" not in services_view
    assert services_view["qb_password_set"] is False

    bad = tool.execute({"section": "nope"}, context)
    assert bad["ok"] is False and bad.get("correction_hint") is True

    missing = tool.execute({}, _context(SimpleNamespace(repository=runtime.repository, settings_admin=None), permissions=frozenset({"settings.manage"})))
    assert missing["ok"] is False


def test_update_system_settings_uses_real_validation_chain(tmp_path: Any) -> None:
    runtime = _runtime(tmp_path)
    tool = UpdateSystemSettingsTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "settings.manage"}))

    # 正常写入: 走真实 update_from_payload 校验并持久化。
    result = tool.execute(
        {"section": "follow", "patch": {"quick_auto_default": False}},
        context,
    )
    assert result["ok"] is True
    assert "quick_auto_default" in result["message"]
    assert runtime._store.data["follow"]["quick_auto_default"] is False

    # 非法值: 真实校验链抛 ValueError, 工具转 correction_hint。
    invalid = tool.execute(
        {"section": "ai", "patch": {"agent_file_approval_mode": "bypass"}},
        context,
    )
    assert invalid["ok"] is False
    assert invalid.get("correction_hint") is True

    # 只读掩码键直接拒绝, 不落盘。
    masked = tool.execute({"section": "services", "patch": {"qb_password_set": True}}, context)
    assert masked["ok"] is False
    assert "只读" in str(masked["error"])

    # 密钥写入生效且回读只有 *_set; changed 报告键名而非明文。
    secret = tool.execute({"section": "ai", "patch": {"api_key": "sk-new-key-42"}}, context)
    assert secret["ok"] is True
    assert "sk-new-key-42" not in json.dumps(secret, ensure_ascii=False)
    assert "api_key" in secret["message"] or "api_key" in secret["settings"]

    # 未知键进入 ignored 提示且不生效。
    unknown = tool.execute({"section": "ai", "patch": {"not_a_real_key": 1}}, context)
    assert unknown["ok"] is True
    assert "not_a_real_key" in unknown["message"]
    assert "not_a_real_key" not in runtime._store.data["ai"]

    # 空 patch / 未知分组 / 超大 patch 拒绝。
    assert tool.execute({"section": "ai", "patch": {}}, context)["ok"] is False
    assert tool.execute({"section": "push", "patch": {"a": 1}}, context)["ok"] is False
    huge = tool.execute({"section": "ai", "patch": {"model": "x" * 9000}}, context)
    assert huge["ok"] is False and "拆分" in str(huge["error"])


def test_manage_invite_codes_list_create_delete(tmp_path: Any) -> None:
    runtime = _runtime(tmp_path)
    repository: StateRepository = runtime.repository
    tool = ManageInviteCodesTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "users.manage"}))

    assert tool.execute({"action": "list"}, context)["total"] == 0

    created = tool.execute(
        {"action": "create", "name": "朋友邀请", "permissions": ["monitor.view", "agent.use"], "max_uses": 3, "expires_days": 30},
        context,
    )
    assert created["ok"] is True
    code = created["invite"]["code"]
    assert len(code) == 14 and code.count("-") == 2
    rows = repository.list_invites()
    assert len(rows) == 1
    assert rows[0]["permissions"] == ["monitor.view", "agent.use"]
    assert rows[0]["created_by"] == "user-1"

    # 自定义号码 + 撞号拒绝 + 未知权限拒绝。
    custom = tool.execute({"action": "create", "code": "TEST-CODE-1234"}, context)
    assert custom["ok"] is True and custom["invite"]["code"] == "TEST-CODE-1234"
    dup = tool.execute({"action": "create", "code": "test-code-1234"}, context)
    assert dup["ok"] is False and "已被使用" in str(dup["error"])
    bad_perm = tool.execute({"action": "create", "permissions": ["not.a.permission"]}, context)
    assert bad_perm["ok"] is False and "未知权限" in str(bad_perm["error"])
    bad_format = tool.execute({"action": "create", "code": "AB"}, context)
    assert bad_format["ok"] is False

    listing = tool.execute({"action": "list"}, context)
    assert listing["total"] == 2
    invite_id = next(row["id"] for row in listing["invites"] if row["code"] == code)

    removed = tool.execute({"action": "delete", "invite_id": invite_id}, context)
    assert removed["ok"] is True
    assert repository.list_invites()[0]["code"] == "TEST-CODE-1234"

    gone = tool.execute({"action": "delete", "invite_id": 99999}, context)
    assert gone["ok"] is False

    # 缺集补全 scope 拦截: 设置/邀请码写工具不允许出现在补全任务里。
    from ab_monitor.agents.run_scope import BACKFILL_MUTATING_TOOLS, scope_denial

    assert "update_system_settings" in BACKFILL_MUTATING_TOOLS
    assert "manage_invite_codes" in BACKFILL_MUTATING_TOOLS
    denial = scope_denial("update_system_settings", {}, {"backfill": True, "backfill_title": "天降之物", "backfill_episode": 1})
    assert denial and "不允许调用" in denial


def test_update_my_preferences_extended_personal_keys(tmp_path: Any) -> None:
    from ab_monitor.agents.builtin_tools import UpdateMyPreferencesTool

    runtime = _runtime(tmp_path)
    tool = UpdateMyPreferencesTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use"}))

    result = tool.execute(
        {
            "library_sort": "rating",
            "library_minimal_cards": True,
            "ui_language": "ja",
            "ui_font_scale": 1.2,
        },
        context,
    )
    assert result["ok"] is True
    saved = runtime.repository.patch_preferences("user-1", {})
    assert saved["library_sort"] == "rating"
    assert saved["library_minimal_cards"] is True
    assert saved["ui_language"] == "ja"
    assert saved["ui_font_scale"] == 1.2

    out_of_range = tool.execute({"ui_font_scale": 2.0}, context)
    assert out_of_range["ok"] is False
    bad_language = tool.execute({"ui_language": "klingon"}, context)
    assert bad_language["ok"] is False


def test_update_system_settings_blocks_self_amplifying_keys(tmp_path: Any) -> None:
    """P2 修复: 审批模式自放大键不允许通过对话修改(Web 照常可改)。"""
    runtime = _runtime(tmp_path)
    tool = UpdateSystemSettingsTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "settings.manage"}))

    blocked = tool.execute(
        {"section": "ai", "patch": {"agent_file_approval_mode": "ai"}},
        context,
    )
    assert blocked["ok"] is False
    assert "不允许通过对话修改" in str(blocked["error"])
    assert blocked.get("correction_hint") is True

    blocked2 = tool.execute(
        {"section": "ai", "patch": {"agent_download_delete_approval_mode": "ai"}},
        context,
    )
    assert blocked2["ok"] is False

    # 其他 ai 键不受影响
    ok = tool.execute({"section": "ai", "patch": {"episode_mapping_enabled": False}}, context)
    assert ok["ok"] is True


def test_update_system_settings_reports_masked_secret_as_accepted(tmp_path: Any) -> None:
    """P2-1 修复: 替换已存在的密钥不再误报「未生效」, 如实回报「已受理(不回显)」。"""
    runtime = _runtime(tmp_path)
    store = runtime._store
    store.update_from_payload({"ai": {"api_key": "sk-old-key"}})
    tool = UpdateSystemSettingsTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "settings.manage"}))

    result = tool.execute({"section": "ai", "patch": {"api_key": "sk-new-key"}}, context)
    assert result["ok"] is True
    assert "已受理" in result["message"]
    assert "未生效" not in result["message"]
    assert "sk-new-key" not in json.dumps(result, ensure_ascii=False)
    assert store.data["ai"]["api_key"] == "sk-new-key"


def test_manage_invite_codes_writes_audit_trail(tmp_path: Any) -> None:
    """P3 修复: 对话通道的邀请码 create/delete 与 Web 端点同形落审计。"""
    runtime = _runtime(tmp_path)
    repository: StateRepository = runtime.repository
    tool = ManageInviteCodesTool(_clean)
    context = _context(runtime, permissions=frozenset({"agent.use", "users.manage"}))

    created = tool.execute({"action": "create", "name": "审计样例"}, context)
    assert created["ok"] is True
    listing = tool.execute({"action": "list"}, context)
    invite_id = listing["invites"][0]["id"]
    removed = tool.execute({"action": "delete", "invite_id": invite_id}, context)
    assert removed["ok"] is True

    events = repository.audit_events(limit=20)
    actions = [event.get("action") for event in events]
    assert "invite.create" in actions
    assert "invite.delete" in actions
    create_event = next(event for event in events if event.get("action") == "invite.create")
    assert (create_event.get("details") or {}).get("via") == "agent"


def test_scope_denial_blocks_settings_read_and_mcp_in_backfill(tmp_path: Any) -> None:
    """P3 修复: 补全 run 禁读系统设置、禁一切 mcp__* 工具。"""
    from ab_monitor.agents.run_scope import scope_denial

    scope = {"backfill": True, "backfill_title": "天降之物", "backfill_episode": 1}
    read_denial = scope_denial("get_system_settings", {}, scope)
    assert read_denial and "不允许读取系统设置" in read_denial

    mcp_denial = scope_denial("mcp__demo__deletefile", {}, scope)
    assert mcp_denial and "外部 MCP 工具" in mcp_denial

    # 非补全 run 不受影响
    assert scope_denial("get_system_settings", {}, {}) == ""
