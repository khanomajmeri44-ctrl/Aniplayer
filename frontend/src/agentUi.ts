export type AgentUiValue = null | boolean | number | string | AgentUiValue[] | { [key: string]: AgentUiValue };

export interface AgentUiAction {
  type: "navigate" | "external" | "send" | "copy" | "set";
  path?: string;
  href?: string;
  message?: string;
  text?: string;
  label?: string;
  updates?: Record<string, AgentUiValue>;
}

export interface AgentUiNode {
  id: string;
  type: string;
  props: Record<string, AgentUiValue>;
  children?: AgentUiNode[];
  bind?: string;
  action?: AgentUiAction;
  each?: { items: string; as: string };
}

export interface AgentUiDocument {
  version: 1;
  title?: string;
  state?: Record<string, AgentUiValue>;
  root: AgentUiNode;
}

export interface AgentUiStream {
  tool: "render_ui";
  arguments: string;
}

export const AGENT_UI_PROTOCOL_VERSION = 1;
export const MAX_AGENT_UI_STREAM_CHARS = 130_000;
export const MAX_AGENT_UI_NODES = 320;
export const MAX_AGENT_UI_DEPTH = 18;
export const MAX_AGENT_UI_ITEMS = 240;

const NODE_TYPES = new Set([
  "stack", "row", "grid", "card", "text", "image", "carousel", "chart",
  "svg", "svgG", "svgPath", "svgCircle", "svgEllipse", "svgRect", "svgLine", "svgPolyline", "svgPolygon", "svgText",
  "map", "button", "input", "slider", "select", "checkbox", "tabs", "progress", "badge", "divider", "html",
]);
const ACTION_TYPES = new Set(["navigate", "external", "send", "copy", "set"]);
const PATH = /^[A-Za-z_$][A-Za-z0-9_$-]*(?:\.[A-Za-z_$][A-Za-z0-9_$-]*)*$/;
const LOCAL_IMAGE = /^\/(?:static\/|api\/v1\/media\/image\?|api\/v1\/agent\/images\/|api\/v1\/agent\/ui\/image\?)/;
const EXPRESSION_FORBIDDEN = /(?:__|constructor|prototype|\beval\b|\bfunction\b|=>|\[[^\]]*\]\s*=)/i;

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function text(value: unknown, limit: number): string {
  return typeof value === "string" ? value.slice(0, limit) : "";
}

export function isSafeStatePath(value: unknown): value is string {
  return (
    typeof value === "string"
    && value.length <= 160
    && PATH.test(value)
    && !value.split(".").some(segment => segment.startsWith("_"))
  );
}

export function isSafeExpressionString(value: string): boolean {
  if (!value.includes("{{") && !value.includes("}}")) return true;
  let cursor = 0;
  let found = false;
  while (cursor < value.length) {
    const open = value.indexOf("{{", cursor);
    const close = value.indexOf("}}", cursor);
    if (open === -1) return close === -1;
    if (close !== -1 && close < open) return false;
    const end = value.indexOf("}}", open + 2);
    if (end === -1) return false;
    const inner = value.slice(open + 2, end).trim();
    if (!inner || inner.includes("{{") || EXPRESSION_FORBIDDEN.test(inner)) return false;
    found = true;
    cursor = end + 2;
  }
  return found;
}

function isPureExpression(value: string): boolean {
  const trimmed = value.trim();
  return trimmed.startsWith("{{") && trimmed.endsWith("}}")
    && !trimmed.slice(2, -2).includes("{{")
    && !trimmed.slice(2, -2).includes("}}")
    && isSafeExpressionString(trimmed);
}

export function isSafeLocalImageUrl(value: unknown): string | undefined {
  const url = text(value, 2_000).trim();
  return LOCAL_IMAGE.test(url) ? url : undefined;
}

export function isSafeInternalPath(value: unknown): string | undefined {
  const path = text(value, 500).trim();
  if (!path.startsWith("/") || path.startsWith("//") || path.includes("\\")) return undefined;
  for (let i = 0; i < path.length; i += 1) {
    if (path.charCodeAt(i) < 32) return undefined;
  }
  return path;
}

