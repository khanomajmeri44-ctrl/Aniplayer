from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any

from ..rules.netaddr import nat64_embedded_ipv4, sixtofour_embedded_ipv4
from .network import validate_public_url as validate_public_url

UI_PROTOCOL_VERSION = 1
MAX_UI_BYTES = 120_000
MAX_UI_STREAM_CHARS = 130_000
MAX_UI_NODES = 320
MAX_UI_DEPTH = 18
MAX_UI_HTML_CHARS = 50_000
MAX_UI_ITEMS = 240

_NODE_TYPES = frozenset({
    "stack", "row", "grid", "card", "text", "image", "carousel", "chart", "svg",
    "map", "button", "input", "slider", "select", "checkbox", "tabs", "progress",
    "badge", "divider", "html",
})
_NODE_TYPE_ALIASES: dict[str, tuple[str, dict[str, Any]]] = {
    "vstack": ("stack", {}),
    "column": ("stack", {}),
    "col": ("stack", {}),
    "box": ("stack", {}),
    "section": ("stack", {}),
    "container": ("stack", {}),
    "list": ("stack", {}),
    "hstack": ("row", {}),
    "flex": ("row", {}),
    "tag_list": ("row", {}),
    "tags": ("row", {}),
    "chips": ("row", {}),
    "badges": ("row", {}),
    "actions": ("row", {}),
    "buttons": ("row", {}),
    "card_grid": ("grid", {"columns": 2}),
    "cardgrid": ("grid", {"columns": 2}),
    "cards": ("grid", {"columns": 2}),
    "item": ("card", {}),
    "card_item": ("card", {}),
    "carditem": ("card", {}),
    "anime_card": ("card", {}),
    "animecard": ("card", {}),
    "media_card": ("card", {}),
    "panel": ("card", {}),
    "tile": ("card", {}),
    "entry": ("card", {}),
    "metric": ("card", {}),
    "stat": ("card", {}),
    "kpi": ("card", {}),
    "heading": ("text", {"variant": "title"}),
    "h1": ("text", {"variant": "title"}),
    "h2": ("text", {"variant": "title"}),
    "h3": ("text", {"variant": "subtitle"}),
    "h4": ("text", {"variant": "subtitle"}),
    "paragraph": ("text", {"variant": "body"}),
    "p": ("text", {"variant": "body"}),
    "span": ("text", {"variant": "body"}),
    "label": ("text", {"variant": "caption"}),
    "caption": ("text", {"variant": "caption"}),
    "subtext": ("text", {"variant": "caption"}),
    "description": ("text", {"variant": "body"}),
    "tag": ("badge", {}),
    "chip": ("badge", {}),
    "pill": ("badge", {}),
    "hr": ("divider", {}),
    "separator": ("divider", {}),
    "img": ("image", {}),
    "btn": ("button", {}),
    "link": ("button", {"variant": "secondary"}),
    "a": ("button", {"variant": "secondary"}),
    "action": ("button", {"variant": "secondary"}),
}
_SHORTHAND_PROP_KEYS = frozenset({
    "title", "subtitle", "text", "content", "label", "value", "src", "poster",
    "alt", "caption", "columns", "variant", "tone", "kind", "data", "x", "y",
    "min", "max", "step", "unit", "options", "placeholder", "checked", "tabs",
    "defaultTab", "markers", "center", "zoom", "html", "height", "width",
    "visible", "hidden", "disabled", "detail", "percent", "inputType",
    "gap", "padding", "margin", "borderRadius", "fontSize", "fontWeight",
    "lineHeight", "alignItems", "align", "justifyContent", "justify",
    "flexWrap", "wrap", "textAlign", "objectFit", "color", "background",
    "backgroundColor", "borderColor", "opacity", "maxWidth", "maxHeight",
    "aspectRatio", "style", "viewBox", "d", "fill", "stroke", "strokeWidth",
    "strokeLinecap", "strokeLinejoin", "x1", "x2", "y1", "y2", "cx", "cy",
    "r", "rx", "ry", "points", "textAnchor", "transform",
})
_STATE_IMAGE_KEYS = frozenset({
    "cover", "poster", "image", "img", "src", "thumbnail", "thumb",
    "avatar", "icon", "banner", "backdrop",
})
_SVG_TYPES = frozenset({"svg", "svgG", "svgPath", "svgCircle", "svgEllipse", "svgRect", "svgLine", "svgPolyline", "svgPolygon", "svgText"})
_ACTION_TYPES = frozenset({"navigate", "external", "send", "copy", "set"})
_ACTION_TYPE_ALIASES = {"open": "external", "link": "external", "url": "external", "route": "navigate", "go": "navigate"}
_EXPRESSION_FORBIDDEN = re.compile(r"(?:__|constructor|prototype|\beval\b|\bfunction\b|=>|\[[^\]]*\]\s*=)", re.I)
_PATH = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$-]*(?:\.[A-Za-z_$][A-Za-z0-9_$-]*)*$")
_SVG_PATH = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz0-9eE+.,\s-]{1,8000}$")
_SVG_VIEWBOX = re.compile(r"^-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?){3}$")


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _clean_string(value: Any, limit: int) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_pure_expression(text: str) -> bool:
    return text.startswith("{{") and text.endswith("}}") and "{{" not in text[2:-2] and "}}" not in text[2:-2]


