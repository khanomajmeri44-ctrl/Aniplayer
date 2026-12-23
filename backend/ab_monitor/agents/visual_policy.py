"""Proactive visualization policy, argument repair, and fallback UI synthesis.

Keeps generative-UI orchestration rules modular and out of the oversized
``services/agent.py`` module:
- detect explicit visualization requests so intent routing never traps them in
  tool-less conversation/creative mode;
- normalize common LLM argument wrappers for ``render_ui`` before schema checks;
- provide a bounded 1-shot nudge when the model skips ``render_ui`` on visual or
  structured results;
- synthesize a schema-valid Protocol v1 UI card document as a zero-blank-card
  safety net whenever verified items/fixes/resources exist but ``ui`` is empty.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .ui_schema import image_url, normalize_ui_document

_VISUAL_REQUEST_PATTERNS = (
    re.compile(r"可视化", re.I),
    re.compile(
        r"(?:生成|做|画|建|展示|输出|来个|来张|给我|用|转成|做成|整理成).{0,10}"
        r"(?:卡片|图表|柱状图|折线图|饼图|散点图|对比图|对比卡|评分图|画廊|轮播|"
        r"时间线|地图|仪表盘|看板|小工具|小应用|交互界面|交互组件|组件)",
        re.I,
    ),
    re.compile(r"(?:卡片|图表|画廊|轮播|仪表盘).{0,6}(?:展示|呈现|对比|总览|汇总|版)", re.I),
    re.compile(r"\b(?:render_ui|dashboard|infographic|visuali[sz]\w*|bar\s*chart|pie\s*chart|line\s*chart)\b", re.I),
)


def explicit_visual_query(query: str) -> bool:
    """Return True when the user explicitly asks for visual cards, charts, or interactive UI."""
    text = str(query or "").strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _VISUAL_REQUEST_PATTERNS)


def normalize_render_ui_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Accept common LLM wrappers for ``render_ui`` before strict schema validation.

    Models occasionally omit the outer ``{"document": ...}`` wrapper (passing
    ``{"version": 1, "root": ...}`` directly) or serialize ``document`` as a
    JSON string. Normalizing here prevents needless validation failures.
    """
    if not isinstance(arguments, dict):
        return {}
    if "document" not in arguments and "root" in arguments:
        return {"document": dict(arguments)}
    raw_doc = arguments.get("document")
    if isinstance(raw_doc, str):
        try:
            parsed = json.loads(raw_doc)
        except ValueError:
            return arguments
        if isinstance(parsed, dict):
            return {**arguments, "document": parsed}
    return arguments


def _normalized_ui_title(doc: Mapping[str, Any]) -> str:
    return " ".join(str(doc.get("title") or "").split()).strip().lower()


def _extract_ui_entities(doc: Mapping[str, Any]) -> set[str]:
    """Collect stable content identifiers (card titles, image srcs, external hrefs) for dedupe."""
    entities: set[str] = set()

    def _walk_node(node: Any, depth: int = 0) -> None:
        if depth > 12 or not isinstance(node, Mapping) or len(entities) >= 64:
            return
        node_type = str(node.get("type") or "")
        props = node.get("props")
        if isinstance(props, Mapping):
            if node_type == "card":
                title = " ".join(str(props.get("title") or "").split()).strip().lower()
                if title and "{{" not in title:
                    entities.add(f"card:{title}")
            elif node_type == "image":
                src = str(props.get("src") or "").strip()
                if src and "{{" not in src:
                    entities.add(f"img:{src}")
        action = node.get("action")
        if isinstance(action, Mapping) and action.get("type") == "external":
            href = str(action.get("href") or "").strip()
            if href and "{{" not in href:
                entities.add(f"href:{href}")
        children = node.get("children")
        if isinstance(children, list):
            for child in children[:40]:
                _walk_node(child, depth + 1)

    _walk_node(doc.get("root"))
    state = doc.get("state")
    if isinstance(state, Mapping):
        for value in state.values():
            if not isinstance(value, list):
                continue
            for row in value[:20]:
                if not isinstance(row, Mapping):
                    continue
                row_title = " ".join(str(row.get("title") or "").split()).strip().lower()
                if row_title:
                    entities.add(f"card:{row_title}")
                row_cover = str(row.get("cover") or row.get("image") or "").strip()
                if row_cover:
                    entities.add(f"img:{row_cover}")
    return entities


