"""Built-in Agent tools for per-user cross-session memory and session recall."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class ManageUserMemoryTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="manage_user_memory",
        description=(
            "管理当前登录用户的个人跨会话长期记忆（按用户严格隔离，不会影响其他用户）。"
            "当用户明确要求「记住我的偏好/追番计划/习惯」「看看你记住了什么」或「忘掉之前记住的某条内容」时调用。"
            "action=list 列出全部记忆；action=save 保存或更新一条长期记忆；action=delete 按 memory_id 或 query 删除记忆。"
            "禁止存储密码、密钥、服务器路径、内网 IP 等敏感信息。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "save", "delete"], "description": "操作类型"},
                "category": {
                    "type": "string",
                    "enum": ["preference", "taste", "goal", "fact", "context"],
                    "description": "save 时的分类：preference(观看偏好)、taste(作品口味)、goal(追番计划)、fact(个人约定)、context(跨会话结论)",
                },
                "content": {"type": "string", "description": "save 时要记住的精炼内容（≤180字）"},
                "memory_id": {"type": "string", "description": "delete 时要删除的精确记忆 ID（如 mem_1a2b3c4d）"},
                "query": {"type": "string", "description": "delete 时按关键词匹配删除"},
            },
            "required": ["action"],
        },
        risk="low",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        owner_id = str(context.user_id or "").strip()
        if not owner_id:
            return {"ok": False, "error": "当前为系统匿名会话，无法访问个人记忆"}
        store = getattr(getattr(context, "service", None), "user_memory", None)
        if store is None:
            return {"ok": False, "error": "用户记忆服务暂不可用"}
        action = str(arguments.get("action") or "").strip().lower()
        if action == "list":
            entries = store.list_memories(owner_id)
            return {"ok": True, "entries": entries, "total": len(entries)}
        if action == "save":
            content = self.clean_text(arguments.get("content"), 180)
            if len(content) < 4:
                return {"ok": False, "error": "记忆内容过短，请给出明确偏好或约定", "correction_hint": True}
            category = str(arguments.get("category") or "preference")
            saved = store.save_memory(
                owner_id,
                content,
                category=category,
                source_thread_id=str(context.thread_id or ""),
            )
            if saved is None:
                return {"ok": False, "error": "记忆未保存，请检查内容是否有效或置顶数量是否已达上限"}
            return {"ok": True, "entry": saved, "message": f"已记住：{saved['content']}"}
        if action == "delete":
            memory_id = self.clean_text(arguments.get("memory_id"), 64)
            query = self.clean_text(arguments.get("query"), 120)
            if not memory_id and not query:
                return {"ok": False, "error": "删除记忆需提供 memory_id 或 query", "correction_hint": True}
            removed = store.delete_memory(owner_id, memory_id=memory_id, query=query)
            return {"ok": True, "removed": removed, "message": f"已移除 {removed} 条相关记忆" if removed else "未找到匹配的记忆条目"}
        return {"ok": False, "error": "不支持的操作类型，仅允许 list/save/delete", "correction_hint": True}


@dataclass(slots=True)
class SearchUserSessionsTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_user_sessions",
        description=(
            "检索当前登录用户在其他历史会话中的对话记录（按用户严格隔离，不跨用户）。"
            "除用户提到「上次聊过的/之前推荐的/昨天找的」外，在推荐、续聊或排查同类问题需要参考历史上下文时也可主动调用。"
            "query 留空返回最近的其他会话摘要，填写关键词则按相关度返回匹配片段。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要回溯的关键词或作品名（可选）"},
                "limit": {"type": "integer", "description": "返回条数 1-8，默认 5"},
            },
        },
        risk="low",
        effect="read",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        owner_id = str(context.user_id or "").strip()
        if not owner_id:
            return {"ok": False, "error": "当前为系统匿名会话，无法检索个人历史会话"}
        store = getattr(getattr(context, "service", None), "user_memory", None)
        if store is None:
            return {"ok": False, "error": "跨会话检索服务暂不可用"}
        query = self.clean_text(arguments.get("query"), 160)
        raw_limit = arguments.get("limit", 5)
        limit = max(1, min(int(raw_limit), 8)) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 5
        sessions = store.search_sessions(
            owner_id,
            query=query,
            exclude_thread_id=str(context.thread_id or ""),
            limit=limit,
        )
        return {"ok": True, "sessions": sessions, "total": len(sessions)}
