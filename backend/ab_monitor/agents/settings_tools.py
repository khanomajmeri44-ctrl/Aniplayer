"""Built-in Agent tools for system settings and invite-code management.

权限与用户保持一致: 三个工具分别映射既有业务权限键(设置=``settings.manage``,
邀请码=``users.manage``), 模型可见性与执行硬门禁都由 ``AgentToolRegistry``
按请求账户过滤——没有该权限的用户在 Web 设置页里做不到的事, 小寻同样做
不到。读写全部复用管理端同一条链(脱敏公开视图 / update_from_payload 校验),
不另开旁路。
"""
from __future__ import annotations

import contextlib
import json
import secrets as _secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..identity.policy import ALL_PERMISSIONS
from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]

# update_from_payload 支持的设置分组(与 configuration/service.py 白名单一致;
# push 走独立端点 merge_push_config 语义, 不在此开放)。
SETTINGS_SECTIONS = ("ai", "follow", "subtitles", "aisubs", "hardsub", "danmaku", "services", "metadata")
# 单次补丁的序列化上限, 与 POST /api/settings 的 8KiB 请求体上限同量级。
_MAX_PATCH_CHARS = 8_000
_MAX_SECTION_VIEW_CHARS = 16_000
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _settings_capability(context: AgentToolContext) -> Any:
    return getattr(context.runtime, "settings_admin", None)


def _trim_json(value: Any, limit: int) -> Any:
    """Return the value if it serializes within ``limit`` chars, else a notice."""
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return {"truncated": "内容无法序列化"}
    if len(text) <= limit:
        return value
    return {"truncated": f"内容超过 {limit} 字符, 请用 section 参数查看具体分组"}