def upsert_ui_document(
    existing: Sequence[dict[str, Any]],
    new_doc: dict[str, Any],
    *,
    max_docs: int = 8,
) -> list[dict[str, Any]]:
    """Insert or replace a ``render_ui`` document without stacking duplicate cards.

    Replaces an existing document in-place when the model re-renders the same
    card (exact match, identical normalized title, or >=60% overlapping card
    entities such as covers/links/card titles). Legitimately distinct panels
    (e.g., a chart + a recommendation grid) are preserved side by side.
    """
    docs = list(existing)
    new_title = _normalized_ui_title(new_doc)
    new_entities = _extract_ui_entities(new_doc)
    for index, prev in enumerate(docs):
        if prev == new_doc:
            docs[index] = new_doc
            return docs
        if new_title and _normalized_ui_title(prev) == new_title:
            docs[index] = new_doc
            return docs
        if len(new_entities) >= 2:
            prev_entities = _extract_ui_entities(prev)
            if len(prev_entities) >= 2:
                overlap = len(new_entities & prev_entities) / min(len(new_entities), len(prev_entities))
                if overlap >= 0.6:
                    docs[index] = new_doc
                    return docs
    if len(docs) < max_docs:
        docs.append(new_doc)
    return docs


def format_render_ui_tool_reply(result: Mapping[str, Any], *, ui_count: int) -> dict[str, Any]:
    """Return a compact, unambiguous tool reply for ``render_ui`` so the LLM never
    hits ``_fit_tool_result`` truncation and mistakenly retries rendering a second card.
    """
    if not result.get("ok"):
        return dict(result)
    title = _clean_text(result.get("title"), 160) or "交互式回复"
    return {
        "ok": True,
        "rendered": True,
        "title": title,
        "ui_count": max(1, int(ui_count)),
        "message": (
            "可视化卡片已成功渲染并展示给用户，无需重复调用 render_ui；"
            "请直接输出 1-2 句简短自然导语结束回复（除非需要额外展示另一张不同主题的独立面板）。"
        ),
    }


def should_nudge_visual_ui(
    *,
    query: str,
    response_mode: str,
    items_count: int,
    fixes_count: int,
    resources_count: int,
    ui_count: int,
    successful_tools: set[str],
    has_images: bool,
) -> str:
    """Return a targeted 1-shot instruction to call ``render_ui`` when appropriate."""
    del response_mode
    if ui_count > 0:
        return ""
    if explicit_visual_query(query):
        return (
            "注意：用户本轮明确要求生成可视化卡片/图表，但你还没有调用 render_ui 工具。"
            "你上一条草稿尚未发给用户。请立刻基于本轮或上一轮已有已核验数据调用 render_ui "
            "生成可交互的可视化组件树（不要用纯文本【卡片文案】冒充可视化），"
            "render_ui 成功后再输出含 1-2 句简短导语的最终 JSON。"
        )
    if items_count >= 1 or fixes_count >= 1 or resources_count >= 1:
        return (
            "注意：客户端只通过 render_ui 渲染可视化卡片（不会自动把 items/fixes/resources 渲染为卡片）。"
            "你上一条草稿尚未发给用户。请立刻调用 render_ui，把刚才整理的已核验结果做成美观的可交互卡片"
            "（包含封面 image、评分/状态 badge、简短理由和查看详情/下载/Bangumi 按钮），"
            "render_ui 成功后再输出 1-2 句自然导语的最终 JSON（保留原 items/fixes/resources）。"
        )
    if has_images and ({"search_bangumi", "get_bangumi_subject", "lookup_work"} & successful_tools):
        return (
            "注意：你已完成截图核验但尚未调用 render_ui。你上一条草稿尚未发给用户。"
            "请立刻调用 render_ui 生成带作品封面图与操作按钮的可视化卡片，再输出简短导语的最终 JSON。"
        )
    return ""


def visual_nudge_message(
    *,
    final_round: bool,
    visual_nudges: int,
    scrape_review: Any,
    backfill: bool,
    allowed_names: set[str],
    circuit_open: bool,
    query: str,
    response_mode: str,
    candidate_value: Mapping[str, Any],
    ui_count: int,
    successful_tools: set[str],
    has_images: bool,
) -> str:
    """Return a bounded 1-shot visual nudge when the loop should ask the model for ``render_ui``."""
    if (
        final_round
        or visual_nudges >= 1
        or scrape_review is not None
        or backfill
        or "render_ui" not in allowed_names
        or circuit_open
    ):
        return ""
    items_raw = candidate_value.get("items")
    fixes_raw = candidate_value.get("fixes")
    resources_raw = candidate_value.get("resources")
    return should_nudge_visual_ui(
        query=query,
        response_mode=response_mode,
        items_count=len(items_raw) if isinstance(items_raw, list) else 0,
        fixes_count=len(fixes_raw) if isinstance(fixes_raw, list) else 0,
        resources_count=len(resources_raw) if isinstance(resources_raw, list) else 0,
        ui_count=ui_count,
        successful_tools=successful_tools,
        has_images=has_images,
    )


