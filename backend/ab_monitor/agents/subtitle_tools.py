"""Agent-callable AI subtitle translation with persistent background progress."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class StartSubtitleTranslationTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="start_subtitle_translation",
        description=(
            "为本地片库中的作品生成 AI 字幕（后台任务）。传 bangumi_id（本地片库条目 ID，不是 Bangumi subject ID）；"
            "省略 episode 表示翻译该作品全部本地可播正片，指定 episode 则只翻译这一集。"
            "任务提交后立即返回 job_id，聊天会显示独立进度条，你可以在等待期间继续与用户对话；"
            "全部结束后小寻会在同一会话说明结果。整部/多集可能产生 ASR 与翻译费用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "bangumi_id": {"type": "integer", "description": "本地片库条目 ID；可先用 search_local_library 或 lookup_work 获取"},
                "episode": {"type": ["number", "null"], "description": "集数；省略或 null=全部本地可播正片"},
                "episode_kind": {"type": "string", "enum": ["tv", "sp"], "description": "单集类型，默认 tv；全集只含正片"},
                "file": {"type": "integer", "description": "视频文件序号（从 0 开始），默认 0"},
                "track_index": {"type": ["integer", "null"], "description": "音轨序号；多音轨且无法自动判断时由用户指定"},
                "mode": {"type": "string", "enum": ["auto", "retranslate", "full"], "description": "auto=复用缓存，retranslate=只重翻，full=完整重做"},
            },
            "required": ["bangumi_id"],
        },
        required_permission="subtitle.ai_generate",
        risk="medium",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        try:
            bangumi_id = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bangumi_id 必须是本地片库条目 ID", "correction_hint": True}
        if bangumi_id <= 0:
            return {"ok": False, "error": "缺少有效的 bangumi_id", "correction_hint": True}
        raw_episode = arguments.get("episode")
        episode = None
        if raw_episode is not None:
            try:
                episode = float(raw_episode)
            except (TypeError, ValueError):
                return {"ok": False, "error": "episode 必须是数字", "correction_hint": True}
            if episode <= 0:
                return {"ok": False, "error": "episode 必须大于 0", "correction_hint": True}
        try:
            file_index = int(arguments.get("file") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "file 必须是非负整数", "correction_hint": True}
        if file_index < 0:
            return {"ok": False, "error": "file 必须是非负整数", "correction_hint": True}
        episode_kind = str(arguments.get("episode_kind") or "tv")
        if episode_kind not in {"tv", "sp"}:
            return {"ok": False, "error": "episode_kind 只支持 tv 或 sp", "correction_hint": True}
        mode = str(arguments.get("mode") or "auto")
        if mode not in {"auto", "retranslate", "full"}:
            mode = "auto"
        track_index = arguments.get("track_index")
        if track_index is not None:
            try:
                track_index = int(track_index)
            except (TypeError, ValueError):
                return {"ok": False, "error": "track_index 必须是整数", "correction_hint": True}
        service = getattr(context, "service", None)
        request = getattr(service, "request_subtitle_translation", None)
        if not callable(request):
            return {"ok": False, "error": "AI 字幕服务不可用"}
        result = request(context, {
            "bangumi_id": bangumi_id,
            "episode": episode,
            "episode_kind": episode_kind,
            "file": file_index,
            "track_index": track_index,
            "mode": mode,
        })
        return result if isinstance(result, dict) else {"ok": False, "error": "AI 字幕服务返回格式异常"}