@dataclass(slots=True)
class GetSystemSettingsTool:
    """Read the redacted system settings view (same payload as the admin settings page).

    读路径与管理端 GET /api/settings 完全一致: public_payload() 已把所有
    密钥替换为 ``*_set`` 布尔, 模型永远拿不到明文凭据, 也就不会把密钥带进
    会话历史。``settings.manage`` 之外的账户在注册表层面看不到本工具。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="get_system_settings",
        description=(
            "读取系统设置当前值（需要系统设置权限）。返回脱敏视图：API Key/密码等密钥只显示"
            "是否已设置（*_set），永不回显明文。section 留空返回全部分组的概览，"
            "指定 section（ai/follow/subtitles/aisubs/hardsub/danmaku/services/metadata）返回该组完整键值。"
            "用户问「现在用的什么模型」「下载路径是什么」「AI字幕开了没」等设置现状时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": list(SETTINGS_SECTIONS),
                    "description": "只看某个设置分组（可选）",
                },
            },
        },
        required_permission="settings.manage",
        risk="low",
        effect="read",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        capability = _settings_capability(context)
        if capability is None:
            return {"ok": False, "error": "设置服务暂不可用"}
        try:
            view = capability.app_settings()
        except Exception as exc:
            return {"ok": False, "error": f"读取设置失败: {type(exc).__name__}"}
        if not isinstance(view, dict):
            return {"ok": False, "error": "设置视图格式异常"}
        section = str(arguments.get("section") or "").strip()
        if section:
            if section not in SETTINGS_SECTIONS:
                return {
                    "ok": False,
                    "error": "未知的设置分组，仅允许：" + "、".join(SETTINGS_SECTIONS),
                    "correction_hint": True,
                }
            value = view.get(section)
            if not isinstance(value, dict):
                return {"ok": False, "error": f"设置分组 {section} 暂无数据"}
            return {"ok": True, "section": section, "settings": _trim_json(value, _MAX_SECTION_VIEW_CHARS)}
        overview = {
            key: value for key, value in view.items()
            if key in SETTINGS_SECTIONS and isinstance(value, dict)
        }
        return {"ok": True, "settings": _trim_json(overview, _MAX_SECTION_VIEW_CHARS)}


@dataclass(slots=True)
class UpdateSystemSettingsTool:
    """Patch one settings section through the same validated write path as the admin UI.

    与 POST /api/settings 同链路: update_from_payload 做字段级白名单与校验
    (未知键静默忽略、非法值抛 ValueError), 写入经线程锁与存储事务, 写后
    返回脱敏后的该分组视图供模型核对。写动作前置自动安全审查(risk=high),
    审查器不可用时 fail-closed 拒绝——宁可不改, 不可错改。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="update_system_settings",
        description=(
            "修改系统设置（需要系统设置权限；高危操作，执行前会经过自动安全审查）。"
            "section 选一个设置分组，patch 只列要改的键值对（未列出的键保持不变）。"
            "常用示例：ai 组改模型/接口地址/api_key（clear_api_key=true 清除密钥）、"
            "services 组改 qB 地址/下载路径/邮件 SMTP、aisubs 组改语音识别参数、"
            "subtitles 组改字幕源与字体。密钥只写不读：可以设置新值，但读取时只显示 *_set。"
            "修改前先用 get_system_settings 确认当前值；每次只改用户明确同意的键。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": list(SETTINGS_SECTIONS),
                    "description": "要修改的设置分组",
                },
                "patch": {
                    "type": "object",
                    "description": "要修改的键值对（只列要改的键）。密钥键名与设置页一致，"
                    "如 ai.api_key、services.qb_url、services.email_smtp_host；清除密钥用 clear_api_key=true 类指令键",
                    "additionalProperties": True,
                },
            },
            "required": ["section", "patch"],
        },
        required_permission="settings.manage",
        risk="high",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        capability = _settings_capability(context)
        if capability is None:
            return {"ok": False, "error": "设置服务暂不可用"}
        section = str(arguments.get("section") or "").strip()
        if section not in SETTINGS_SECTIONS:
            return {
                "ok": False,
                "error": "未知的设置分组，仅允许：" + "、".join(SETTINGS_SECTIONS),
                "correction_hint": True,
            }
        patch = arguments.get("patch")
        if not isinstance(patch, dict) or not patch:
            return {"ok": False, "error": "patch 必须是要修改的键值对对象", "correction_hint": True}
        masked_keys = sorted(key for key in patch if str(key).endswith("_set"))
        if masked_keys:
            return {
                "ok": False,
                "error": f"{'、'.join(masked_keys)} 是只读的“已设置”标志，不能作为修改目标；请直接写对应密钥键名",
                "correction_hint": True,
            }
        # 自我放大键黑名单: 这两个键把「小寻删除文件/删下载任务」的审批人从人
        # 换成 AI——允许对话修改等于让 agent 自我拆除对自己的安全闸门, 且风险
        # 审查器与主模型同源兜不住这类自指请求。Web 设置页照常可改(管理员能
        # 力不变), 仅对话通道确定性拒绝。
        if section == "ai":
            self_amplifying = sorted(
                key for key in patch
                if str(key) in {"agent_file_approval_mode", "agent_download_delete_approval_mode"}
            )
            if self_amplifying:
                return {
                    "ok": False,
                    "error": (
                        f"{'、'.join(self_amplifying)} 是小寻自身操作的审批策略，"
                        "不允许通过对话修改（避免 agent 自我放宽审批）；请在 Web 设置页手动调整"
                    ),
                    "correction_hint": True,
                }
        try:
            serialized = json.dumps(patch, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": f"patch 无法序列化: {type(exc).__name__}", "correction_hint": True}
        if len(serialized) > _MAX_PATCH_CHARS:
            return {"ok": False, "error": f"patch 过大（{_MAX_PATCH_CHARS} 字符上限），请拆分多次修改", "correction_hint": True}
        try:
            before_view = capability.app_settings()
        except Exception:
            before_view = {}
        before_section = before_view.get(section) if isinstance(before_view.get(section), dict) else {}
        try:
            result = capability.update_app_settings({section: patch})
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "correction_hint": True}
        except Exception as exc:
            return {"ok": False, "error": f"设置保存失败: {type(exc).__name__}"}
        after_section = result.get(section) if isinstance(result, dict) else None
        if not isinstance(after_section, dict):
            after_section = {}
        changed: list[str] = []
        accepted_masked: list[str] = []
        ignored: list[str] = []
        for key in sorted(str(item) for item in patch):
            if key.startswith("clear_"):
                changed.append(key)
                continue
            if key in after_section:
                after_value = after_section.get(key)
                before_value = before_section.get(key)
                if after_value != before_value or key not in before_section:
                    changed.append(key)
                else:
                    ignored.append(key)
                continue
            set_flag = f"{key}_set"
            if set_flag in after_section:
                # 密钥类键: 值被 public_payload 弹出只回 *_set 布尔。替换已存在
                # 的密钥前后 _set 同为 True, 无法差分——写入受理即如实回报
                # 「已受理(不回显)」, 不能凭视图差分误报「未生效」。
                if after_section.get(set_flag):
                    accepted_masked.append(key)
                else:
                    ignored.append(key)
                continue
            ignored.append(key)
        parts: list[str] = []
        if changed:
            parts.append(f"已更新 {section}: " + "、".join(changed))
        if accepted_masked:
            parts.append("已受理（密钥值不回显）：" + "、".join(accepted_masked))
        if not parts:
            parts.append(f"{section} 无实际变化")
        message = "；".join(parts)
        if ignored:
            message += f"；未生效（设置项不存在或值未变化）：{'、'.join(ignored)}"
        if changed or accepted_masked:
            with contextlib.suppress(Exception):
                context.runtime.repository.record_audit(
                    str(context.run_id or ""),
                    str(context.user_id or ""),
                    "settings.update",
                    section,
                    {"via": "agent", "changed": changed, "masked_keys": accepted_masked},
                )
        return {
            "ok": True,
            "message": message,
            "section": section,
            "settings": _trim_json(after_section, _MAX_SECTION_VIEW_CHARS),
        }


