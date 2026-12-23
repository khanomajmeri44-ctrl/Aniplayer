/** WebUI 字体切换: 内建注册表(系统字体栈 + 三个随站开源字体) + 自定义上传字体的
 * @font-face 注入与 --app-font 应用。预览/选用都按需注入(悬停才下载, 选中常驻)。
 * 显示标签约定: 内建字体的显示名/说明一律存消息键(nameKey/noteKey), 渲染时 t()
 * 解析; 上传字体的 name 是用户数据(可选字段)原样展示。CSS font-family 栈
 * (stack/src/localName 及字体家族串如「等线」) 是拼接数据不是文案, 不键化。 */
import type { MessageKey } from "../i18n";

export interface UiFontEntry {
  id: string;
  family: string;
  name: string;
  format: string;
  url: string;
  size?: number;
}

export interface UiFontOption {
  id: string;
  /** 上传字体的用户名(内建字体无此字段, 走 nameKey)。 */
  name?: string;
  /** 显示名的消息键(内建字体)。 */
  nameKey?: MessageKey;
  /** 说明文字的消息键(内建字体与「自定义上传」注记)。 */
  noteKey?: MessageKey;
  /** CSS font-family 栈(含回退); 应用时写入 --app-font。 */
  stack: string;
  /** 网络字体源(内建开源字体/上传字体), 需注入 @font-face 后生效。 */
  src?: string;
  format?: string;
  /** 本机已装该字体的 local() 名称: 注入 @font-face 时本地优先,
   * 已装用户零下载, 未装用户(如 macOS 上的微软雅黑)回落随站字体。 */
  localName?: string;
  /** 预览子集(仅「字 Aa」三个字形, 数 KB): 选择器打开即全部注入, 让系统字体
   * (本机未安装时)与未悬停的开源字体都能真实预览。 */
  previewSrc?: string;
}

const FALLBACK_SANS = `"PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`;

/** 内建字体: 系统字体走本机字体栈(圆体/仿宋双平台系统都有); 有随站资产但
 * 本机未必存在的字体接线 webfont 源(等线 TTF、微软雅黑 TTC 本地优先)。 */
const CATALOG: UiFontOption[] = [
  { id: "default", nameKey: "set.font.name.default", noteKey: "set.font.note.default", stack: `"MiSans", "HarmonyOS Sans SC", "PingFang SC", "Inter", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif` },
  { id: "dengxian", nameKey: "set.font.name.dengxian", noteKey: "set.font.note.dengxian", stack: `"UIFont-DengXian", "DengXian", "等线", "DengXian Light", ${FALLBACK_SANS}`, src: "/static/fonts/Deng.ttf", format: "truetype", previewSrc: "/static/fonts/ui/previews/dengxian.woff2" },
  { id: "rounded", nameKey: "set.font.name.rounded", noteKey: "set.font.note.rounded", stack: `"Yuanti SC", "YouYuan", "幼圆", "YuanTi SC", "Hiragino Maru Gothic ProN", ${FALLBACK_SANS}` },
  { id: "yahei", nameKey: "set.font.name.yahei", noteKey: "set.font.note.yahei", stack: `"Microsoft YaHei", "微软雅黑", ${FALLBACK_SANS}`, src: "/static/fonts/msyh.ttc", format: "collection", localName: "Microsoft YaHei", previewSrc: "/static/fonts/ui/previews/yahei.woff2" },
  { id: "fangsong", nameKey: "set.font.name.fangsong", noteKey: "set.font.note.fangsong", stack: `"FangSong", "仿宋", "STFangsong", "FangSong_GB2312", "PingFang SC", serif` },
  { id: "childfun", nameKey: "set.font.name.childfun", noteKey: "set.font.note.childfun", stack: `"UIFont-ChildFunSans", ${FALLBACK_SANS}`, src: "/static/fonts/ui/ChildFunSans.ttf", format: "truetype", previewSrc: "/static/fonts/ui/previews/childfun.woff2" },
  { id: "xiaolai", nameKey: "set.font.name.xiaolai", noteKey: "set.font.note.xiaolai", stack: `"UIFont-Xiaolai-Regular", ${FALLBACK_SANS}`, src: "/static/fonts/ui/Xiaolai-Regular.ttf", format: "truetype", previewSrc: "/static/fonts/ui/previews/xiaolai.woff2" },
  { id: "yozai", nameKey: "set.font.name.yozai", noteKey: "set.font.note.yozai", stack: `"UIFont-Yozai-Regular", ${FALLBACK_SANS}`, src: "/static/fonts/ui/Yozai-Regular.ttf", format: "truetype", previewSrc: "/static/fonts/ui/previews/yozai.woff2" },
];