def _clean_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split()).strip()
    return text[:limit]


def _safe_cover(raw: Any) -> str | None:
    text = str(raw or "").strip()
    if not text or text == "/static/monitor-hero.png":
        return None
    return image_url(text)


def _build_items_document(items: Sequence[Mapping[str, Any]], *, query: str = "") -> dict[str, Any] | None:
    cards: list[dict[str, Any]] = []
    for idx, item in enumerate(items[:8], start=1):
        title = _clean_text(item.get("title"), 120)
        if not title:
            continue
        original_title = _clean_text(item.get("original_title"), 120)
        year = item.get("year")
        score = item.get("rating_score")
        total = item.get("rating_total")
        reason = _clean_text(item.get("reason") or item.get("summary"), 240)
        cover = _safe_cover(item.get("cover"))
        locally_available = bool(item.get("locally_available"))
        downloading = bool(item.get("downloading"))
        local_id = item.get("local_bangumi_id")
        subject_id = item.get("bangumi_subject_id")

        subtitle_parts: list[str] = []
        if original_title and original_title != title:
            subtitle_parts.append(original_title)
        if year:
            subtitle_parts.append(str(year))

        children: list[dict[str, Any]] = []
        if cover:
            children.append({
                "id": f"item-cover-{idx}",
                "type": "image",
                "props": {
                    "src": cover,
                    "alt": f"{title} 封面",
                    "aspectRatio": "3 / 4",
                    "maxHeight": 168,
                    "objectFit": "cover",
                },
            })

        badges: list[dict[str, Any]] = []
        if isinstance(score, (int, float)) and not isinstance(score, bool) and score > 0:
            rating_label = f"★ {float(score):.1f}"
            if isinstance(total, int) and total > 0:
                rating_label += f" · {total:,}人" if total < 10_000 else f" · {total / 10_000:.1f}万人"
            badges.append({"id": f"item-score-{idx}", "type": "badge", "props": {"label": rating_label, "tone": "info"}})
        if year:
            badges.append({"id": f"item-year-{idx}", "type": "badge", "props": {"label": str(year), "tone": "neutral"}})
        if locally_available:
            badges.append({"id": f"item-local-{idx}", "type": "badge", "props": {"label": "片库可播", "tone": "success"}})
        elif downloading:
            badges.append({"id": f"item-dl-{idx}", "type": "badge", "props": {"label": "下载中", "tone": "warning"}})
        else:
            badges.append({"id": f"item-new-{idx}", "type": "badge", "props": {"label": "未入库", "tone": "neutral"}})

        if badges:
            children.append({"id": f"item-badges-{idx}", "type": "row", "props": {"gap": 6}, "children": badges})

        if reason:
            children.append({
                "id": f"item-reason-{idx}",
                "type": "text",
                "props": {"text": reason, "variant": "body"},
            })

        buttons: list[dict[str, Any]] = []
        if locally_available and local_id:
            buttons.append({
                "id": f"item-open-{idx}",
                "type": "button",
                "props": {"label": "打开详情", "variant": "primary"},
                "action": {"type": "navigate", "path": f"/library/{int(local_id)}"},
            })
        elif downloading:
            buttons.append({
                "id": f"item-progress-{idx}",
                "type": "button",
                "props": {"label": "查看进度", "variant": "secondary"},
                "action": {"type": "send", "message": f"查一下《{title}》现在的下载进度"},
            })
        else:
            buttons.append({
                "id": f"item-download-{idx}",
                "type": "button",
                "props": {"label": "帮我下载", "variant": "primary"},
                "action": {"type": "send", "message": f"帮我下载《{title}》"},
            })
        if subject_id:
            buttons.append({
                "id": f"item-bgm-{idx}",
                "type": "button",
                "props": {"label": "Bangumi", "variant": "secondary"},
                "action": {"type": "external", "href": f"https://bangumi.tv/subject/{int(subject_id)}"},
            })
        if buttons:
            children.append({"id": f"item-actions-{idx}", "type": "row", "props": {"gap": 8}, "children": buttons})

        card_props: dict[str, Any] = {"title": title}
        if subtitle_parts:
            card_props["subtitle"] = " · ".join(subtitle_parts[:2])
        cards.append({
            "id": f"item-card-{idx}",
            "type": "card",
            "props": card_props,
            "children": children,
        })

    if not cards:
        return None
    columns = 3 if len(cards) == 3 else (1 if len(cards) == 1 else 2)
    title = _clean_text(query, 28)
    doc_title = f"推荐卡片 · {title}" if title else "精选作品卡片"
    return normalize_ui_document({
        "version": 1,
        "title": doc_title,
        "root": {
            "id": "fallback-items-grid",
            "type": "grid",
            "props": {"columns": columns, "gap": 12},
            "children": cards,
        },
    })


