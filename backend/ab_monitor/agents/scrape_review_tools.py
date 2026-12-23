"""Agent access to media-library scrape reviews."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..rules.review_titles import scrape_review_display_title
from ..services.scrape_review_dispatch import SCRAPE_REVIEW_AGENT_WINDOW, prioritize_unattempted
from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class ListScrapeReviewsTool:
    """List pending scrape-review items so the Agent can adjudicate them."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="list_scrape_reviews",
        description="列出媒体库待确认的刮削项（匹配置信度不足的）：每项带候选列表（provider/标题/年份/置信度/AI 说明）与画面识别说明。用于「处理刮削确认/这些确认卡是什么」类请求；先看清单再用 resolve_scrape_review 逐个处理。",
        parameters={
            "type": "object",
            "properties": {"item_id": {"type": "integer", "description": "可选，只查看指定的待确认条目"}},
        },
        required_permission="media.manage",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        library = getattr(context.runtime, "media_library", None)
        if library is None:
            return {"ok": False, "error": "媒体库服务不可用"}
        try:
            reviews = library.repository.list_reviews()
        except Exception as exc:
            return {"ok": False, "error": f"待确认清单读取失败: {type(exc).__name__}"}
        rows: list[dict[str, Any]] = []
        item_filter = arguments.get("item_id")
        run = context.scrape_review
        groups = [
            group for group in reviews
            if (run is None or group["item"]["id"] in run.item_ids)
            and (item_filter is None or group["item"]["id"] == item_filter)
        ]
        window = groups[:SCRAPE_REVIEW_AGENT_WINDOW] if run is not None else prioritize_unattempted(context.runtime, groups)
        for group in window:
            item = group.get("item") or {}
            item_id = int(item.get("id") or 0)
            title = scrape_review_display_title(item)
            raw_metadata = item.get("metadata")
            metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
            raw_frame = metadata.get("frame_identify")
            frame = raw_frame if isinstance(raw_frame, dict) else {}
            candidates = []
            for candidate in (group.get("candidates") or [])[:3]:
                if not isinstance(candidate, dict):
                    continue
                candidates.append({
                    "candidate_id": candidate.get("id"),
                    "provider": candidate.get("provider"),
                    "provider_id": candidate.get("provider_id"),
                    "title": self.clean_text(candidate.get("title"), 120),
                    "year": candidate.get("year"),
                    "score": candidate.get("score"),
                    "llm_explanation": self.clean_text(candidate.get("llm_explanation"), 160),
                })
            rows.append({
                "item_id": item_id,
                "title": title,
                "media_path": self.clean_text(group.get("media_path"), 300) or None,
                "frame_identify_note": self.clean_text(frame.get("note"), 200) or None,
                "candidates": candidates,
            })
        return {"ok": True, "results": rows, "total": len(groups), "_result_budget": 12_000}