def expression(value: Any, *, limit: int = 800) -> str | None:
    if not isinstance(value, str) or len(value) > limit:
        return None
    text = value.strip()
    if not text:
        return None
    if "{{" not in text and "}}" not in text:
        return text
    cursor = 0
    found = False
    while cursor < len(text):
        open_idx = text.find("{{", cursor)
        close_idx = text.find("}}", cursor)
        if open_idx == -1:
            if close_idx != -1:
                return None
            break
        if close_idx != -1 and close_idx < open_idx:
            return None
        end_idx = text.find("}}", open_idx + 2)
        if end_idx == -1:
            return None
        inner = text[open_idx + 2 : end_idx].strip()
        if not inner or "{{" in inner or len(inner) > limit or _EXPRESSION_FORBIDDEN.search(inner):
            return None
        found = True
        cursor = end_idx + 2
    return text if found else None


def _state_path(value: Any) -> str | None:
    text = _clean_string(value, 160)
    if not text or not _PATH.fullmatch(text):
        return None
    # 与前端 normalizeStateSegments/FORBIDDEN_KEYS 同向收紧: 禁下划线前缀段
    # (__proto__/__defineGetter__ 等, 合法状态路径不需要 _ 开头), 后端契约不
    # 依赖前端唯一咽喉点(未来其他端复刻渲染器时不踩原型链)。
    if any(segment.startswith("_") for segment in text.split(".")):
        return None
    return text


def _safe_internal_path(value: Any) -> str | None:
    text = _clean_string(value, 500)
    if not text:
        return None
    if "{{" in text or "}}" in text:
        validated = expression(text, limit=500)
        if validated is None:
            return None
        if _is_pure_expression(validated):
            return validated
        text = validated
    if not text.startswith("/") or text.startswith("//") or "\\" in text or any(ord(char) < 32 for char in text):
        return None
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme or parsed.netloc:
        return None
    return text


_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan", ".localdomain")


def _validate_public_http_url_syntax(value: str) -> str:
    """Validate and canonicalize a public HTTP(S) URL without blocking DNS lookups.

    Schema normalization runs on every poll/projection and must neither block
    the event loop nor drop valid Bangumi/Mikan links when local DNS is slow or
    polluted; actual server-side fetches still run full DNS/IP-pinned SSRF
    validation in ``api/agent_ui.py`` -> ``fetch_public_bytes``.
    """
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in {"http", "https"} or not host:
        raise ValueError("只允许公网 HTTP/HTTPS 地址")
    if parsed.username or parsed.password:
        raise ValueError("地址不能包含登录凭据")
    port = parsed.port
    if port not in {None, 80, 443}:
        raise ValueError("只允许标准 HTTP/HTTPS 端口")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValueError("禁止内网或本地域名")
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        if "." not in host:
            raise ValueError("禁止单段内网主机名") from None
    else:
        embedded = nat64_embedded_ipv4(ip) or sixtofour_embedded_ipv4(ip) or ip
        if embedded.is_multicast or embedded.is_reserved or embedded.is_unspecified or not embedded.is_global:
            raise ValueError("禁止内网、回环或保留 IP 地址")
    formatted_host = f"[{parsed.hostname}]" if ":" in (parsed.hostname or "") else (parsed.hostname or "")
    clean = parsed._replace(fragment="", netloc=formatted_host + (f":{port}" if port else ""))
    return urllib.parse.urlunsplit(clean)