def _build_fixes_document(fixes: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    cards: list[dict[str, Any]] = []
    for idx, fix in enumerate(fixes[:8], start=1):
        title = _clean_text(fix.get("title"), 120)
        episode = fix.get("episode")
        reason = _clean_text(fix.get("reason"), 200)
        if not title:
            continue
        ep_label = f"第 {episode} 集" if episode is not None else "缺集"
        cards.append({
            "id": f"fix-card-{idx}",
            "type": "card",
            "props": {"title": f"{title} · {ep_label}"},
            "children": [
                {"id": f"fix-reason-{idx}", "type": "text", "props": {"text": reason or "检测到异常下载任务，可发起重下。"}},
                {
                    "id": f"fix-btn-{idx}",
                    "type": "button",
                    "props": {"label": "重试下载", "variant": "primary"},
                    "action": {"type": "send", "message": f"帮我重新下载《{title}》{ep_label}"},
                },
            ],
        })
    if not cards:
        return None
    return normalize_ui_document({
        "version": 1,
        "title": "待修复下载项",
        "root": {"id": "fallback-fixes-stack", "type": "stack", "props": {"gap": 10}, "children": cards},
    })


def _build_resources_document(resources: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    cards: list[dict[str, Any]] = []
    for idx, res in enumerate(resources[:8], start=1):
        title = _clean_text(res.get("title"), 160)
        url = str(res.get("url") or "").strip()
        if not title or not url:
            continue
        kind = _clean_text(res.get("kind") or "magnet", 24)
        reason = _clean_text(res.get("reason"), 200)
        buttons: list[dict[str, Any]] = [
            {
                "id": f"res-copy-{idx}",
                "type": "button",
                "props": {"label": "复制链接", "variant": "secondary"},
                "action": {"type": "copy", "text": url},
            },
            {
                "id": f"res-dl-{idx}",
                "type": "button",
                "props": {"label": "使用该源下载", "variant": "primary"},
                "action": {"type": "send", "message": f"帮我用这个资源下载《{title}》：{url}"},
            },
        ]
        children: list[dict[str, Any]] = [
            {"id": f"res-badge-{idx}", "type": "badge", "props": {"label": kind.upper(), "tone": "info"}},
        ]
        if reason:
            children.append({"id": f"res-reason-{idx}", "type": "text", "props": {"text": reason}})
        children.append({"id": f"res-actions-{idx}", "type": "row", "props": {"gap": 8}, "children": buttons})
        cards.append({"id": f"res-card-{idx}", "type": "card", "props": {"title": title}, "children": children})
    if not cards:
        return None
    return normalize_ui_document({
        "version": 1,
        "title": "已核验资源列表",
        "root": {"id": "fallback-resources-stack", "type": "stack", "props": {"gap": 10}, "children": cards},
    })


def synthesize_fallback_ui_documents(
    *,
    items: Sequence[Mapping[str, Any]],
    fixes: Sequence[Mapping[str, Any]] = (),
    resources: Sequence[Mapping[str, Any]] = (),
    query: str = "",
) -> list[dict[str, Any]]:
    """Synthesize Protocol v1 UI cards when the model returned structured results without ``render_ui``."""
    docs: list[dict[str, Any]] = []
    if items:
        try:
            doc = _build_items_document(items, query=query)
            if doc:
                docs.append(doc)
        except ValueError:
            pass
    if fixes:
        try:
            doc = _build_fixes_document(fixes)
            if doc:
                docs.append(doc)
        except ValueError:
            pass
    if resources:
        try:
            doc = _build_resources_document(resources)
            if doc:
                docs.append(doc)
        except ValueError:
            pass
    return docs
