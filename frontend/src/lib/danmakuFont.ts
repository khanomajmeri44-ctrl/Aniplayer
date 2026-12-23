import type { DanmakuFontEntry } from "../types";

/** 默认弹幕字体栈：无自定义字体或字体加载失败时使用的清晰 CJK 无衬线回退栈。 */
export const DEFAULT_DANMAKU_FONT_STACK =
  '"MiSans", "HarmonyOS Sans SC", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif';

type FontCatalogLike = {
  id: string;
  family: string;
  name: string;
  format?: string;
  source?: "uploaded" | "system";
  url?: string;
};

export interface DanmakuFontChoice<T extends FontCatalogLike = DanmakuFontEntry> {
  id: string;
  label: string;
  source: "uploaded" | "system";
  format: string;
  searchText: string;
  font: T;
}

const FRIENDLY_FONT_ALIASES: ReadonlyArray<readonly [RegExp, string]> = [
  [/^(?:msyh|microsoft\s*yahei)(?:\.tt[cf]?)?$/i, "微软雅黑"],
  [/^(?:msyhl|microsoft\s*yahei\s*(?:light|lite))(?:\.tt[cf]?)?$/i, "微软雅黑 Lite"],
  [/^(?:msyhbd|microsoft\s*yahei\s*bold)(?:\.tt[cf]?)?$/i, "微软雅黑 Bold"],
  [/^(?:deng|dengxian)(?:\.tt[cf]?)?$/i, "等线"],
  [/^(?:dengb|dengxian\s*bold)(?:\.tt[cf]?)?$/i, "等线 Bold"],
  [/^(?:dengl|dengxian\s*light)(?:\.tt[cf]?)?$/i, "等线 Light"],
  [/^(?:simhei)(?:\.tt[cf]?)?$/i, "黑体"],
  [/^(?:simsun)(?:\.tt[cf]?)?$/i, "宋体"],
  [/^(?:simkai|kaiti)(?:\.tt[cf]?)?$/i, "楷体"],
  [/^(?:simfang|fangsong)(?:\.tt[cf]?)?$/i, "仿宋"],
];

function friendlyFontLabel(font: FontCatalogLike): string {
  const rawFamily = String(font.family || "").trim();
  const rawName = String(font.name || "").trim();
  const stem = rawName.replace(/\.[^.]+$/, "").trim();
  for (const candidate of [rawFamily, stem, rawName]) {
    if (!candidate) continue;
    const normalized = candidate.normalize("NFKC").trim();
    for (const [pattern, alias] of FRIENDLY_FONT_ALIASES) {
      if (pattern.test(normalized)) return alias;
    }
  }
  return rawFamily || stem || rawName || font.id;
}

/**
 * 将服务端公共字体库整理为弹幕可用选项：
 * - 完整展示所有已导入与系统字体（不再做平台限定的三字体白名单过滤）；
 * - 按 id 去重；
 * - 用户「已导入」字体始终排在前面，「系统字体」排在后面，组内按中文友好名称排序。
 */
export function resolveDanmakuFontChoices<T extends FontCatalogLike>(fonts: readonly T[]): DanmakuFontChoice<T>[] {
  const seen = new Set<string>();
  const choices: DanmakuFontChoice<T>[] = [];
  for (const font of fonts) {
    const id = String(font.id || "").trim().toLowerCase();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = friendlyFontLabel(font);
    const source: "uploaded" | "system" = font.source === "uploaded" ? "uploaded" : "system";
    const format = String(font.format || "").trim().toUpperCase();
    const searchText = `${label} ${font.family || ""} ${font.name || ""}`.normalize("NFKC").toLowerCase();
    choices.push({ id, label, source, format, searchText, font });
  }
  choices.sort((a, b) => {
    if (a.source !== b.source) return a.source === "uploaded" ? -1 : 1;
    return a.label.localeCompare(b.label, "zh-Hans-CN", { sensitivity: "base" });
  });
  return choices;
}

export function customDanmakuFontFamily(font?: Pick<DanmakuFontEntry, "id"> | null): string | null {
  return font?.id ? `ABDanmaku-${font.id}` : null;
}

export function danmakuFontFamily(font?: Pick<DanmakuFontEntry, "id"> | null): string {
  const custom = customDanmakuFontFamily(font);
  return custom ? `${JSON.stringify(custom)}, ${DEFAULT_DANMAKU_FONT_STACK}` : DEFAULT_DANMAKU_FONT_STACK;
}

const loadedFontFaces = new Map<string, FontFace>();

/** 幂等按需加载弹幕字体：播放器渲染层与选择器预览共用同一缓存，加载失败自动清理以便下次重试。 */
export function ensureDanmakuFontFace(font?: Pick<DanmakuFontEntry, "id" | "url"> | null): void {
  if (!font?.id || !font.url || typeof FontFace === "undefined" || typeof document === "undefined") return;
  if (loadedFontFaces.has(font.id)) return;
  const family = customDanmakuFontFamily(font);
  if (!family) return;
  const face = new FontFace(family, `url(${JSON.stringify(font.url)})`);
  loadedFontFaces.set(font.id, face);
  document.fonts.add(face);
  void face.load().catch(() => {
    document.fonts.delete(face);
    loadedFontFaces.delete(font.id);
  });
}