def _safe_external_url(value: Any) -> str | None:
    text = _clean_string(value, 2_000)
    if not text:
        return None
    if "{{" in text or "}}" in text:
        validated = expression(text, limit=2_000)
        if validated is None:
            return None
        if _is_pure_expression(validated):
            return validated
        # Allow safe templated external URLs like "https://bangumi.tv/subject/{{ it.id }}"
        # as long as the static scheme + host is a valid public origin (no {{ in origin).
        first_expr = validated.find("{{")
        prefix = validated[:first_expr]
        if not prefix.startswith(("http://", "https://")):
            return None
        parsed_prefix = urllib.parse.urlsplit(prefix)
        if parsed_prefix.scheme not in {"http", "https"} or not parsed_prefix.netloc:
            return None
        if "{{" in parsed_prefix.netloc or "}}" in parsed_prefix.netloc:
            return None
        try:
            _validate_public_http_url_syntax(f"{parsed_prefix.scheme}://{parsed_prefix.netloc}/")
        except Exception:
            return None
        return validated
    try:
        return _validate_public_http_url_syntax(text)
    except Exception:
        return None


def image_url(value: Any) -> str | None:
    text = _clean_string(value, 2_000)
    if not text:
        return None
    if "{{" in text or "}}" in text:
        validated = expression(text, limit=2_000)
        return validated if validated is not None and _is_pure_expression(validated) else None
    if text.startswith(("/static/", "/api/v1/media/image?", "/api/v1/agent/images/", "/api/v1/agent/ui/image?")):
        if "\\" in text or any(ord(char) < 32 for char in text):
            return None
        parsed_local = urllib.parse.urlsplit(text)
        if parsed_local.scheme or parsed_local.netloc or ".." in parsed_local.path.split("/"):
            return None
        return text
    try:
        remote = _validate_public_http_url_syntax(text)
    except Exception:
        return None
    return "/api/v1/agent/ui/image?" + urllib.parse.urlencode({"url": remote})