export function isSafeExternalUrl(value: unknown): string | undefined {
  const href = text(value, 2_000).trim();
  try {
    const url = new URL(href);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return undefined;
    const host = url.hostname.toLowerCase();
    // 与后端 _validate_public_http_url_syntax 同向(2026-12-03 审查 F-1):
    // 流式草稿阶段前端是唯一把关, 禁单段主机名/localhost 系/内网与链路本地
    // 地址, 防预览卡片把内网拓扑暴露为可点链接。终态仍由后端 normalize 复核。
    if ((!host.includes(".") && !host.startsWith("[")) || host === "localhost" || host.endsWith(".localhost")
        || host.endsWith(".local") || host.endsWith(".internal")) {
      return undefined;
    }
    if (/^(\d{1,3})(\.\d{1,3}){3}$/.test(host)) {
      const [a, b, c] = host.split(".").map(Number);
      const private_ = a === 0 || a === 10 || a === 127 || a >= 224
          || (a === 169 && b === 254)
          || (a === 172 && b >= 16 && b <= 31)
          || (a === 192 && b === 168)
          || (a === 100 && b >= 64 && b <= 127)
          || (a === 198 && (b === 18 || b === 19))
          || (a === 192 && b === 0 && c === 2);
      if (private_) return undefined;
    }
    if (host.startsWith("[") && host.endsWith("]")) {
      const inner = host.slice(1, -1).toLowerCase();
      // IPv4-mapped 一律拒绝: URL 构造器会把它归一化为 hex 形态(::ffff:c0a8:101),
      // 合法公网链接几乎不会使用该字面量(2026-12-03 审查 F-1)。
      if (inner.startsWith("::ffff:") || inner === "::1" || inner === "::"
          || /^(\d{1,3})(\.\d{1,3}){3}$/.test(inner)
          || inner.startsWith("fc") || inner.startsWith("fd") || inner.startsWith("fe80")) {
        return undefined;
      }
    }
    return url.href;
  } catch {
    return undefined;
  }
}

function localImageOrExpr(value: unknown): string | undefined {
  const raw = text(value, 2_000).trim();
  if (!raw) return undefined;
  if (raw.includes("{{") || raw.includes("}}")) return isPureExpression(raw) ? raw : undefined;
  return isSafeLocalImageUrl(raw);
}

function internalPathOrExpr(value: unknown): string | undefined {
  const raw = text(value, 500).trim();
  if (!raw) return undefined;
  if (raw.includes("{{") || raw.includes("}}")) {
    if (!isSafeExpressionString(raw)) return undefined;
    if (isPureExpression(raw)) return raw;
    return isSafeInternalPath(raw);
  }
  return isSafeInternalPath(raw);
}

function externalUrlOrExpr(value: unknown): string | undefined {
  const raw = text(value, 2_000).trim();
  if (!raw) return undefined;
  if (raw.includes("{{") || raw.includes("}}")) {
    if (!isSafeExpressionString(raw)) return undefined;
    if (isPureExpression(raw)) return raw;
    const prefix = raw.slice(0, raw.indexOf("{{"));
    if (!prefix.startsWith("http://") && !prefix.startsWith("https://")) return undefined;
    try {
      const parsed = new URL(prefix);
      if (!["http:", "https:"].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) {
        return undefined;
      }
      return raw;
    } catch {
      return undefined;
    }
  }
  return isSafeExternalUrl(raw);
}

function safeValue(value: unknown, depth = 0): AgentUiValue {
  if (depth > 8) return null;
  if (value === null || typeof value === "boolean" || typeof value === "number") return value;
  if (typeof value === "string") return value.slice(0, 8_000);
  if (Array.isArray(value)) return value.slice(0, MAX_AGENT_UI_ITEMS).map(item => safeValue(item, depth + 1));
  const source = record(value);
  return Object.fromEntries(
    Object.entries(source).slice(0, 80).map(([key, item]) => [key.slice(0, 80), safeValue(item, depth + 1)]),
  );
}