@dataclass(slots=True)
class ManageInviteCodesTool:
    """Manage invite codes with the same ``users.manage`` gate as the invite admin page.

    与 /api/v1/invites 管理端点同权限(users.manage)、同仓库方法: list 只读
    返回现有码(含 code 本体——邀请码本来就是给管理员分发的明文), create 走
    create_invite 并复用与主端点一致的 3x4 字符码格式, delete 按 id 删除。
    高危审查兜底与台账记录由 effect=mutate + risk=high 组合自动生效。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="manage_invite_codes",
        description=(
            "管理注册邀请码（需要用户管理权限；高危操作，执行前会经过自动安全审查）。"
            "action=list 列出全部邀请码（含使用情况）；action=create 生成新邀请码"
            "（可指定自定义号码、名称、权限列表、最大使用次数与有效天数）；"
            "action=delete 按 invite_id 删除邀请码。用户说「给我生成一个邀请码」「看看现在的邀请码」时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create", "delete"], "description": "操作类型"},
                "name": {"type": "string", "description": "create 时的邀请码名称（可选）"},
                "code": {
                    "type": "string",
                    "description": "create 时的自定义号码（可选，如 XXXX-XXXX-XXXX）；留空自动生成",
                },
                "permissions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "create 时注册后获得的权限 id 列表（如 monitor.view、agent.use）；留空=基础权限",
                },
                "max_uses": {"type": "integer", "description": "create 时的最大使用次数，默认 1"},
                "expires_days": {"type": "integer", "description": "create 时的有效天数，默认 7，0=永久"},
                "daily_traffic_limit_gb": {"type": "number", "description": "create 时的每日流量上限 GB，0=不限"},
                "invite_id": {"type": "integer", "description": "delete 时的邀请码 id"},
            },
            "required": ["action"],
        },
        required_permission="users.manage",
        risk="high",
        effect="mutate",
    )

    _MAX_EXPIRES_DAYS = 9999

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        repository = context.runtime.repository
        action = str(arguments.get("action") or "").strip().lower()
        if action == "list":
            rows = repository.list_invites()
            trimmed = [
                {
                    "id": row.get("id"),
                    "code": row.get("code"),
                    "name": row.get("name"),
                    "permissions": row.get("permissions") or [],
                    "max_uses": row.get("max_uses"),
                    "used_count": row.get("used_count"),
                    "expired": row.get("expired"),
                    "disabled": row.get("disabled"),
                    "daily_traffic_limit_gb": row.get("daily_traffic_limit_gb"),
                }
                for row in rows[:100]
            ]
            return {"ok": True, "invites": trimmed, "total": len(rows)}
        if action == "create":
            return self._create(arguments, context, repository)
        if action == "delete":
            raw_id = arguments.get("invite_id")
            try:
                invite_id = int(raw_id or 0)
            except (TypeError, ValueError):
                return {"ok": False, "error": "删除邀请码需要提供有效的 invite_id（可先用 action=list 查询）", "correction_hint": True}
            if invite_id <= 0:
                return {"ok": False, "error": "invite_id 无效", "correction_hint": True}
            removed = bool(repository.delete_invite(invite_id))
            if not removed:
                return {"ok": False, "error": f"邀请码 {invite_id} 不存在或已删除", "correction_hint": True}
            with contextlib.suppress(Exception):
                repository.record_audit(
                    str(context.run_id or ""), str(context.user_id or ""), "invite.delete", str(invite_id), {"via": "agent"}
                )
            return {"ok": True, "message": f"已删除邀请码 #{invite_id}"}
        return {"ok": False, "error": "不支持的操作类型，仅允许 list/create/delete", "correction_hint": True}

    def _create(
        self, arguments: Mapping[str, Any], context: AgentToolContext, repository: Any
    ) -> dict[str, Any]:
        # 参数边界与 POST /api/v1/invites 的 InviteCreate schema 严格同构。
        name = self.clean_text(arguments.get("name"), 40)
        raw_permissions = arguments.get("permissions")
        permissions: list[str] = []
        if isinstance(raw_permissions, list):
            for item in raw_permissions[:64]:
                permission_id = str(item or "").strip()
                if permission_id:
                    permissions.append(permission_id)
        unknown = [item for item in permissions if item not in ALL_PERMISSIONS]
        if unknown:
            return {
                "ok": False,
                "error": f"未知权限 id：{'、'.join(unknown)}；有效权限见权限树（如 monitor.view、agent.use）",
                "correction_hint": True,
            }
        max_uses = arguments.get("max_uses", 1)
        try:
            max_uses = max(0, min(int(max_uses), 1000))
        except (TypeError, ValueError):
            return {"ok": False, "error": "max_uses 必须是 0-1000 的整数", "correction_hint": True}
        expires_days = arguments.get("expires_days", 7)
        try:
            expires_days = int(expires_days)
        except (TypeError, ValueError):
            return {"ok": False, "error": "expires_days 必须是整数天数", "correction_hint": True}
        if not 0 <= expires_days <= self._MAX_EXPIRES_DAYS:
            return {"ok": False, "error": f"expires_days 需在 0-{self._MAX_EXPIRES_DAYS} 之间（0=永久）", "correction_hint": True}
        try:
            daily_limit = float(arguments.get("daily_traffic_limit_gb") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "daily_traffic_limit_gb 必须是数字", "correction_hint": True}
        if daily_limit < 0 or daily_limit > 10000:
            return {"ok": False, "error": "daily_traffic_limit_gb 需在 0-10000 之间", "correction_hint": True}
        code = self.clean_text(arguments.get("code"), 24).upper()
        if code:
            import re

            if not re.fullmatch(r"[A-Z0-9]{3,8}(?:-[A-Z0-9]{3,8}){0,3}", code):
                return {
                    "ok": False,
                    "error": "自定义号码格式无效：3-8 位字母数字为一组，可用 - 连接 1-4 组",
                    "correction_hint": True,
                }
            if repository.invite_code_exists(code):
                return {"ok": False, "error": f"邀请码 {code} 已被使用，请换一个号码", "correction_hint": True}
        else:
            code = "-".join(
                "".join(_secrets.choice(_INVITE_ALPHABET) for _ in range(4)) for _ in range(3)
            )
            if repository.invite_code_exists(code):
                return {"ok": False, "error": "自动生成号码撞号，请重试", "correction_hint": True}
        expires_at = None
        if expires_days > 0:
            import time as _time

            expires_at = _time.time() + expires_days * 86400
        created = repository.create_invite({
            "code": code,
            "name": name,
            "created_by": str(context.user_id or ""),
            "permissions": permissions,
            "daily_traffic_limit_gb": daily_limit,
            "max_uses": max_uses,
            "expires_at": expires_at,
        })
        # 与 POST /api/v1/invites 同形审计: 对话通道的管理动作同样留痕可查。
        with contextlib.suppress(Exception):
            repository.record_audit(
                str(context.run_id or ""), str(context.user_id or ""), "invite.create", "invite",
                {"invite_id": created["id"], "via": "agent", "max_uses": max_uses, "expires_days": expires_days},
            )
        permission_label = "、".join(permissions) if permissions else "基础权限"
        expiry_label = f"{expires_days} 天后过期" if expires_days > 0 else "永久有效"
        return {
            "ok": True,
            "invite": {**created, "permissions": permissions, "name": name},
            "message": f"已创建邀请码 {code}（{permission_label}，可用 {max_uses} 次，{expiry_label}）",
        }