def _action(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    raw_kind = _clean_string(value.get("type"), 24).lower()
    kind = _ACTION_TYPE_ALIASES.get(raw_kind, raw_kind)
    if kind not in _ACTION_TYPES:
        return None
    result: dict[str, Any] = {"type": kind}
    if kind == "navigate":
        path = _safe_internal_path(value.get("path") or value.get("to") or value.get("route"))
        if path is None:
            return None
        result["path"] = path
    elif kind == "external":
        href = _safe_external_url(value.get("href") or value.get("url"))
        if href is None:
            return None
        result["href"] = href
    elif kind in {"send", "copy"}:
        key = "message" if kind == "send" else "text"
        limit = 1_000 if kind == "send" else 2_000
        raw_text = value.get(key)
        if not raw_text and kind == "send":
            raw_text = value.get("prompt") or value.get("text")
        elif not raw_text and kind == "copy":
            raw_text = value.get("value") or value.get("content")
        text = _clean_string(raw_text, limit)
        if not text:
            return None
        if "{{" in text or "}}" in text:
            text = expression(text, limit=limit) or ""
            if not text:
                return None
        result[key] = text
    elif kind == "set":
        updates = value.get("updates")
        if not isinstance(updates, Mapping) or not updates or len(updates) > 16:
            return None
        normalized: dict[str, Any] = {}
        for raw_path, raw_value in updates.items():
            path = _state_path(raw_path)
            if path is None:
                return None
            if isinstance(raw_value, str):
                normalized[path] = expression(raw_value) or ""
            elif raw_value is None or isinstance(raw_value, (bool, int, float)):
                normalized[path] = raw_value
            else:
                return None
        result["updates"] = normalized
    label = _clean_string(value.get("label"), 80)
    if label:
        result["label"] = label
    return result


def _json_value(value: Any, depth: int = 0, *, key_hint: str = "", proxy_state_images: bool = False) -> Any:
    if depth > 8:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = value[:4_000]
        if (
            proxy_state_images
            and key_hint.lower() in _STATE_IMAGE_KEYS
            and text.strip().startswith(("http://", "https://"))
        ):
            proxied = image_url(text)
            return proxied if proxied is not None else ""
        return text
    if isinstance(value, list):
        return [
            _json_value(item, depth + 1, key_hint=key_hint, proxy_state_images=proxy_state_images)
            for item in value[:MAX_UI_ITEMS]
        ]
    if isinstance(value, Mapping):
        return {
            str(key)[:80]: _json_value(
                item,
                depth + 1,
                key_hint=str(key),
                proxy_state_images=proxy_state_images,
            )
            for key, item in list(value.items())[:80]
        }
    return None


_JS_METHOD_CALL_RE = re.compile(r"\.[A-Za-z_$][A-Za-z0-9_$]*\s*\(")
_LAYOUT_CONTAINER_TYPES = frozenset({"stack", "row", "grid", "carousel"})


def _resolve_state_path_value(state: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    raw = path.strip()
    if raw.startswith("state."):
        raw = raw[len("state."):]
    if not raw:
        return False, None
    current: Any = state
    for segment in raw.split("."):
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
        else:
            return False, None
    return True, current


def _node(
    value: Any,
    depth: int,
    counter: list[int],
    lifted_state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if depth > MAX_UI_DEPTH:
        raise ValueError("UI 组件嵌套深度超过上限")
    if isinstance(value, str):
        text_leaf = value.strip()
        if not text_leaf:
            return None
        value = {"type": "text", "props": {"text": text_leaf}}
    if not isinstance(value, Mapping):
        return None
    raw_kind = _clean_string(value.get("type"), 24)
    alias_defaults: dict[str, Any] = {}
    if raw_kind in _SVG_TYPES or raw_kind in _NODE_TYPES:
        kind = raw_kind
    else:
        mapped = _NODE_TYPE_ALIASES.get(raw_kind.lower())
        if mapped is None:
            return None
        kind, alias_defaults = mapped
    counter[0] += 1
    if counter[0] > MAX_UI_NODES:
        raise ValueError("UI 组件数量超过上限")
    node_id = _clean_string(value.get("id"), 80) or f"n{counter[0]}"
    result: dict[str, Any] = {"id": node_id, "type": kind}
    raw_props = value.get("props")
    props: dict[str, Any] = dict(alias_defaults)
    for shorthand_key, shorthand_val in value.items():
        if shorthand_key in _SHORTHAND_PROP_KEYS:
            props[shorthand_key] = shorthand_val
    if isinstance(raw_props, Mapping):
        props.update(raw_props)
    if kind == "html":
        raw_html = props.get("html")
        if isinstance(raw_html, str) and len(raw_html) > MAX_UI_HTML_CHARS:
            raise ValueError("HTML 沙箱内容超过上限")
        html = _clean_string(raw_html, MAX_UI_HTML_CHARS)
        if not html:
            return None
        height = props.get("height", 360)
        result["props"] = {"html": html, "height": max(160, min(int(height), 900)) if isinstance(height, int) else 360}
    elif kind in _SVG_TYPES:
        normalized_props: dict[str, Any] = {}
        allowed_svg_keys = (
            "d", "fill", "stroke", "strokeWidth", "strokeLinecap", "strokeLinejoin", "opacity",
            "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry",
            "width", "height", "points", "text", "fontSize", "fontWeight", "textAnchor", "transform",
            *(("viewBox", "title") if kind == "svg" else ()),
        )
        for key in allowed_svg_keys:
            if key not in props:
                continue
            item = props[key]
            if key == "d" and (not isinstance(item, str) or not _SVG_PATH.fullmatch(item)):
                continue
            if key == "viewBox":
                if not isinstance(item, str) or not _SVG_VIEWBOX.fullmatch(item.strip()):
                    continue
                normalized_props[key] = item.strip()
                continue
            if isinstance(item, str):
                item = expression(item, limit=8_000 if key in {"d", "points"} else 400) or ""
            elif not isinstance(item, (int, float)) or isinstance(item, bool):
                continue
            normalized_props[key] = item
        result["props"] = normalized_props
    else:
        normalized_props = {}
        for key, item in props.items():
            key = str(key)[:60]
            if key in {"html", "dangerouslySetInnerHTML", "onClick", "srcSet", "action"}:
                continue
            if key in {"src", "poster"}:
                url = image_url(item)
                if url:
                    normalized_props[key] = url
                continue
            if isinstance(item, str):
                normalized_props[key] = expression(item, limit=8_000 if key == "data" else 2_000) or ""
            else:
                normalized_props[key] = _json_value(item)
        if "columns" in normalized_props:
            columns = normalized_props["columns"]
            normalized_props["columns"] = max(1, min(int(columns), 4)) if isinstance(columns, int) else 2
        result["props"] = normalized_props
    bind = _state_path(value.get("bind"))
    if bind:
        result["bind"] = bind
    action = _action(value.get("action") or (raw_props.get("action") if isinstance(raw_props, Mapping) else None))
    if action:
        result["action"] = action
    each = value.get("each")
    if isinstance(each, Mapping):
        raw_items = each.get("items")
        alias = _state_path(each.get("as"))
        items: str | None = None
        if isinstance(raw_items, str):
            raw_stripped = raw_items.strip()
            if _JS_METHOD_CALL_RE.search(raw_stripped):
                raise ValueError(
                    "each.items 不支持 JS 方法调用，请绑定 state 数组（如 '{{ items }}'）或使用内置函数 filter(items, key, val)"
                )
            if raw_stripped and "{{" not in raw_stripped and "}}" not in raw_stripped:
                bare_path = _state_path(raw_stripped)
                if bare_path:
                    items = f"{{{{ {bare_path} }}}}"
            else:
                items = expression(raw_stripped, limit=1_200)
        elif isinstance(raw_items, list) and raw_items and lifted_state is not None:
            lifted_key = f"eachItems{len(lifted_state) + 1}"
            lifted_state[lifted_key] = _json_value(raw_items, proxy_state_images=True)
            items = f"{{{{ {lifted_key} }}}}"
        if items and alias and "." not in alias:
            result["each"] = {"items": items, "as": alias}
    raw_children = value.get("children")
    if (
        not isinstance(raw_children, list)
        and kind in {"stack", "row", "grid", "carousel", "card"}
    ):
        for alt_key in ("items", "cards"):
            alt_list = value.get(alt_key)
            if isinstance(alt_list, list) and alt_list and all(
                isinstance(entry, Mapping) and "type" in entry for entry in alt_list[:5]
            ):
                raw_children = alt_list
                break
    children: list[dict[str, Any]] = []
    if isinstance(raw_children, list):
        for child in raw_children[:MAX_UI_NODES]:
            normalized = _node(child, depth + 1, counter, lifted_state)
            if normalized is not None:
                children.append(normalized)
    if children:
        result["children"] = children
    return result


def _validate_renderable_tree(
    node: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    local_aliases: frozenset[str] = frozenset(),
) -> bool:
    """Verify that the normalized UI tree will render visible content and valid ``each`` loops."""
    each = node.get("each")
    child_aliases = local_aliases
    if isinstance(each, Mapping):
        items_expr = str(each.get("items") or "").strip()
        if _is_pure_expression(items_expr):
            inner = items_expr[2:-2].strip()
            if _state_path(inner):
                root_seg = inner.split(".", 1)[0]
                if root_seg not in local_aliases:
                    found, resolved = _resolve_state_path_value(state, inner)
                    if not found or not isinstance(resolved, list) or len(resolved) == 0:
                        raise ValueError(
                            f"each.items 引用的状态 '{inner}' 不存在或为空数组；请把非空数据放入 state.{inner.removeprefix('state.')}"
                        )
        alias = str(each.get("as") or "").strip()
        if alias:
            child_aliases = local_aliases | {alias}

    kind = str(node.get("type") or "")
    raw_props = node.get("props")
    props: Mapping[str, Any] = raw_props if isinstance(raw_props, Mapping) else {}
    raw_children = node.get("children")
    children: list[Any] = raw_children if isinstance(raw_children, list) else []

    if kind in _LAYOUT_CONTAINER_TYPES:
        return any(
            _validate_renderable_tree(child, state, local_aliases=child_aliases)
            for child in children
            if isinstance(child, Mapping)
        )
    if kind == "card":
        has_head = bool(str(props.get("title") or "").strip() or str(props.get("subtitle") or "").strip())
        has_child = any(
            _validate_renderable_tree(child, state, local_aliases=child_aliases)
            for child in children
            if isinstance(child, Mapping)
        )
        return has_head or has_child
    if kind == "tabs":
        raw_tabs = props.get("tabs")
        has_tabs = isinstance(raw_tabs, list) and len(raw_tabs) > 0
        has_child = any(
            _validate_renderable_tree(child, state, local_aliases=child_aliases)
            for child in children
            if isinstance(child, Mapping)
        )
        return has_tabs or has_child
    if kind == "text":
        return any(str(props.get(k) or "").strip() for k in ("text", "content", "value"))
    if kind == "badge":
        return any(str(props.get(k) or "").strip() for k in ("label", "text", "value"))
    if kind == "image":
        return bool(str(props.get("src") or "").strip() or str(props.get("caption") or "").strip())
    return True


def normalize_ui_document(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("UI document 必须是对象")
    if _json_size(value) > MAX_UI_BYTES:
        raise ValueError("UI document 超过 120KB 上限")
    raw_version = value.get("version", UI_PROTOCOL_VERSION)
    if raw_version not in {UI_PROTOCOL_VERSION, str(UI_PROTOCOL_VERSION)}:
        raise ValueError("不支持的 UI 协议版本")
    lifted_state: dict[str, Any] = {}
    root = _node(value.get("root"), 0, [0], lifted_state)
    if root is None:
        raise ValueError("UI document 缺少有效 root 组件")
    state = value.get("state")
    document: dict[str, Any] = {"version": UI_PROTOCOL_VERSION, "root": root}
    merged_state: dict[str, Any] = {}
    if isinstance(state, Mapping):
        merged_state.update({
            str(key)[:80]: _json_value(item, key_hint=str(key), proxy_state_images=True)
            for key, item in list(state.items())[:80]
        })
    if lifted_state:
        for key, item in lifted_state.items():
            if key not in merged_state:
                merged_state[key] = item
    if merged_state:
        document["state"] = merged_state
    title = _clean_string(value.get("title"), 160)
    if title:
        document["title"] = title
    if not _validate_renderable_tree(root, merged_state):
        raise ValueError("UI 组件树缺少可渲染内容（容器 children 为空或全部无效）；请检查组件类型并填充有效子组件")
    if _json_size(document) > MAX_UI_BYTES:
        raise ValueError("UI document 超过 120KB 上限")
    return document


def find_html_node(document: Mapping[str, Any], node_id: str) -> str | None:
    root = document.get("root")
    stack: list[Mapping[str, Any]] = [root] if isinstance(root, Mapping) else []
    while stack:
        value = stack.pop()
        if value.get("type") == "html" and value.get("id") == node_id:
            props = value.get("props")
            return str(props.get("html") or "") if isinstance(props, Mapping) else None
        children = value.get("children")
        if isinstance(children, list):
            stack.extend(child for child in children if isinstance(child, Mapping))
    return None
