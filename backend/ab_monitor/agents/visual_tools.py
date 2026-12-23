from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec
from .model_calls import chat_json_call
from .network import validate_public_url
from .ui_schema import image_url, normalize_ui_document

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class RenderUITool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="render_ui",
        description=(
            "在聊天中渲染交互式可视化卡片/图表/画廊/面板（客户端只通过本工具渲染可视化卡片，不再自动把 items 渲染成卡片）。"
            "凡是番剧推荐、多候选对比、排期表、片库盘点、下载队列/体检、人物作品、数据图表或用户要求卡片/可视化展示时，都应主动调用本工具。"
            "document 是 UI 协议 v1 的 JSON 组件树：{version:1, title:'标题', state:{...}, root:{type, props, children, bind, action, each}}。"
            "可用组件：stack, row, grid(columns:1-4), card(title,subtitle), text(text,variant:title|subtitle|body|caption|muted|code), "
            "image(src,alt,caption,aspectRatio), carousel, chart(kind:bar|line|pie|scatter,title,data,x,y,label), "
            "svg(viewBox,width,height + svgPath/svgCircle/svgRect/svgLine/svgText), map(markers:[{lat,lng,label,detail}],center,zoom), "
            "button(label,variant:primary|secondary|ghost|danger), input, slider(label,min,max,step,unit), select(label,options), "
            "checkbox(label), tabs(tabs:[{value,label}]), progress(label,value,max,detail), badge(label,tone:info|success|warning|danger|neutral), divider, html(html,height)。"
            "action 支持 navigate(path:'/library/<本地ID>'), external(href:'https://...'), send(message:'给小寻的明确指令'), copy(text), set(updates)。"
            "交互按需添加：番剧推荐/资源/体检等存在明确下一步动作的卡片应优先提供跳转详情/下载/复制等实用按钮；纯数据图表、统计看板或信息展示无需强加无意义按钮。"
            "封面/图片 URL 可直接传工具返回的公网或代理地址（服务端自动代理，放进 state 配合 each 同样自动代理）；禁止编造 URL。"
            "仅纯寒暄、单句确认或无结果报错时不调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "document": {
                    "type": "object",
                    "description": (
                        "UI protocol v1 document: "
                        '{"version":1,"title":"卡片标题","state":{},"root":{"type":"grid","props":{"columns":2},'
                        '"children":[{"type":"card","props":{"title":"作品名","subtitle":"2024 · 8.4分"},'
                        '"children":[{"type":"image","props":{"src":"<工具返回的cover>","alt":"封面"}},'
                        '{"type":"text","props":{"text":"推荐理由"}},'
                        '{"type":"button","props":{"label":"下载","variant":"primary"},"action":{"type":"send","message":"帮我下载《作品名》"}}]}]}}'
                    ),
                }
            },
            "required": ["document"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        del context
        raw_doc: Any = arguments.get("document")
        if raw_doc is None and "root" in arguments:
            raw_doc = dict(arguments)
        elif isinstance(raw_doc, str):
            try:
                raw_doc = json.loads(raw_doc)
            except ValueError as exc:
                return {"ok": False, "error": f"document JSON 解析失败: {exc}", "correction_hint": True}
        try:
            document = normalize_ui_document(raw_doc)
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "correction_hint": True}
        title = self.clean_text(document.get("title"), 160)
        return {"ok": True, "ui": document, "title": title or "交互式回复"}


@dataclass(slots=True)
class SearchImagesTool:
    clean_text: CleanText
    spec = AgentToolSpec(
        name="search_images",
        description=(
            "联网搜索公开图片，返回标题、来源页、经服务端安全代理的图片 URL。"
            "用于用户明确要求图片/壁纸/角色图/场景图，或可视化卡片需要真实图片时。"
            "只使用工具实际返回的 URL，不要编造图片地址；结果随后应通过 render_ui 展示。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "图片搜索关键词"},
                "limit": {"type": "integer", "description": "1-8，默认 6"},
            },
            "required": ["query"],
        },
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        query = self.clean_text(arguments.get("query"), 240)
        if not query:
            return {"ok": False, "error": "缺少图片搜索关键词"}
        raw_limit = arguments.get("limit", 6)
        limit = max(1, min(int(raw_limit), 8)) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 6
        client = context.runtime.research.model()
        if not client.available():
            return {"ok": False, "error": "AI 联网图片搜索不可用"}
        native_check = getattr(client, "supports_native_search", None)
        if callable(native_check) and not native_check():
            return {
                "ok": False,
                "error": "当前 AI 提供商不支持原生联网图片搜索，无法执行联网搜图（请优先使用 Bangumi 封面或支持原生联网的模型）",
            }
        prompt = [
            {"role": "system", "content": (
                "你是公开图片搜索器。实际联网搜索，只输出 JSON："
                '{"images":[{"title":"","url":"https://...","thumbnail":"https://...","source_page":"https://..."}]}。'
                "url/thumbnail 必须是搜索结果实际提供的公开图片地址，source_page 是对应公开页面；"
                "禁止编造 URL、内网地址、数据 URI 或 SVG。最多返回请求数量。"
            )},
            {"role": "user", "content": json.dumps({"query": query, "limit": limit}, ensure_ascii=False)},
        ]
        try:
            value = chat_json_call(client, prompt, max_tokens=1_600, timeout=45, enable_search=True)
        except TypeError as exc:
            return {"ok": False, "error": f"当前模型不支持联网图片搜索: {exc}"}
        except Exception as exc:
            return {"ok": False, "error": f"图片搜索失败: {type(exc).__name__}"}
        rows: list[dict[str, str]] = []
        for item in (value.get("images") or [])[:limit]:
            if not isinstance(item, dict):
                continue
            try:
                remote = validate_public_url(str(item.get("url") or ""))
                source_page = validate_public_url(str(item.get("source_page") or ""))
            except Exception:
                continue
            proxied = image_url(remote)
            if proxied is None:
                continue
            rows.append({
                "title": self.clean_text(item.get("title"), 160) or query,
                "url": proxied,
                "source_page": source_page,
            })
        return {"ok": True, "images": rows, "total": len(rows)}