@dataclass(slots=True)
class ResolveScrapeReviewTool:
    """Resolve reviews through the media service with run and evidence checks."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="resolve_scrape_review",
        description="处理一个待确认刮削项：action=accept 采纳——有候选时给 candidate_id，无候选时先用 search_bangumi 核实作品，再用其返回的 ID 按来源绑定；action=ignore 不采用任何候选（恢复文件夹名）；action=rescrape 强制重刮。只采纳/绑定明显吻合的项，不确定的保留待人工。",
        parameters={
            "type": "object",
            "properties": {
                "item_id": {"type": "integer", "description": "待确认媒体条目 id（来自 list_scrape_reviews）"},
                "action": {"type": "string", "enum": ["accept", "ignore", "rescrape"], "description": "采纳候选 / 不采用 / 重刮"},
                "candidate_id": {"type": "integer", "description": "action=accept 且有候选时必填：要采纳的候选 id（来自 list_scrape_reviews）"},
                "provider": {"type": "string", "enum": ["bangumi"], "description": "action=accept 且无候选时与 provider_id 一起给：按来源 ID 直接绑定"},
                "provider_id": {"type": "string", "description": "来源条目 ID（如 Bangumi subject id，纯数字）"},
            },
            "required": ["item_id", "action"],
        },
        required_permission="media.manage",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        library = getattr(context.runtime, "media_library", None)
        if library is None:
            return {"ok": False, "error": "媒体库服务不可用"}
        try:
            item_id = int(arguments.get("item_id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "item_id 必须是整数", "correction_hint": True}
        if item_id <= 0:
            return {"ok": False, "error": "item_id 无效", "correction_hint": True}
        action = str(arguments.get("action") or "")
        if action not in {"accept", "ignore", "rescrape"}:
            return {"ok": False, "error": "action 必须是 accept/ignore/rescrape", "correction_hint": True}
        run = context.scrape_review
        if run is not None and (item_id not in run.presented or action != "accept"):
            return {"ok": False, "error": "后台核对只允许采纳本轮已查看的分派条目", "correction_hint": True}
        bound_by_provider = False
        try:
            if action == "accept":
                try:
                    candidate_id = int(arguments.get("candidate_id") or 0)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "candidate_id 必须是整数", "correction_hint": True}
                raw_provider = str(arguments.get("provider") or "").strip().casefold()
                raw_provider_id = str(arguments.get("provider_id") or "").strip()
                if candidate_id > 0:
                    result = library.resolve_candidate(candidate_id, expected_item_id=item_id)
                elif raw_provider and raw_provider_id:
                    if (raw_provider != "bangumi" or not raw_provider_id.isascii()
                            or not raw_provider_id.isdecimal()
                            or int(raw_provider_id) not in context.seen.get("bangumi_search", set())):
                        return {"ok": False, "error": "请先使用 search_bangumi 核实作品，并使用本轮搜索结果中的条目 ID", "correction_hint": True}
                    item = library.repository.get_item(item_id)
                    if not item or item.get("scrape_state") not in {"unmatched", "review"}:
                        return {"ok": False, "error": "该条目不在待确认状态，不能按来源 ID 绑定", "correction_hint": True}
                    if not any(group["item"]["id"] == item_id and not group["candidates"]
                               for group in library.repository.list_reviews()):
                        return {"ok": False, "error": "条目已离开无候选确认清单，请先刷新清单", "correction_hint": True}
                    revision = item.get("updated_at")
                    if not isinstance(revision, (int, float)):
                        return {"ok": False, "error": "缺少待确认条目的版本，请先刷新清单", "correction_hint": True}
                    result = library.resolve_provider_id(
                        item_id, raw_provider, raw_provider_id, expected_review_revision=revision,
                    )
                    bound_by_provider = True
                else:
                    return {"ok": False, "error": "采纳需要提供 candidate_id，或 provider+provider_id 按来源 ID 绑定", "correction_hint": True}
            elif action == "ignore":
                item = library.repository.get_item(item_id)
                if not item:
                    return {"ok": False, "error": f"待确认媒体 {item_id} 不存在", "correction_hint": True}
                library.repository.apply_item_metadata(
                    item_id,
                    {"title": item.get("folder_name") or item.get("title"), "metadata": item.get("metadata") or {}},
                    state="ignored",
                    confidence=0,
                )
                result = {"item": {"id": item_id, "title": item.get("folder_name") or item.get("title")}}
            else:
                result = library.scrape_item(item_id, force=True)
            library.sync_review_jobs()
        except InterruptedError:
            raise
        except KeyError:
            return {"ok": False, "error": "待确认媒体或候选不存在", "correction_hint": True}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"处理失败: {type(exc).__name__}"}
        item_view = result.get("item") if isinstance(result, dict) else None
        from .release_evidence import SourceLedger

        if action == "accept" and run is None and isinstance(context.seen_urls, SourceLedger):
            context.seen_urls.accepted_items.add(item_id)
        accept_message = "已按来源 ID 绑定元数据。" if bound_by_provider else "已采纳该候选元数据。"
        return {
            "ok": True,
            "action": action,
            "item_id": item_id,
            "title": self.clean_text((item_view or {}).get("title"), 160) or None,
            "message": {
                "accept": accept_message,
                "ignore": "已忽略该条目（不采用任何候选）。",
                "rescrape": "已触发强制重刮，稍后查看结果。",
            }[action],
        }
