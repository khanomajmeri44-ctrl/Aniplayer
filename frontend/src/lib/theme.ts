// 全平台统一主题系统（与安卓端 ui/theme/Theme.kt + ThemeAgent.kt 同源移植）：
// 12 套预设调色板 + 小寻生成的自定义配色 + 液态玻璃材质开关，按账号持久化。
// 颜色经 CSS 自定义属性注入文档根节点，全站令牌动态跟随。

import { endpoints } from "./api";
import { clientActionKey } from "./actionKey";
import { tNow, type MessageKey } from "../i18n";

export type ThemeMode = "light" | "dark" | "auto";
export type ThemeShadowStrength = "none" | "soft" | "medium" | "strong";

export interface ThemePaletteSpec {
  name: string;
  primary: string;
  primaryStrong: string;
  primaryText: string;
  primaryDeep: string;
  info: string;
  onPrimary: string;
  /** 可选：明暗风格（light/dark/auto）；指定 dark 时自动启用暗色表面体系。 */
  mode?: ThemeMode;
  /** 可选：自定义页面底色（如 Claude 暖米白 #FAF9F5、暗色影院 #0E1117）。 */
  bg?: string;
  /** 可选：页面氛围光晕色（用于顶部/侧边径向渐变光晕）。 */
  bgGradient?: string;
  /** 可选：自定义卡片/侧栏表面色（如 #F0EEE6）。 */
  surface?: string;
  /** 可选：次级表面色（代码块、输入框、内嵌面板底色）。 */
  surfaceAlt?: string;
  /** 可选：自定义正文主文字色（如 #29261B）。 */
  ink?: string;
  /** 可选：自定义次要文字色（如 #6B6558）。 */
  muted?: string;
  /** 可选：卡片/控件边框与分割线色。 */
  border?: string;
  /** 可选：顶栏/底栏/TV 侧边栏导航底色。 */
  navBg?: string;
  /** 可选：导航选中态胶囊/指示条颜色。 */
  navActive?: string;
  /** 可选：主按钮背景色（默认沿用 primary）。 */
  buttonBg?: string;
  /** 可选：主按钮文字色（自动对比度兜底）。 */
  buttonText?: string;
  /** 可选：小寻对话页用户气泡背景色。 */
  chatUserBg?: string;
  /** 可选：小寻对话页助手主面板/卡片底色。 */
  chatAssistantBg?: string;
  /** 可选：卡片圆角（4-32px）。 */
  cardRadius?: number;
  /** 可选：按钮与胶囊圆角（4-999px）。 */
  buttonRadius?: number;
  /** 可选：描边粗细（0-2.5px）。 */
  borderWidth?: number;
  /** 可选：阴影层次强度（none/soft/medium/strong）。 */
  shadowStrength?: ThemeShadowStrength;
  /** 可选：页面氛围光晕强度（0-1）。 */
  glowStrength?: number;
  /** 可选：联动液态玻璃材质开关。 */
  glass?: boolean;
  /** 可选：Android TV 遥控器焦点框颜色。 */
  tvFocusColor?: string;
  /** 可选：Android TV 焦点外发光颜色。 */
  tvFocusGlow?: string;
  /** 可选：Android TV 焦点框宽度（2-5dp）。 */
  tvFocusWidth?: number;
  /** 可选：Android TV 焦点缩放倍率（1.01-1.08）。 */
  tvFocusScale?: number;
  /** 可选：Android TV 首屏横幅渐变遮罩色。 */
  tvHeroScrim?: string;
  /** 可选：Android TV 展开侧栏专属底色。 */
  tvSidebarBg?: string;
  /** 可选：配套官方启动图/logo 变体 key（12 套内置色系之一）。 */
  splashKey?: string;
}

/** 语义状态色与中性色：与主题无关，保持固定（安卓端同款定值）。 */
export const STATUS_COLORS = {
  scoreOrange: "#ff8f43",
  statusLanded: "#00aeec",
  statusDownloading: "#2ac079",
  statusMissing: "#ee6595",
  statusUpcoming: "#9aa6b5",
} as const;