export function normalizeAgentUiAction(value: unknown): AgentUiAction | undefined {
  const source = record(value);
  const type = text(source.type, 24) as AgentUiAction["type"];
  if (!ACTION_TYPES.has(type)) return undefined;
  const label = text(source.label, 80).trim();
  const base = label ? { label } : {};
  if (type === "navigate") {
    const path = internalPathOrExpr(source.path);
    return path ? { type, path, ...base } : undefined;
  }
  if (type === "external") {
    const href = externalUrlOrExpr(source.href);
    return href ? { type, href, ...base } : undefined;
  }
  if (type === "send") {
    const message = text(source.message, 1_000).trim();
    return message && isSafeExpressionString(message) ? { type, message, ...base } : undefined;
  }
  if (type === "copy") {
    const copyText = text(source.text, 2_000).trim();
    return copyText && isSafeExpressionString(copyText) ? { type, text: copyText, ...base } : undefined;
  }
  const updates = record(source.updates);
  const safe: Record<string, AgentUiValue> = {};
  for (const [key, item] of Object.entries(updates).slice(0, 16)) {
    if (!isSafeStatePath(key)) continue;
    const cleaned = safeValue(item);
    if (typeof cleaned === "string" && !isSafeExpressionString(cleaned)) continue;
    safe[key] = cleaned;
  }
  return Object.keys(safe).length ? { type, updates: safe, ...base } : undefined;
}

function safeNode(value: unknown, depth: number, counter: { value: number }): AgentUiNode | undefined {
  if (depth > MAX_AGENT_UI_DEPTH || counter.value >= MAX_AGENT_UI_NODES) return undefined;
  const source = record(value);
  const type = text(source.type, 24);
  if (!NODE_TYPES.has(type)) return undefined;
  counter.value += 1;
  const props: Record<string, AgentUiValue> = {};
  for (const [rawKey, item] of Object.entries(record(source.props)).slice(0, 100)) {
    const key = rawKey.slice(0, 60);
    if (["html", "dangerouslySetInnerHTML", "onClick", "srcSet"].includes(key)) continue;
    if (["src", "poster"].includes(key)) {
      const url = localImageOrExpr(item);
      if (url) props[key] = url;
    } else {
      const cleaned = safeValue(item);
      if (typeof cleaned === "string" && !isSafeExpressionString(cleaned)) {
        props[key] = "";
      } else {
        props[key] = cleaned;
      }
    }
  }
  if (type === "html") {
    props.html = "";
    props.height = typeof props.height === "number" ? Math.max(160, Math.min(900, props.height)) : 360;
  }
  const node: AgentUiNode = { id: text(source.id, 80) || `n${counter.value}`, type, props };
  const bind = text(source.bind, 160);
  if (isSafeStatePath(bind)) node.bind = bind;
  const action = normalizeAgentUiAction(source.action);
  if (action) node.action = action;
  const each = record(source.each);
  if (
    typeof each.items === "string"
    && isSafeExpressionString(each.items)
    && typeof each.as === "string"
    && isSafeStatePath(each.as)
    && !each.as.includes(".")
  ) {
    node.each = { items: each.items.slice(0, 1_200), as: each.as };
  }
  if (Array.isArray(source.children)) {
    const children = source.children
      .slice(0, MAX_AGENT_UI_NODES)
      .map(child => safeNode(child, depth + 1, counter))
      .filter((child): child is AgentUiNode => !!child);
    if (children.length) node.children = children;
  }
  return node;
}

export function normalizeAgentUiDocument(value: unknown): AgentUiDocument | undefined {
  const source = record(value);
  if (Number(source.version ?? 1) !== AGENT_UI_PROTOCOL_VERSION) return undefined;
  const root = safeNode(source.root, 0, { value: 0 });
  if (!root) return undefined;
  const document: AgentUiDocument = { version: 1, root };
  const title = text(source.title, 160);
  if (title) document.title = title;
  if (source.state && typeof source.state === "object" && !Array.isArray(source.state)) {
    document.state = safeValue(source.state) as Record<string, AgentUiValue>;
  }
  return document;
}