/** 内建 id 集合(小寻主题 font 字段的合法值以此为准, 上传字体 id 也可用)。 */
// A release can omit optional fonts. A missing file should use the system stack, not trigger a 404.
export function fontOptions(assets: ReadonlySet<string>): UiFontOption[] {
  return CATALOG.map((font) => ({
    ...font,
    src: font.src && assets.has(font.src) ? font.src : undefined,
    previewSrc: font.previewSrc && assets.has(font.previewSrc) ? font.previewSrc : undefined,
  }));
}

declare const __ANIPLAYER_FONT_ASSETS__: string[];
export const UI_FONTS = fontOptions(new Set(__ANIPLAYER_FONT_ASSETS__));

export const BUILT_IN_FONT_IDS = new Set(UI_FONTS.map((font) => font.id));

export function isKnownUiFontId(value: string, custom: UiFontEntry[] = []): boolean {
  if (BUILT_IN_FONT_IDS.has(value)) return true;
  return custom.some((entry) => entry.id === value);
}

/** 上传字体条目 → 选项(栈固定 UIFont-<id> 前缀, 与后端 family 命名一致)。 */
export function customFontOption(entry: UiFontEntry): UiFontOption {
  return {
    id: entry.id,
    name: entry.name,
    noteKey: "set.font.customNote",
    stack: `"UIFont-${entry.id}", ${FALLBACK_SANS}`,
    src: entry.url,
    format: entry.format === "woff2" ? "woff2" : entry.format === "woff" ? "woff" : entry.format === "otf" ? "opentype" : entry.format === "ttc" ? "collection" : "truetype",
  };
}

let faceStyle: HTMLStyleElement | null = null;
const injectedFamilies = new Set<string>();

let previewStyle: HTMLStyleElement | null = null;
const injectedPreviews = new Set<string>();

/** 预览子集注入(数 KB woff2, 选择器打开时对全部字体批量调用, 预览即真实字形)。 */
export function ensureUiFontPreviewFace(option: UiFontOption): void {
  if (typeof document === "undefined" || !option.previewSrc) return;
  if (injectedPreviews.has(option.id)) return;
  if (!previewStyle) {
    previewStyle = document.createElement("style");
    previewStyle.id = "ui-font-preview-faces";
    document.head.appendChild(previewStyle);
  }
  const face = document.createElement("style");
  face.textContent = `@font-face { font-family: "UIFont-Preview-${option.id}"; src: url("${option.previewSrc}") format("woff2"); font-display: block; }`;
  previewStyle.appendChild(face);
  injectedPreviews.add(option.id);
}

/** 预览单元格的字体栈: 有子集用子集族打头, 否则原栈(悬停注入后仍真实)。 */
export function uiFontPreviewStack(option: UiFontOption): string {
  if (!option.previewSrc) return option.stack;
  return `"UIFont-Preview-${option.id}", ${option.stack}`;
}

/** 幂等注入一枚 @font-face(悬停预览与选中应用共用, 已注入则跳过)。 */
export function ensureUiFontFace(option: UiFontOption): void {
  if (typeof document === "undefined" || !option.src) return;
  const familyMatch = option.stack.match(/^"([^"]+)"/);
  const family = familyMatch?.[1];
  if (!family || injectedFamilies.has(family)) return;
  if (!faceStyle) {
    faceStyle = document.createElement("style");
    faceStyle.id = "ui-font-faces";
    document.head.appendChild(faceStyle);
  }
  const face = document.createElement("style");
  const sources = option.localName
    ? `local("${option.localName}"), url("${option.src}") format("${option.format || "truetype"}")`
    : `url("${option.src}") format("${option.format || "truetype"}")`;
  face.textContent = `@font-face { font-family: "${family}"; src: ${sources}; font-display: swap; }`;
  faceStyle.appendChild(face);
  injectedFamilies.add(family);
}

/** 应用当前字体: 注入所选字体的 @font-face 并写 --app-font; 空值/未知值回落默认。 */
export function applyUiFontDocument(value: string | undefined, custom: UiFontEntry[] = []): void {
  if (typeof document === "undefined") return;
  const id = (value || "default").trim();
  const option = UI_FONTS.find((font) => font.id === id)
    ?? (id.startsWith("UIFont-") ? undefined : custom.map(customFontOption).find((font) => font.id === id));
  if (option) ensureUiFontFace(option);
  const stack = option?.stack ?? UI_FONTS[0].stack;
  document.documentElement.style.setProperty("--app-font", stack);
}

/** 重置注入记录(测试用)。 */
export function resetUiFontFacesForTests(): void {
  injectedFamilies.clear();
  faceStyle = null;
  injectedPreviews.clear();
  previewStyle = null;
}