function hexToRgb(value: string): [number, number, number] | null {
  const text = value.trim().replace(/^#/, "");
  const matched = /^[0-9a-f]{6}$/i.test(text) ? text : null;
  if (!matched) return null;
  return [parseInt(matched.slice(0, 2), 16), parseInt(matched.slice(2, 4), 16), parseInt(matched.slice(4, 6), 16)];
}

function rgbToHex(rgb: [number, number, number]): string {
  return `#${rgb.map((channel) => Math.max(0, Math.min(255, Math.round(channel))).toString(16).padStart(2, "0")).join("")}`;
}

/** 向黑色按比例收缩（等价 Compose lerp(color, Black, fraction)）。 */
function shade(hex: string, fraction: number): string {
  const rgb = hexToRgb(hex);
  if (!rgb) return hex;
  return rgbToHex(rgb.map((channel) => channel * (1 - fraction)) as [number, number, number]);
}

/** Compose Color.luminance 同源公式：sRGB 线性化后按 0.2126/0.7152/0.0722 加权。 */
export function relativeLuminance(hex: string): number {
  const rgb = hexToRgb(hex);
  if (!rgb) return 0;
  const linear = rgb.map((channel) => {
    const normalized = channel / 255;
    return normalized <= 0.03928 ? normalized / 12.92 : Math.pow((normalized + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}

function onPrimaryFor(primary: string): string {
  return relativeLuminance(primary) > 0.45 ? "#14181c" : "#ffffff";
}

export interface ThemePaletteEntry extends ThemePaletteSpec {
  /** 持久化/启动图 key（小写枚举名；AI 自定义主题无 key）。 */
  key: string;
  /** 预设名的消息键：name 是持久化/匹配用的规范值（persistTheme 按 name 找回 key、
   * 自定义主题快照含 name），保持中文原样；展示一律走 nameKey 经 t() 解析。 */
  nameKey: MessageKey;
}

/** 12 套预设调色板：色值与安卓端 ThemePalette 枚举逐一相同。 */
export const THEME_PALETTES: ThemePaletteEntry[] = [
  { key: "blue", name: "淡蓝", nameKey: "set.theme.name.blue", primary: "#5ab8f0", primaryStrong: "#42a5e0", primaryText: "#2e8fc7", primaryDeep: "#2378ae", info: "#00aeec", onPrimary: "#ffffff" },
  { key: "pink", name: "樱粉", nameKey: "set.theme.name.pink", primary: "#f27ba4", primaryStrong: "#e0598a", primaryText: "#c13f6c", primaryDeep: "#9e2a52", info: "#e85d8a", onPrimary: "#ffffff" },
  { key: "mint", name: "薄荷", nameKey: "set.theme.name.mint", primary: "#4dbfa0", primaryStrong: "#33a787", primaryText: "#1f8a70", primaryDeep: "#14684f", info: "#2ac079", onPrimary: "#ffffff" },
  { key: "orange", name: "暖橙", nameKey: "set.theme.name.orange", primary: "#f79a4b", primaryStrong: "#e07e2b", primaryText: "#c06412", primaryDeep: "#964b08", info: "#ff8f43", onPrimary: "#ffffff" },
  { key: "violet", name: "紫罗兰", nameKey: "set.theme.name.violet", primary: "#9c82f2", primaryStrong: "#7f64e4", primaryText: "#6748c6", primaryDeep: "#4f359e", info: "#8f7bee", onPrimary: "#ffffff" },
  { key: "rose", name: "绯红", nameKey: "set.theme.name.rose", primary: "#e96a63", primaryStrong: "#d24a43", primaryText: "#b2322c", primaryDeep: "#8c211c", info: "#ee7e78", onPrimary: "#ffffff" },
  { key: "cyan", name: "青碧", nameKey: "set.theme.name.cyan", primary: "#3fb8c4", primaryStrong: "#2a9da9", primaryText: "#187f8b", primaryDeep: "#0e626c", info: "#22b8c4", onPrimary: "#ffffff" },
  { key: "amber", name: "琥珀", nameKey: "set.theme.name.amber", primary: "#e5b13c", primaryStrong: "#cc971f", primaryText: "#a8790d", primaryDeep: "#835f06", info: "#dca81e", onPrimary: "#3d2e00" },
  { key: "indigo", name: "靛蓝", nameKey: "set.theme.name.indigo", primary: "#6e7be2", primaryStrong: "#5560cf", primaryText: "#4147b3", primaryDeep: "#31368f", info: "#808ae8", onPrimary: "#ffffff" },
  { key: "olive", name: "橄榄", nameKey: "set.theme.name.olive", primary: "#9cb257", primaryStrong: "#849c3c", primaryText: "#6a8029", primaryDeep: "#526418", info: "#aec468", onPrimary: "#2c3305" },
  { key: "slate", name: "石墨", nameKey: "set.theme.name.slate", primary: "#8c9aab", primaryStrong: "#74879c", primaryText: "#5c708a", primaryDeep: "#475974", info: "#9faab8", onPrimary: "#ffffff" },
  { key: "lime", name: "青柠", nameKey: "set.theme.name.lime", primary: "#a4ce4e", primaryStrong: "#8db738", primaryText: "#739827", primaryDeep: "#5a7a1a", info: "#b4d65e", onPrimary: "#27330a" },
];

/** 由主色派生其余层级（AI 只需给出主色，其余自动生成协调的深浅）。 */
export function derivePaletteSpec(name: string, primary: string): ThemePaletteSpec {
  return {
    name,
    primary,
    primaryStrong: shade(primary, 0.12),
    primaryText: shade(primary, 0.32),
    primaryDeep: shade(primary, 0.5),
    info: primary,
    onPrimary: onPrimaryFor(primary),
  };
}

function contrastRatio(hexA: string, hexB: string): number {
  const a = relativeLuminance(hexA);
  const b = relativeLuminance(hexB);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

function readableInkFor(bgHex: string, preferred?: string): string {
  const candidate = preferred ? parseHexColor(preferred) : null;
  if (candidate && contrastRatio(candidate, bgHex) >= 4.5) return candidate;
  return relativeLuminance(bgHex) > 0.35 ? "#18191c" : "#f2f4f8";
}

function readableMutedFor(bgHex: string, preferred?: string): string {
  const candidate = preferred ? parseHexColor(preferred) : null;
  if (candidate && contrastRatio(candidate, bgHex) >= 3.0) return candidate;
  return relativeLuminance(bgHex) > 0.35 ? "#66707c" : "#a8b2bf";
}

function mixColors(hexA: string, hexB: string, weightB: number): string {
  const a = hexToRgb(hexA);
  const b = hexToRgb(hexB);
  if (!a || !b) return hexA;
  const t = Math.max(0, Math.min(1, weightB));
  return rgbToHex([
    a[0] + (b[0] - a[0]) * t,
    a[1] + (b[1] - a[1]) * t,
    a[2] + (b[2] - a[2]) * t,
  ]);
}

function clampNumber(value: unknown, min: number, max: number): number | undefined {
  const num = typeof value === "number" ? value : (typeof value === "string" && value.trim() ? Number(value) : NaN);
  if (!Number.isFinite(num)) return undefined;
  return Math.round(Math.max(min, Math.min(max, num)) * 100) / 100;
}

function parseBoolOption(value: unknown): boolean | undefined {
  if (typeof value === "boolean") return value;
  if (typeof value === "string") {
    const low = value.trim().toLowerCase();
    if (low === "true" || low === "on" || low === "1") return true;
    if (low === "false" || low === "off" || low === "0") return false;
  }
  return undefined;
}

function parseModeOption(value: unknown): ThemeMode | undefined {
  if (typeof value !== "string") return undefined;
  const low = value.trim().toLowerCase();
  if (low === "light" || low === "dark" || low === "auto") return low;
  return undefined;
}

function parseShadowOption(value: unknown): ThemeShadowStrength | undefined {
  if (typeof value !== "string") return undefined;
  const low = value.trim().toLowerCase();
  if (low === "none" || low === "soft" || low === "medium" || low === "strong") return low;
  return undefined;
}

function buildSpecFromJson(
  name: string,
  primary: string,
  fields: {
    strong?: string;
    text?: string;
    deep?: string;
    info?: string;
    mode?: ThemeMode;
    bg?: string;
    bgGradient?: string;
    surface?: string;
    surfaceAlt?: string;
    ink?: string;
    muted?: string;
    border?: string;
    navBg?: string;
    navActive?: string;
    buttonBg?: string;
    buttonText?: string;
    chatUserBg?: string;
    chatAssistantBg?: string;
    cardRadius?: number;
    buttonRadius?: number;
    borderWidth?: number;
    shadowStrength?: ThemeShadowStrength;
    glowStrength?: number;
    glass?: boolean;
    tvFocusColor?: string;
    tvFocusGlow?: string;
    tvFocusWidth?: number;
    tvFocusScale?: number;
    tvHeroScrim?: string;
    tvSidebarBg?: string;
    splashKey?: string;
  },
): ThemePaletteSpec {
  const normalized = parseHexColor(primary);
  if (!normalized) throw new Error("invalid primary");
  const optHex = (val?: string) => (val ? parseHexColor(val) || undefined : undefined);
  const bg = optHex(fields.bg);
  const bgGradient = optHex(fields.bgGradient);
  const surface = optHex(fields.surface);
  const surfaceAlt = optHex(fields.surfaceAlt);
  const ink = optHex(fields.ink);
  const muted = optHex(fields.muted);
  const border = optHex(fields.border);
  const navBg = optHex(fields.navBg);
  const navActive = optHex(fields.navActive);
  const buttonBg = optHex(fields.buttonBg);
  const buttonText = optHex(fields.buttonText);
  const chatUserBg = optHex(fields.chatUserBg);
  const chatAssistantBg = optHex(fields.chatAssistantBg);
  const tvFocusColor = optHex(fields.tvFocusColor);
  const tvFocusGlow = optHex(fields.tvFocusGlow);
  const tvHeroScrim = optHex(fields.tvHeroScrim);
  const tvSidebarBg = optHex(fields.tvSidebarBg);
  const splashKey = fields.splashKey && OFFICIAL_SPLASH_KEYS.has(fields.splashKey) ? fields.splashKey : undefined;
  return {
    name,
    primary: normalized,
    primaryStrong: optHex(fields.strong) || shade(normalized, 0.12),
    primaryText: optHex(fields.text) || shade(normalized, 0.32),
    primaryDeep: optHex(fields.deep) || shade(normalized, 0.5),
    info: optHex(fields.info) || normalized,
    onPrimary: onPrimaryFor(normalized),
    ...(fields.mode ? { mode: fields.mode } : {}),
    ...(bg ? { bg } : {}),
    ...(bgGradient ? { bgGradient } : {}),
    ...(surface ? { surface } : {}),
    ...(surfaceAlt ? { surfaceAlt } : {}),
    ...(ink ? { ink } : {}),
    ...(muted ? { muted } : {}),
    ...(border ? { border } : {}),
    ...(navBg ? { navBg } : {}),
    ...(navActive ? { navActive } : {}),
    ...(buttonBg ? { buttonBg } : {}),
    ...(buttonText ? { buttonText } : {}),
    ...(chatUserBg ? { chatUserBg } : {}),
    ...(chatAssistantBg ? { chatAssistantBg } : {}),
    ...(fields.cardRadius !== undefined ? { cardRadius: fields.cardRadius } : {}),
    ...(fields.buttonRadius !== undefined ? { buttonRadius: fields.buttonRadius } : {}),
    ...(fields.borderWidth !== undefined ? { borderWidth: fields.borderWidth } : {}),
    ...(fields.shadowStrength ? { shadowStrength: fields.shadowStrength } : {}),
    ...(fields.glowStrength !== undefined ? { glowStrength: fields.glowStrength } : {}),
    ...(fields.glass !== undefined ? { glass: fields.glass } : {}),
    ...(tvFocusColor ? { tvFocusColor } : {}),
    ...(tvFocusGlow ? { tvFocusGlow } : {}),
    ...(fields.tvFocusWidth !== undefined ? { tvFocusWidth: fields.tvFocusWidth } : {}),
    ...(fields.tvFocusScale !== undefined ? { tvFocusScale: fields.tvFocusScale } : {}),
    ...(tvHeroScrim ? { tvHeroScrim } : {}),
    ...(tvSidebarBg ? { tvSidebarBg } : {}),
    ...(splashKey ? { splashKey } : {}),
  };
}

export function parseHexColor(value: string): string | null {
  const text = (value || "").trim().replace(/^#/, "");
  if (/^[0-9a-f]{6}$/i.test(text)) return `#${text.toLowerCase()}`;
  if (/^[0-9a-f]{3}$/i.test(text)) return `#${text.split("").map((c) => c + c).join("").toLowerCase()}`;
  return null;
}

const OFFICIAL_SPLASH_KEYS = new Set(THEME_PALETTES.map((entry) => entry.key));
const KNOWN_BUILTIN_FONTS = new Set(["default", "dengxian", "rounded", "yahei", "fangsong", "childfun", "xiaolai", "yozai"]);

const RUNNING_THEME_STATES = new Set(["queued", "planning", "researching", "composing"]);
const HEX_COLOR = /#[0-9a-f]{6}\b/gi;

const THEME_PROMPT_SUFFIX =
  "请生成一套动画播放器应用的浅色主题强调色配色，只返回一行 JSON，不要任何解释或代码块标记，格式：" +
  '{"name":"不超过4个字的主题名","primary":"#RRGGBB","strong":"#RRGGBB",' +
  '"text":"#RRGGBB","deep":"#RRGGBB","info":"#RRGGBB"}。' +
  "primary 为应用主强调色，strong 为其按压加深色，text 为浅底上的强调文字色，" +
  "deep 为高对比文本色，info 为信息链接色。";

export function buildThemePrompt(description: string): string {
  return `你是应用主题配色设计师。用户想要的主题感觉：「${description}」。${THEME_PROMPT_SUFFIX}`;
}

export type ThemeGenResult = { ok: true; spec: ThemePaletteSpec } | { ok: false; message: string };

/** 小寻回复 → 配色：优先 JSON（支持多花括号扫描 + 缺省层级自动派生），其次表格/角色列表/CSS 变量。 */
/** 字体契约: 回复中「字体: id」行（或正文提及已知内建字体 id）→ 界面字体 id；缺省不改变当前字体。 */
export function chatFontContract(reply: string): string | undefined {
  const text = String(reply || "");
  let font: string | undefined;
  for (const match of text.matchAll(/字体[:：]\s*[*`]*([A-Za-z0-9_-]{1,48})[*`]*/g)) {
    if (UI_FONT_ID.test(match[1])) font = match[1];
  }
  if (font) return font;
  // 自然语言回退: 模型偶发写成「字体方面…搭 **dengxian**」而非标准「字体：dengxian」行。
  for (const line of text.split("\n")) {
    if (!/字体/.test(line)) continue;
    for (const match of line.matchAll(/(?<![A-Za-z0-9_-])(dengxian|rounded|yahei|fangsong|childfun|xiaolai|yozai)(?![A-Za-z0-9_-])/gi)) {
      const candidate = match[1].toLowerCase();
      if (KNOWN_BUILTIN_FONTS.has(candidate)) return candidate;
    }
  }
  return undefined;
}

/** 启动图契约: 回复中「启动图：<key>」行 → 12 套官方色系 key 之一。 */
export function chatSplashContract(reply: string): string | undefined {
  let splash: string | undefined;
  for (const match of String(reply || "").matchAll(/启动图[:：]\s*[*`]*([a-z]+)[*`]*/gi)) {
    const key = match[1].toLowerCase();
    if (OFFICIAL_SPLASH_KEYS.has(key)) splash = key;
  }
  return splash;
}

/** 从正文补充提取背景/卡片底色（仅在已识别到主题主色后作为可选增强，绝不单独触发主题识别）。 */
function extractProseSurfaceHints(reply: string): { bg?: string; surface?: string; ink?: string; muted?: string } {
  const hints: { bg?: string; surface?: string; ink?: string; muted?: string } = {};
  for (const line of String(reply || "").split("\n")) {
    if (line.trimStart().startsWith("{")) continue;
    const hexes = [...line.matchAll(HEX_COLOR)].map((m) => parseHexColor(m[0])).filter((h): h is string => !!h);
    if (!hexes.length) continue;
    if (!hints.bg && /(?:页面底|主背景|背景色|底色|背景为|背景是|背景[:：])/.test(line)) hints.bg = hexes[0];
    if (!hints.surface && /(?:卡片底|卡片色|侧栏|表面色|容器底)/.test(line)) hints.surface = hexes[0];
    if (!hints.ink && /(?:正文文字|正文墨色|主文字|标题正文)/.test(line)) hints.ink = hexes[0];
    if (!hints.muted && /(?:次要文字|次要灰|辅助文字|说明文字)/.test(line)) hints.muted = hexes[0];
  }
  return hints;
}

/** 扫描回复中全部平衡的 `{...}` JSON 候选及其字符区间，避免多段花括号导致 indexOf..lastIndexOf 崩溃。 */
function extractJsonCandidateSpans(reply: string): Array<{ start: number; end: number; json: Record<string, unknown> }> {
  const results: Array<{ start: number; end: number; json: Record<string, unknown> }> = [];
  const text = String(reply || "");
  let depth = 0;
  let start = -1;
  let inString = false;
  let escaped = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === "\"") {
        inString = false;
      }
      continue;
    }
    if (ch === "\"") {
      inString = true;
      continue;
    }
    if (ch === "{") {
      if (depth === 0) start = i;
      depth += 1;
    } else if (ch === "}") {
      if (depth > 0) {
        depth -= 1;
        if (depth === 0 && start >= 0) {
          try {
            const parsed = JSON.parse(text.slice(start, i + 1));
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
              results.push({ start, end: i + 1, json: parsed as Record<string, unknown> });
            }
          } catch {
            // 忽略非 JSON 花括号片段。
          }
          start = -1;
        }
      }
    }
  }
  return results;
}

function extractJsonCandidates(reply: string): Record<string, unknown>[] {
  return extractJsonCandidateSpans(reply).map((entry) => entry.json);
}

function strField(obj: Record<string, unknown>, ...keys: string[]): string {
  for (const key of keys) {
    const val = obj[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "";
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function parseJsonThemeObject(reply: string): ChatThemeResult | null {
  const proseHints = extractProseSurfaceHints(reply);
  for (const json of extractJsonCandidates(reply)) {
    const primary = parseHexColor(strField(json, "primary"));
    if (!primary) continue;
    const name = strField(json, "name").slice(0, 8) || tNow("set.theme.customName");
    const tvObj = asRecord(json.tv);
    const chromeObj = asRecord(json.chrome);
    const chatObj = asRecord(json.chat);
    const jsonFont = strField(json, "font");
    const font = UI_FONT_ID.test(jsonFont) ? jsonFont : chatFontContract(reply);
    const fontScale = clampNumber(json.fontScale ?? json.font_scale, 0.85, 1.3);
    const jsonSplash = strField(json, "splash", "splashKey").toLowerCase();
    const splashKey = OFFICIAL_SPLASH_KEYS.has(jsonSplash) ? jsonSplash : chatSplashContract(reply);
    const bg = parseHexColor(strField(json, "bg", "background")) || proseHints.bg;
    const surface = parseHexColor(strField(json, "surface", "card")) || proseHints.surface;
    const ink = parseHexColor(strField(json, "ink", "bodyText")) || proseHints.ink;
    const muted = parseHexColor(strField(json, "muted", "textMuted")) || proseHints.muted;
    const glass = parseBoolOption(json.glass ?? chromeObj.glass);
    const mode = parseModeOption(json.mode ?? json.appearance);
    const cardRadius = clampNumber(json.cardRadius ?? json.card_radius ?? chromeObj.cardRadius ?? json.radius, 4, 32);
    const buttonRadius = clampNumber(json.buttonRadius ?? json.button_radius ?? chromeObj.buttonRadius, 4, 999);
    const borderWidth = clampNumber(json.borderWidth ?? json.border_width ?? chromeObj.borderWidth, 0, 2.5);
    const shadowStrength = parseShadowOption(json.shadowStrength ?? json.shadow_strength ?? chromeObj.shadowStrength ?? json.shadow);
    const glowStrength = clampNumber(json.glowStrength ?? json.glow_strength ?? chromeObj.glowStrength, 0, 1);
    const tvFocusWidth = clampNumber(json.tvFocusWidth ?? json.tv_focus_width ?? tvObj.focusWidth ?? tvObj.focus_width, 2, 5);
    const tvFocusScale = clampNumber(json.tvFocusScale ?? json.tv_focus_scale ?? tvObj.focusScale ?? tvObj.focus_scale, 1.01, 1.08);
    return {
      spec: buildSpecFromJson(name, primary, {
        strong: strField(json, "strong"),
        text: strField(json, "text"),
        deep: strField(json, "deep"),
        info: strField(json, "info"),
        mode,
        bg,
        bgGradient: strField(json, "bgGradient", "bg_gradient", "glow"),
        surface,
        surfaceAlt: strField(json, "surfaceAlt", "surface_alt", "surfaceSoft"),
        ink,
        muted,
        border: strField(json, "border", "outline") || strField(chromeObj, "border"),
        navBg: strField(json, "navBg", "nav_bg", "headerBg") || strField(chromeObj, "navBg", "nav_bg"),
        navActive: strField(json, "navActive", "nav_active") || strField(chromeObj, "navActive", "nav_active"),
        buttonBg: strField(json, "buttonBg", "button_bg") || strField(chromeObj, "buttonBg"),
        buttonText: strField(json, "buttonText", "button_text") || strField(chromeObj, "buttonText"),
        chatUserBg: strField(json, "chatUserBg", "chat_user_bg") || strField(chatObj, "userBg", "user_bg"),
        chatAssistantBg: strField(json, "chatAssistantBg", "chat_assistant_bg") || strField(chatObj, "assistantBg", "assistant_bg"),
        cardRadius,
        buttonRadius,
        borderWidth,
        shadowStrength,
        glowStrength,
        glass,
        tvFocusColor: strField(json, "tvFocusColor", "tv_focus_color") || strField(tvObj, "focusColor", "focus_color"),
        tvFocusGlow: strField(json, "tvFocusGlow", "tv_focus_glow") || strField(tvObj, "focusGlow", "focus_glow"),
        tvFocusWidth,
        tvFocusScale,
        tvHeroScrim: strField(json, "tvHeroScrim", "tv_hero_scrim") || strField(tvObj, "heroScrim", "hero_scrim"),
        tvSidebarBg: strField(json, "tvSidebarBg", "tv_sidebar_bg") || strField(tvObj, "sidebarBg", "sidebar_bg"),
        splashKey,
      }),
      font,
      fontScale,
      glass,
      splashKey,
    };
  }
  return null;
}

/** 从 CSS 变量清单/代码块解析主题: --accent/--primary/--brand/--main → 主强调,
 * --accent-hover/-strong → 按压深阶, --accent-text → 强调文字, --info/--link → 信息,
 * --bg/--background → 页面底色, --surface/--card → 表面色, --text/--ink → 正文。
 * 必须识别出主强调色才认(背景色保护): 否则返回 null, 不盲抓首个十六进制色
 * (那通常是 --bg, 应用后整站发白). */
export function parseCssVariables(reply: string): ChatThemeResult | null {
  const values: Record<string, string> = {};
  for (const match of String(reply || "").matchAll(/--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})/g)) {
    const key = match[1].toLowerCase();
    if (!(key in values)) values[key] = match[2];
  }
  const pick = (...names: string[]): string | null => {
    for (const name of names) {
      const hex = parseHexColor(values[name] || "");
      if (hex) return hex;
    }
    return null;
  };
  const primary = pick("accent", "primary", "brand", "main");
  if (!primary) return null;
  const strong = pick("accent-hover", "accent-strong", "primary-strong");
  const accentText = pick("accent-text", "primary-text");
  const ink = pick("ink", "text", "foreground");
  const muted = pick("text-muted", "muted", "text-secondary");
  const bg = pick("bg", "background", "page-bg");
  const surface = pick("surface", "card", "panel");
  const info = pick("info", "link");
  const splashKey = chatSplashContract(reply);
  return {
    spec: buildSpecFromJson(tNow("set.theme.customName"), primary, {
      strong: strong || undefined,
      text: accentText || ink || undefined,
      info: info || undefined,
      bg: bg || undefined,
      surface: surface || undefined,
      ink: ink || undefined,
      muted: muted || undefined,
      splashKey,
    }),
    font: chatFontContract(reply),
    splashKey,
  };
}

function parseBulletListTheme(reply: string): ChatThemeResult | null {
  const lines = String(reply || "").split("\n").filter((line) => /^\s*[-*•]\s+/.test(line));
  if (lines.length < 2) return null;
  const pickLine = (preferred: RegExp[]): string | null => {
    for (const line of lines) {
      if (!preferred.some((pattern) => pattern.test(line))) continue;
      const match = line.match(HEX_COLOR);
      if (match) return parseHexColor(match[0]);
    }
    return null;
  };
  const primary = pickLine([/主强调/, /主色/, /主题色/, /强调色/]);
  if (!primary) return null;
  const strong = pickLine([/深阶/, /按压/]);
  const text = pickLine([/正文/, /文字/, /文本/]);
  const info = pickLine([/辅助/, /信息/, /链接/, /副强调/, /次强调/]);
  const proseHints = extractProseSurfaceHints(reply);
  const splashKey = chatSplashContract(reply);
  return {
    spec: buildSpecFromJson(tNow("set.theme.customName"), primary, {
      strong: strong || undefined,
      text: text || undefined,
      info: info || undefined,
      bg: proseHints.bg,
      surface: proseHints.surface,
      ink: proseHints.ink || text || undefined,
      muted: proseHints.muted,
      splashKey,
    }),
    font: chatFontContract(reply),
    splashKey,
  };
}

function parseTableTheme(reply: string): ChatThemeResult | null {
  const tableRows = reply.split("\n").filter((line) => line.trimStart().startsWith("|"));
  if (tableRows.length < 2) return null;
  // 关键词只看「用途」列(首格), 色值只取其后的单元格: 早期按整行子串匹配会被
  // 说明列文字带偏——「主强调色」不含「主色」子串, 「背景主色」的说明含「深」
  // 字被 exclude 误杀, 概率性解析失败导致主题应用按钮不出现(2026-09-29)。
  const parsedRows = tableRows.map((line) => line.split("|").map((cell) => cell.trim().replace(/`+/g, "")));
  const hexOfRow = (cells: string[]): string | null => {
    for (const cell of cells.slice(1)) {
      const match = cell.match(HEX_COLOR);
      if (match) return match[0];
    }
    return null;
  };
  const labelHex = (preferred: RegExp[], fallback: RegExp[] = []): string | null => {
    let fallbackHex: string | null = null;
    for (const cells of parsedRows) {
      const hex = hexOfRow(cells);
      if (!hex) continue;
      const label = cells[1] || "";
      if (preferred.some((pattern) => pattern.test(label))) return hex;
      if (!fallbackHex && fallback.some((pattern) => pattern.test(label))) fallbackHex = hex;
    }
    return fallbackHex;
  };
  const primaryRaw = labelHex([/主强调/, /^主色/, /强调色/], [/主色/, /主题色/, /强调/]);
  if (!primaryRaw) return null;
  const primary = parseHexColor(primaryRaw) as string;
  const strong = parseHexColor(labelHex([/深阶/, /按压/]) || "");
  const text = parseHexColor(labelHex([/正文/, /文字/, /文本/]) || "");
  const info = parseHexColor(labelHex([/辅助/, /信息/, /链接/, /副强调/, /次强调/]) || "");
  const bg = parseHexColor(labelHex([/背景/, /底色/]) || "");
  const surface = parseHexColor(labelHex([/卡片/, /侧栏/, /表面/, /浅灰底/]) || "");
  const muted = parseHexColor(labelHex([/次要/, /辅助文字/, /说明/]) || "");
  const splashKey = chatSplashContract(reply);
  return {
    spec: buildSpecFromJson(tNow("set.theme.customName"), primary, {
      strong: strong || undefined,
      text: text || undefined,
      info: info || undefined,
      bg: bg || undefined,
      surface: surface || undefined,
      ink: text || undefined,
      muted: muted || undefined,
      splashKey,
    }),
    font: chatFontContract(reply),
    splashKey,
  };
}

export function parseThemeReply(reply: string): ThemeGenResult {
  const fromJson = parseJsonThemeObject(reply);
  if (fromJson) return { ok: true, spec: fromJson.spec };
  // CSS 变量清单兜底: 模型偶发输出 ```css :root{--accent:…}``` 而非契约形态。
  const css = parseCssVariables(reply);
  if (css) return { ok: true, spec: css.spec };
  const table = parseTableTheme(reply);
  if (table) return { ok: true, spec: table.spec };
  const list = parseBulletListTheme(reply);
  if (list) return { ok: true, spec: list.spec };
  const hexes = [...reply.matchAll(HEX_COLOR)].map((match) => match[0]);
  if (hexes.length > 0) {
    return { ok: true, spec: derivePaletteSpec(tNow("set.theme.customName"), parseHexColor(hexes[0]) as string) };
  }
  return { ok: false, message: tNow("set.theme.parseFailed") };
}

export interface ChatThemeResult {
  spec: ThemePaletteSpec;
  /** 搭配的界面字体 id（default/dengxian/rounded/yahei/fangsong/childfun/xiaolai/yozai
   * 或自定义上传字体 id）；缺省表示不改变用户当前字体。 */
  font?: string;
  /** 可选：建议字号缩放（0.85-1.3）。 */
  fontScale?: number;
  /** 可选：建议液态玻璃材质开关。 */
  glass?: boolean;
  /** 配套官方启动图/logo 变体 key（12 套内置色系之一）。 */
  splashKey?: string;
}

const UI_FONT_ID = /^[A-Za-z0-9_-]{1,48}$/;

/**
 * 聊天回复 → 主题（对话内「一键应用」）：优先 JSON（支持多花括号扫描 + 字体/启动图契约），
 * 其次 CSS 变量、markdown 配色表、角色标签列表；都不像则返回 null（普通回复不出按钮）。
 */
export function parseThemeFromChat(reply: string): ChatThemeResult | null {
  const fromJson = parseJsonThemeObject(reply);
  if (fromJson) return fromJson;
  // CSS 变量兜底: 模型偶发把配色写成 ```css :root{--accent:…}```——有主强调色
  // 就认, 没有则不出按钮(背景色保护)。
  const css = parseCssVariables(reply);
  if (css) return css;
  const fromTable = parseTableTheme(reply);
  if (fromTable) return fromTable;
  return parseBulletListTheme(reply);
}

const THEME_CONTRACT_LINE_RE = /^\s*[-*•]?\s*[*`]*(?:启动图|字体)[*`]*\s*[:：]\s*[*`]*[A-Za-z0-9_-]{1,48}[*`]*\s*$/;

/**
 * 隐藏主题设计回复中的机器协议载荷（主题 JSON 块、`启动图：<key>`、`字体：<id>`），
 * 仅保留面向用户的自然语言说明；若剥离后正文为空，则给出简洁引导语配合下方预览卡片展示。
 */
export function stripThemeContractForDisplay(reply: string, parsed?: ChatThemeResult | null): string {
  const theme = parsed === undefined ? parseThemeFromChat(reply) : parsed;
  if (!theme) return reply;
  let text = String(reply || "");
  const spans = extractJsonCandidateSpans(text).filter((entry) => Boolean(parseHexColor(strField(entry.json, "primary"))));
  for (let idx = spans.length - 1; idx >= 0; idx -= 1) {
    let { start, end } = spans[idx];
    const before = text.slice(0, start);
    const after = text.slice(end);
    const fenceOpen = before.match(/```[a-zA-Z0-9_-]*\s*$/);
    const fenceClose = after.match(/^\s*```/);
    if (fenceOpen && fenceClose) {
      start -= fenceOpen[0].length;
      end += fenceClose[0].length;
    }
    text = text.slice(0, start) + text.slice(end);
  }
  const keptLines = text.split("\n").filter((line) => !THEME_CONTRACT_LINE_RE.test(line));
  const cleaned = keptLines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
  if (cleaned) return cleaned;
  return tNow("set.theme.designedForYou", { name: theme.spec.name });
}

export interface ThemeStateSnapshot {
  spec: ThemePaletteSpec;
  /** 当前是否为小寻生成的自定义主题（相对 12 套预设）。 */
  isCustom: boolean;
  liquidGlass: boolean;
  /** 预设调色板 key（小写枚举名，对应 logo/启动图资源命名）；自定义主题为空串。 */
  key: string;
}

/** 各主题色 logo 的主色相/饱和度（采样自图标设计稿，与安卓 AppIconSwitcher.VARIANTS 同源）。 */
const LOGO_VARIANT_HUE_SAT: Array<[string, number, number]> = [
  ["blue", 204, 0.5], ["pink", 340, 0.38], ["mint", 164, 0.43],
  ["orange", 28, 0.51], ["violet", 254, 0.36], ["rose", 4, 0.43],
  ["cyan", 185, 0.48], ["amber", 42, 0.53], ["indigo", 234, 0.39],
  ["olive", 75, 0.38], ["slate", 204, 0.12], ["lime", 79, 0.45],
];

/** 小寻自定义主题的 logo key：按主色的色相+饱和度挑最近的内置变体（近灰→石墨），
 * 与安卓 AppIconSwitcher.nearestKeyFor 同一算法（0.1 饱和差 ≈ 9° 色相差）。 */
export function nearestLogoKeyFor(primaryHex: string): string {
  const rgb = hexToRgb(primaryHex);
  if (!rgb) return "";
  const channels = rgb.map((channel) => channel / 255);
  const max = Math.max(...channels);
  const min = Math.min(...channels);
  const saturation = max === 0 ? 0 : (max - min) / max;
  if (saturation < 0.12) return "slate";
  const delta = max - min;
  let hue = 0;
  if (delta > 0) {
    if (max === channels[0]) hue = ((channels[1] - channels[2]) / delta) % 6;
    else if (max === channels[1]) hue = (channels[2] - channels[0]) / delta + 2;
    else hue = (channels[0] - channels[1]) / delta + 4;
    hue *= 60;
    if (hue < 0) hue += 360;
  }
  let best = "blue";
  let bestDistance = Number.MAX_VALUE;
  for (const [key, variantHue, variantSat] of LOGO_VARIANT_HUE_SAT) {
    const hueDistance = Math.abs(((variantHue - hue + 540) % 360) - 180);
    const distance = hueDistance + Math.abs(variantSat - saturation) * 90;
    if (distance < bestDistance) {
      bestDistance = distance;
      best = key;
    }
  }
  return best;
}

/** 当前主题应使用的 logo 资源 key（static/logo/logo-<key>.png）：
 * 预设 = 自身 key；小寻自定义 = 按主色最近的内置变体（与安卓启动图标同语义）。 */
export function logoKeyOf(snapshot: Pick<ThemeStateSnapshot, "key" | "isCustom" | "spec">): string {
  if (!snapshot.isCustom) return snapshot.key;
  if (snapshot.spec.splashKey && OFFICIAL_SPLASH_KEYS.has(snapshot.spec.splashKey)) return snapshot.spec.splashKey;
  return nearestLogoKeyFor(snapshot.spec.primary);
}

const themeListeners = new Set<() => void>();

let themeState: ThemeStateSnapshot = { spec: THEME_PALETTES[0], isCustom: false, liquidGlass: false, key: "blue" };
let themeUserId = "";
let themeInitializedFor = "";
let themeStorageOverride: Storage | null | undefined;

/** 测试注入：node 环境无 localStorage。 */
export function setThemeStorageForTests(storage: Storage | null): void {
  themeStorageOverride = storage;
}

function themeStorage(): Storage | null {
  if (themeStorageOverride !== undefined) return themeStorageOverride;
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

function persistTheme(userId: string, state: ThemeStateSnapshot | null): void {
  const store = themeStorage();
  if (!store) return;
  try {
    if (!state) {
      store.removeItem(`ab-theme-palette:${userId}`);
      store.removeItem(`ab-theme-custom:${userId}`);
      return;
    }
    if (state.isCustom) {
      store.removeItem(`ab-theme-palette:${userId}`);
      store.setItem(`ab-theme-custom:${userId}`, JSON.stringify(state.spec));
    } else {
      store.removeItem(`ab-theme-custom:${userId}`);
      store.setItem(`ab-theme-palette:${userId}`, THEME_PALETTES.find((entry) => entry.name === state.spec.name)?.key || "");
    }
  } catch {
    // 存储不可用（隐私模式）：主题仅本会话生效。
  }
}

function themeSnapshotEquals(a: ThemeStateSnapshot, b: ThemeStateSnapshot): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** 设备级「上次使用的主题」快照键。启动时（登录前）无法知道账号 id，
 * 每次主题变化都落一份快照，供下个进程首帧前同步恢复。 */
const LAST_THEME_KEY = "ab-theme-last";

function persistLastSnapshot(): void {
  const store = themeStorage();
  if (!store) return;
  try {
    store.setItem(LAST_THEME_KEY, JSON.stringify(themeState));
  } catch {
    // 存储不可用（隐私模式）：跳过，主题退化为仅本会话。
  }
}

export const themeStore = {
  get snapshot(): ThemeStateSnapshot {
    return themeState;
  },

  subscribe(listener: () => void): () => void {
    themeListeners.add(listener);
    return () => themeListeners.delete(listener);
  },

  emit(): void {
    themeListeners.forEach((listener) => listener());
  },

  /** 登录账号变化时调用：载入该账号持久化的主题（安卓端 init 同语义）。 */
  load(userId: string): void {
    themeUserId = userId || "";
    if (themeInitializedFor === themeUserId) return;
    themeInitializedFor = themeUserId;
    let loaded: ThemeStateSnapshot | null = null;
    const store = themeStorage();
    if (store) {
      try {
        const custom = store.getItem(`ab-theme-custom:${userId}`);
        if (custom) {
          const spec = JSON.parse(custom) as ThemePaletteSpec;
          if (spec && typeof spec.primary === "string") loaded = { spec, isCustom: true, liquidGlass: themeState.liquidGlass, key: "" };
        }
        if (!loaded) {
          const key = store.getItem(`ab-theme-palette:${userId}`);
          const preset = THEME_PALETTES.find((entry) => entry.key === key);
          if (preset) loaded = { spec: preset, isCustom: false, liquidGlass: themeState.liquidGlass, key: preset.key };
        }
      } catch {
        loaded = null;
      }
    }
    // 无持久化记录（新账号/未选过主题）回落默认淡蓝。
    loaded = loaded ?? { spec: THEME_PALETTES[0], isCustom: false, liquidGlass: themeState.liquidGlass, key: "blue" };
    if (!themeSnapshotEquals(loaded, themeState)) {
      themeState = loaded;
      applyThemeDocument();
      themeStore.emit();
    }
    persistLastSnapshot();
  },

  /** 选择预设主题：清除自定义，记住预设 key。 */
  selectPalette(key: string): void {
    const preset = THEME_PALETTES.find((entry) => entry.key === key);
    if (!preset) return;
    const next: ThemeStateSnapshot = { spec: preset, isCustom: false, liquidGlass: themeState.liquidGlass, key: preset.key };
    if (themeSnapshotEquals(next, themeState)) return;
    themeState = next;
    persistTheme(themeUserId, next);
    persistLastSnapshot();
    applyThemeDocument();
    themeStore.emit();
  },

  /** 应用自定义主题（小寻生成）：持久化，刷新后保持。 */
  applyCustom(spec: ThemePaletteSpec): void {
    const liquidGlass = spec.glass !== undefined ? spec.glass : themeState.liquidGlass;
    const next: ThemeStateSnapshot = { spec, isCustom: true, liquidGlass, key: "" };
    themeState = next;
    if (spec.glass !== undefined) {
      try {
        themeStorage()?.setItem("ab-theme-glass", liquidGlass ? "1" : "0");
      } catch {
        // 忽略存储失败。
      }
    }
    persistTheme(themeUserId, next);
    persistLastSnapshot();
    applyThemeDocument();
    themeStore.emit();
  },

  setLiquidGlass(enabled: boolean): void {
    const next: ThemeStateSnapshot = { ...themeState, liquidGlass: enabled };
    themeState = next;
    try {
      // 与 loadLiquidGlass 同键：载入发生在登录前的挂载期（App.tsx），
      // 只能读设备级全局键；写成按用户键会让偏好永远读不回来。
      themeStorage()?.setItem("ab-theme-glass", enabled ? "1" : "0");
    } catch {
      // 忽略存储失败。
    }
    persistLastSnapshot();
    applyThemeDocument();
    themeStore.emit();
  },

  /** 载入液态玻璃开关（与调色板无关，进程启动时调用一次）。 */
  loadLiquidGlass(): boolean {
    try {
      themeState = { ...themeState, liquidGlass: themeStorage()?.getItem("ab-theme-glass") === "1" };
    } catch {
      // 忽略。
    }
    applyThemeDocument();
    return themeState.liquidGlass;
  },

  /** 首帧前同步恢复上次会话的主题（main.tsx 渲染前调用）：启动屏/登录页
   * 与上次使用同主题（背景/强调色令牌随之生效），不闪默认蓝。认证解析后
   * load(userId) 再按账号精确校正（换账号登录时主题随后切换）。 */
  loadLastSnapshot(): boolean {
    const store = themeStorage();
    if (!store) return false;
    try {
      const raw = store.getItem(LAST_THEME_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw) as Partial<ThemeStateSnapshot> | null;
      if (!parsed || !parsed.spec || typeof parsed.spec.primary !== "string" || !/^[0-9a-f]{6}$/i.test(parsed.spec.primary.replace(/^#/, ""))) return false;
      const restored: ThemeStateSnapshot = {
        spec: parsed.spec,
        isCustom: parsed.isCustom === true,
        liquidGlass: parsed.liquidGlass === true,
        key: typeof parsed.key === "string" ? parsed.key : "",
      };
      if (themeSnapshotEquals(restored, themeState)) return false;
      themeState = restored;
      applyThemeDocument();
      themeStore.emit();
      return true;
    } catch {
      return false; // 快照损坏按无快照处理，回落默认主题。
    }
  },
};

/** 把当前主题写入文档根节点 CSS 变量 + 液态玻璃类，全站令牌动态跟随。 */
function mixToWhite(hex: string, whiteFraction: number): string {
  const rgb = hexToRgb(hex);
  if (!rgb) return hex;
  return rgbToHex(rgb.map((channel) => channel + (255 - channel) * whiteFraction) as [number, number, number]);
}

export function applyThemeDocument(): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  const {
    primary, primaryStrong, primaryText, primaryDeep, info, onPrimary,
    mode, bg, bgGradient, surface, surfaceAlt, ink, muted, border,
    navBg, navActive, buttonBg, buttonText, chatUserBg, chatAssistantBg,
    cardRadius, buttonRadius, borderWidth, shadowStrength, glowStrength,
    tvFocusColor, tvFocusGlow,
  } = themeState.spec;
  const rgb = hexToRgb(primary);
  const infoRgb = hexToRgb(info);
  const explicitDark = mode === "dark";
  const customBg = (bg ? parseHexColor(bg) : null) || (explicitDark ? "#12151c" : null);
  const customSurface = surface ? parseHexColor(surface) : null;
  const customSurfaceAlt = surfaceAlt ? parseHexColor(surfaceAlt) : null;
  // 浅色洗底: 无自定义底色时沿用主色调淡后的界面底色; 提供自定义 bg 或 mode=dark 时尊重主题底色。
  const wash = customBg ? mixColors(customBg, primary, 0.14) : mixToWhite(primary, 0.45);
  const washRgb = hexToRgb(wash);
  const pageBg = customBg || mixToWhite(wash, 0.55);
  const isDarkSurface = explicitDark || relativeLuminance(pageBg) < 0.25;
  const resolvedSurface = customSurface || (customBg ? (isDarkSurface ? mixColors(customBg, "#ffffff", 0.08) : mixColors(customBg, "#ffffff", 0.52)) : "#fcfdff");
  const resolvedSurfaceSoft = customSurfaceAlt || (customBg
    ? (isDarkSurface ? mixColors(resolvedSurface, "#ffffff", 0.07) : mixColors(customBg, primary, 0.06))
    : mixToWhite(primary, 0.91));
  const resolvedInk = customBg ? readableInkFor(pageBg, ink) : (ink && contrastRatio(ink, "#ffffff") >= 4.5 ? ink : "#18191c");
  const resolvedMuted = customBg ? readableMutedFor(pageBg, muted) : (muted && contrastRatio(muted, "#ffffff") >= 3.0 ? muted : "#66707c");
  const surfaceRgb = hexToRgb(resolvedSurface);
  const customNavBgHex = navBg ? parseHexColor(navBg) : null;
  const customNavActiveHex = navActive ? parseHexColor(navActive) : null;
  const customChatUserBgHex = chatUserBg ? parseHexColor(chatUserBg) : null;
  const hasCustomSurface = Boolean(customBg || bgGradient || glowStrength !== undefined);
  const hasFineTunedTokens = Boolean(
    hasCustomSurface || customSurface || customSurfaceAlt || border || navBg || navActive
    || buttonBg || buttonText || chatUserBg || chatAssistantBg
    || cardRadius !== undefined || buttonRadius !== undefined || borderWidth !== undefined
    || shadowStrength !== undefined || isDarkSurface,
  );
  const solidSurfaceMode = hasFineTunedTokens && !themeState.liquidGlass;
  const glass = solidSurfaceMode
    ? resolvedSurface
    : (surfaceRgb ? `rgba(${surfaceRgb.join(", ")}, ${isDarkSurface ? ".86" : ".9"})` : "rgba(255,255,255,.88)");
  const glassStrong = solidSurfaceMode
    ? resolvedSurface
    : (surfaceRgb ? `rgba(${surfaceRgb.join(", ")}, ${isDarkSurface ? ".94" : ".96"})` : "rgba(255,255,255,.95)");
  const accentText = contrastRatio(primaryText, pageBg) >= 4.2 ? primaryText : (isDarkSurface ? mixToWhite(primary, 0.48) : primaryDeep);
  const accentDeep = contrastRatio(primaryDeep, pageBg) >= 4.5 ? primaryDeep : (isDarkSurface ? mixToWhite(primary, 0.65) : primaryDeep);

  // 细粒度元素令牌（边框/导航/按钮/聊天气泡/圆角/阴影/光晕 + 自动对比度保护）
  const resolvedBorder = (border ? parseHexColor(border) : null)
    || (isDarkSurface ? "rgba(255,255,255,.14)" : "rgba(24,25,28,.1)");
  const resolvedNavBg = customNavBgHex || glass;
  const resolvedNavText = customNavBgHex ? readableInkFor(customNavBgHex, ink) : resolvedInk;
  const resolvedNavActive = customNavActiveHex
    || (isDarkSurface ? `rgba(${rgb ? rgb.join(", ") : "117, 192, 235"}, .26)` : `rgba(${washRgb ? washRgb.join(", ") : "194, 226, 249"}, .95)`);
  const resolvedNavActiveText = customNavActiveHex
    ? (contrastRatio(accentText, customNavActiveHex) >= 4.5
      ? accentText
      : (contrastRatio("#ffffff", customNavActiveHex) >= contrastRatio("#14181c", customNavActiveHex) ? "#ffffff" : "#14181c"))
    : accentText;
  const resolvedButtonBg = (buttonBg ? parseHexColor(buttonBg) : null) || primary;
  const resolvedButtonText = buttonText
    ? (contrastRatio(buttonText, resolvedButtonBg) >= 4.2
      ? buttonText
      : (contrastRatio("#14181c", resolvedButtonBg) >= contrastRatio("#ffffff", resolvedButtonBg) ? "#14181c" : "#ffffff"))
    : (buttonBg ? onPrimaryFor(resolvedButtonBg) : onPrimary);
  const resolvedChatUserBg = customChatUserBgHex
    || (isDarkSurface ? `rgba(${rgb ? rgb.join(", ") : "117, 192, 235"}, .2)` : `color-mix(in srgb, ${wash} 38%, ${resolvedSurface})`);
  const resolvedChatUserText = customChatUserBgHex ? readableInkFor(customChatUserBgHex, ink) : resolvedInk;
  const resolvedChatAssistantBg = (chatAssistantBg ? parseHexColor(chatAssistantBg) : null) || resolvedSurface;
  const glowHex = (bgGradient ? parseHexColor(bgGradient) : null) || primary;
  const glowRgb = hexToRgb(glowHex);
  const resolvedGlowAlpha = glowStrength !== undefined ? Math.max(0, Math.min(1, glowStrength)) : (customBg ? 0.22 : 0.42);
  const resolvedCardRadius = cardRadius !== undefined ? `${cardRadius}px` : "22px";
  const resolvedButtonRadius = buttonRadius !== undefined ? `${buttonRadius}px` : "14px";
  const resolvedBorderWidth = borderWidth !== undefined ? `${borderWidth}px` : "1px";
  const shadowMap: Record<ThemeShadowStrength, string> = {
    none: "none",
    soft: isDarkSurface ? "0 6px 20px rgba(0,0,0,.28)" : "0 6px 20px rgba(31,36,54,.05)",
    medium: isDarkSurface ? "0 12px 36px rgba(0,0,0,.44)" : "0 10px 34px rgba(31,36,54,.08)",
    strong: isDarkSurface ? "0 20px 52px rgba(0,0,0,.62)" : "0 18px 46px rgba(31,36,54,.15)",
  };
  const resolvedShadow = shadowMap[shadowStrength || "medium"];
  const resolvedTvFocus = (tvFocusColor ? parseHexColor(tvFocusColor) : null) || primary;
  const resolvedTvGlow = (tvFocusGlow ? parseHexColor(tvFocusGlow) : null) || info;

  root.style.setProperty("--accent-wash", wash);
  root.style.setProperty("--accent-wash-rgb", washRgb ? washRgb.join(", ") : "194, 226, 249");
  root.style.setProperty("--accent", primary);
  root.style.setProperty("--accent-strong", primaryStrong);
  root.style.setProperty("--accent-text", accentText);
  root.style.setProperty("--accent-deep", accentDeep);
  root.style.setProperty("--accent-rgb", rgb ? rgb.join(", ") : "117, 192, 235");
  root.style.setProperty("--accent-soft", `rgba(${rgb ? rgb.join(", ") : "117, 192, 235"}, .14)`);
  root.style.setProperty("--accent-line", `rgba(${rgb ? rgb.join(", ") : "117, 192, 235"}, .42)`);
  root.style.setProperty("--theme-info", info);
  root.style.setProperty("--theme-info-rgb", infoRgb ? infoRgb.join(", ") : "0, 174, 236");
  root.style.setProperty("--theme-on-primary", onPrimary);
  root.style.setProperty("--accent-on-primary", onPrimary);
  root.style.setProperty("--page-bg", pageBg);
  root.style.setProperty("--bg-glow-rgb", glowRgb ? glowRgb.join(", ") : (rgb ? rgb.join(", ") : "117, 192, 235"));
  root.style.setProperty("--glow-alpha", String(resolvedGlowAlpha));
  root.style.setProperty("--surface", resolvedSurface);
  root.style.setProperty("--surface-soft", resolvedSurfaceSoft);
  root.style.setProperty("--ink", resolvedInk);
  root.style.setProperty("--muted", resolvedMuted);
  root.style.setProperty("--glass", glass);
  root.style.setProperty("--glass-strong", glassStrong);
  root.style.setProperty("--line", resolvedBorder);
  root.style.setProperty("--card-border", resolvedBorder);
  root.style.setProperty("--card-border-width", resolvedBorderWidth);
  root.style.setProperty("--card-radius", resolvedCardRadius);
  root.style.setProperty("--button-radius", resolvedButtonRadius);
  root.style.setProperty("--shadow", resolvedShadow);
  root.style.setProperty("--nav-bg", resolvedNavBg);
  root.style.setProperty("--nav-text", resolvedNavText);
  root.style.setProperty("--nav-active", resolvedNavActive);
  root.style.setProperty("--nav-active-text", resolvedNavActiveText);
  root.style.setProperty("--button-bg", resolvedButtonBg);
  root.style.setProperty("--button-text", resolvedButtonText);
  root.style.setProperty("--chat-user-bg", resolvedChatUserBg);
  root.style.setProperty("--chat-user-text", resolvedChatUserText);
  root.style.setProperty("--chat-assistant-bg", resolvedChatAssistantBg);
  root.style.setProperty("--tv-focus-color", resolvedTvFocus);
  root.style.setProperty("--tv-focus-glow", resolvedTvGlow);
  if (solidSurfaceMode) {
    root.style.setProperty("--liquid-surface", resolvedSurface);
  } else if (customSurface || customBg || isDarkSurface) {
    const altRgb = hexToRgb(resolvedSurfaceSoft);
    const liquidSurface = surfaceRgb && altRgb
      ? `linear-gradient(135deg, rgba(${surfaceRgb.join(", ")}, ${isDarkSurface ? ".92" : ".9"}), rgba(${altRgb.join(", ")}, ${isDarkSurface ? ".84" : ".76"}))`
      : resolvedSurface;
    root.style.setProperty("--liquid-surface", liquidSurface);
  } else {
    root.style.removeProperty?.("--liquid-surface");
  }
  if (shadowStrength !== undefined || isDarkSurface) {
    root.style.setProperty("--liquid-shadow", resolvedShadow);
  } else {
    root.style.removeProperty?.("--liquid-shadow");
  }
  root.classList.toggle("theme-custom-surface", hasCustomSurface);
  root.classList.toggle("theme-fine-tuned", hasFineTunedTokens);
  root.classList.toggle("theme-dark-surface", isDarkSurface);
  root.classList.toggle("theme-glass", themeState.liquidGlass);
  // 浏览器标签图标跟随主题（对应安卓的启动图标随主题色切换）。
  const logoKey = logoKeyOf(themeState);
  const iconHref = logoKey ? `/static/logo/logo-${logoKey}.png` : "/static/app-icon-64.png";
  document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.setAttribute("href", iconHref);
}

/**
 * 让小寻（AI agent）按用户描述生成一套主题配色（安卓端 generateThemeWithAgent
 * 同源移植）：发起独立 agent 运行（不结合本地片库）→ 轮询到终态 → 取助手
 * 回复 → 解析配色。
 */
export async function generateThemeWithAgent(description: string): Promise<ThemeGenResult> {
  let search: { thread_id: string; run: { id: string; thread_id: string; status: string } };
  try {
    search = await endpoints.agentSearch(buildThemePrompt(description), "", clientActionKey(), false);
  } catch (error) {
    return { ok: false, message: error instanceof Error ? error.message : tNow("set.theme.agentUnavailable") };
  }
  let threadId = search.thread_id;
  let reply: string | null = null;
  for (let attempt = 0; attempt < 45; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    let payload: Awaited<ReturnType<typeof endpoints.agentRun>>;
    try {
      payload = await endpoints.agentRun(search.run.id);
    } catch {
      continue; // 单次轮询失败：下个周期重试。
    }
    if (!payload) continue;
    threadId = payload.run.thread_id || threadId;
    if (RUNNING_THEME_STATES.has(payload.run.status)) continue;
    try {
      const thread = await endpoints.agentThread(threadId);
      reply = [...(thread.messages || [])].reverse().find((message) => message.role !== "user")?.content || null;
    } catch {
      reply = null;
    }
    break;
  }
  if (!reply) return { ok: false, message: tNow("set.theme.agentNoResult") };
  return parseThemeReply(reply);
}
