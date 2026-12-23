import type { MessageKey } from "../i18n";
import type {
  DanmakuFontEntry,
  SongSubtitlePosition,
  SongSubtitleStyleSettings,
  SongSubtitleTrackKey,
  SubtitleEdgeStyle,
  SubtitleFontPresetId,
  SubtitleFontWeight,
  SubtitleStylePresetId,
  SubtitleStyleSettings,
} from "../types";

/** 展示标签约定：下列表中的 label/shortLabel/description 均为消息键，渲染时经 t()
 * 解析；id/hex/css/stack 等字段是逻辑与 CSS 拼接数据，保持原样不键化。 */

export const SONG_POSITION_OPTIONS: ReadonlyArray<{ id: SongSubtitlePosition; label: MessageKey; shortLabel: MessageKey }> = [
  { id: "top", label: "set.style.pos.top.label", shortLabel: "set.style.pos.top.short" },
  { id: "top-left", label: "set.style.pos.topLeft.label", shortLabel: "set.style.pos.topLeft.short" },
  { id: "top-right", label: "set.style.pos.topRight.label", shortLabel: "set.style.pos.topRight.short" },
  { id: "left-vertical", label: "set.style.pos.leftVertical.label", shortLabel: "set.style.pos.leftVertical.short" },
  { id: "right", label: "set.style.pos.right.label", shortLabel: "set.style.pos.right.short" },
  { id: "right-vertical", label: "set.style.pos.rightVertical.label", shortLabel: "set.style.pos.rightVertical.short" },
  { id: "bottom", label: "set.style.pos.bottom.label", shortLabel: "set.style.pos.bottom.short" },
];

const SONG_POSITION_IDS = new Set<SongSubtitlePosition>(SONG_POSITION_OPTIONS.map((item) => item.id));

export const DEFAULT_OP_STYLE: SongSubtitleStyleSettings = {
  position: "top",
  offset_x: 0,
  line_spacing: 1.32,
  text_color: "#FFF6EB",
  edge_color: "#1E528A",
  edge_width: 2.6,
  size_scale: 1.0,
  italic: true,
  italic_translation: false,
  fade: true,
  bg_color: "#141D2E",
  bg_opacity: 0,
};

export const DEFAULT_ED_STYLE: SongSubtitleStyleSettings = {
  position: "top",
  offset_x: 0,
  line_spacing: 1.32,
  text_color: "#FFF4F8",
  edge_color: "#6B3658",
  edge_width: 2.5,
  size_scale: 1.0,
  italic: true,
  italic_translation: false,
  fade: true,
  bg_color: "#221426",
  bg_opacity: 0,
};

export const DEFAULT_LYRIC_STYLE: SongSubtitleStyleSettings = {
  position: "top",
  offset_x: 0,
  line_spacing: 1.32,
  text_color: "#F5FFF9",
  edge_color: "#286B5C",
  edge_width: 2.5,
  size_scale: 1.0,
  italic: true,
  italic_translation: false,
  fade: true,
  bg_color: "#142620",
  bg_opacity: 0,
};

export const DEFAULT_SONG_STYLES: Record<SongSubtitleTrackKey, SongSubtitleStyleSettings> = {
  op_style: DEFAULT_OP_STYLE,
  ed_style: DEFAULT_ED_STYLE,
  lyric_style: DEFAULT_LYRIC_STYLE,
};

export const SONG_STYLE_PRESETS: ReadonlyArray<{
  id: string;
  label: MessageKey;
  text_color: string;
  edge_color: string;
  bg_color: string;
  bg_opacity: number;
}> = [
  { id: "sky", label: "set.style.song.sky", text_color: "#FFF6EB", edge_color: "#1E528A", bg_color: "#141D2E", bg_opacity: 0 },
  { id: "plum", label: "set.style.song.plum", text_color: "#FFF4F8", edge_color: "#6B3658", bg_color: "#221426", bg_opacity: 0 },
  { id: "emerald", label: "set.style.song.emerald", text_color: "#F5FFF9", edge_color: "#286B5C", bg_color: "#142620", bg_opacity: 0 },
  { id: "amber", label: "set.style.song.amber", text_color: "#FFF3D6", edge_color: "#8A4A16", bg_color: "#24170C", bg_opacity: 0 },
  { id: "sakura", label: "set.style.song.sakura", text_color: "#FFF5F9", edge_color: "#A83B6C", bg_color: "#291420", bg_opacity: 0 },
  { id: "minimal", label: "set.style.song.minimal", text_color: "#FFFFFF", edge_color: "#0A0C10", bg_color: "#0E1218", bg_opacity: 0.45 },
];

export const DEFAULT_SUBTITLE_STYLE: SubtitleStyleSettings = {
  preset: "classic",
  font_preset: "default",
  font_id: "",
  size_percent: 100,
  line_percent: 90,
  offset_x: 0,
  font_weight: "medium",
  italic: false,
  text_color: "#FFFFFF",
  text_opacity: 1,
  edge_style: "outline",
  edge_color: "#0A0C10",
  edge_opacity: 0.92,
  edge_width: 2.0,
  bg_color: "#0E1218",
  bg_opacity: 0,
  letter_spacing: 0.02,
  line_height: 1.35,
  op_style: DEFAULT_OP_STYLE,
  ed_style: DEFAULT_ED_STYLE,
  lyric_style: DEFAULT_LYRIC_STYLE,
};

export interface SubtitlePresetDefinition {
  id: Exclude<SubtitleStylePresetId, "custom">;
  label: MessageKey;
  description: MessageKey;
  patch: Omit<
    SubtitleStyleSettings,
    "preset" | "font_preset" | "font_id" | "size_percent" | "line_percent" | "offset_x" | "italic" | "letter_spacing" | "line_height"
  >;
}

export const SUBTITLE_STYLE_PRESETS: readonly SubtitlePresetDefinition[] = [
  {
    id: "classic",
    label: "set.style.preset.classic.label",
    description: "set.style.preset.classic.desc",
    patch: {
      font_weight: "medium",
      text_color: "#FFFFFF",
      text_opacity: 1,
      edge_style: "outline",
      edge_color: "#0A0C10",
      edge_opacity: 0.92,
      edge_width: 2.0,
      bg_color: "#0E1218",
      bg_opacity: 0,
    },
  },
  {
    id: "shadow",
    label: "set.style.preset.shadow.label",
    description: "set.style.preset.shadow.desc",
    patch: {
      font_weight: "medium",
      text_color: "#FFFFFF",
      text_opacity: 0.98,
      edge_style: "shadow",
      edge_color: "#000000",
      edge_opacity: 0.85,
      edge_width: 2.4,
      bg_color: "#0E1218",
      bg_opacity: 0,
    },
  },
  {
    id: "light_blue",
    label: "set.style.preset.light_blue.label",
    description: "set.style.preset.light_blue.desc",
    patch: {
      font_weight: "medium",
      text_color: "#F8FCFF",
      text_opacity: 1,
      edge_style: "outline",
      edge_color: "#1876B2",
      edge_opacity: 0.96,
      edge_width: 2.2,
      bg_color: "#0E1218",
      bg_opacity: 0,
    },
  },
  {
    id: "warm_gold",
    label: "set.style.preset.warm_gold.label",
    description: "set.style.preset.warm_gold.desc",
    patch: {
      font_weight: "medium",
      text_color: "#FFE89E",
      text_opacity: 1,
      edge_style: "outline",
      edge_color: "#23190E",
      edge_opacity: 0.94,
      edge_width: 2.0,
      bg_color: "#1A140D",
      bg_opacity: 0,
    },
  },
  {
    id: "plum",
    label: "set.style.preset.plum.label",
    description: "set.style.preset.plum.desc",
    patch: {
      font_weight: "medium",
      text_color: "#FFF4F8",
      text_opacity: 1,
      edge_style: "outline",
      edge_color: "#6B3658",
      edge_opacity: 0.94,
      edge_width: 2.1,
      bg_color: "#221426",
      bg_opacity: 0,
    },
  },
  {
    id: "box",
    label: "set.style.preset.box.label",
    description: "set.style.preset.box.desc",
    patch: {
      font_weight: "normal",
      text_color: "#FFFFFF",
      text_opacity: 1,
      edge_style: "none",
      edge_color: "#0A0C10",
      edge_opacity: 0,
      edge_width: 1.5,
      bg_color: "#0E1218",
      bg_opacity: 0.62,
    },
  },
] as const;

export const SUBTITLE_FONT_PRESETS: ReadonlyArray<{
  id: SubtitleFontPresetId;
  label: MessageKey;
  stack: string;
}> = [
  {
    id: "default",
    label: "set.style.font.default",
    stack: '"HarmonyOS Sans SC", "MiSans", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif',
  },
  {
    id: "sans",
    label: "set.style.font.sans",
    stack: '"MiSans", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", sans-serif',
  },
  {
    id: "rounded",
    label: "set.style.font.rounded",
    stack: '"M PLUS Rounded 1c", "PingFang SC", "Arial Rounded MT Bold", "Microsoft YaHei", sans-serif',
  },
  {
    id: "serif",
    label: "set.style.font.serif",
    stack: '"Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", "SimSun", serif',
  },
  {
    id: "mono",
    label: "set.style.font.mono",
    stack: '"Sarasa Mono SC", "JetBrains Mono", "Cascadia Mono", "Microsoft YaHei", monospace',
  },
] as const;

export const SUBTITLE_EDGE_OPTIONS: ReadonlyArray<{ id: SubtitleEdgeStyle; label: MessageKey }> = [
  { id: "outline", label: "set.style.edge.outline" },
  { id: "shadow", label: "set.style.edge.shadow" },
  { id: "raised", label: "set.style.edge.raised" },
  { id: "depressed", label: "set.style.edge.depressed" },
  { id: "none", label: "set.style.edge.none" },
] as const;

export const SUBTITLE_WEIGHT_OPTIONS: ReadonlyArray<{ id: SubtitleFontWeight; label: MessageKey; css: string }> = [
  { id: "normal", label: "set.style.weight.normal", css: "400" },
  { id: "medium", label: "set.style.weight.medium", css: "500" },
  { id: "bold", label: "set.style.weight.bold", css: "700" },
] as const;

export const SUBTITLE_TEXT_COLOR_SWATCHES: ReadonlyArray<{ hex: string; label: MessageKey }> = [
  { hex: "#FFFFFF", label: "set.style.swatchText.pureWhite" },
  { hex: "#FFF7E6", label: "set.style.swatchText.warmCream" },
  { hex: "#FFE89E", label: "set.style.swatchText.warmYellow" },
  { hex: "#D8F3FF", label: "set.style.swatchText.skyCyan" },
  { hex: "#FFD8E8", label: "set.style.swatchText.sakuraPink" },
  { hex: "#D6FFE8", label: "set.style.swatchText.mintGreen" },
  { hex: "#E9D8FF", label: "set.style.swatchText.softLavender" },
  { hex: "#E2E8F0", label: "set.style.swatchText.lightSilver" },
];

export const SUBTITLE_EDGE_COLOR_SWATCHES: ReadonlyArray<{ hex: string; label: MessageKey }> = [
  { hex: "#0A0C10", label: "set.style.swatchEdge.charcoal" },
  { hex: "#1876B2", label: "set.style.swatchEdge.skyBlue" },
  { hex: "#6B3658", label: "set.style.swatchEdge.duskPlum" },
  { hex: "#1E5B4C", label: "set.style.swatchEdge.inkGreen" },
  { hex: "#4A2E1B", label: "set.style.swatchEdge.warmBrown" },
  { hex: "#6B1D2F", label: "set.style.swatchEdge.darkWine" },
];

export const SUBTITLE_BG_COLOR_SWATCHES: ReadonlyArray<{ hex: string; label: MessageKey }> = [
  { hex: "#0E1218", label: "set.style.swatchBg.charcoal" },
  { hex: "#0E1E36", label: "set.style.swatchBg.deepSea" },
  { hex: "#1F1812", label: "set.style.swatchBg.warmBrownBlack" },
  { hex: "#221426", label: "set.style.swatchBg.duskPurple" },
];

const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;
const FONT_ID_RE = /^(?:|[a-f0-9]{16,24}|system:[a-z0-9_-]{1,24})$/i;
const PRESET_IDS = new Set<SubtitleStylePresetId>(["classic", "shadow", "light_blue", "warm_gold", "plum", "box", "custom"]);
const FONT_PRESET_IDS = new Set<SubtitleFontPresetId>(["default", "sans", "rounded", "serif", "mono"]);
const WEIGHT_IDS = new Set<SubtitleFontWeight>(["normal", "medium", "bold"]);
const EDGE_IDS = new Set<SubtitleEdgeStyle>(["outline", "shadow", "raised", "depressed", "none"]);

const VISUAL_STYLE_KEYS: ReadonlySet<keyof SubtitleStyleSettings> = new Set([
  "font_weight",
  "text_color",
  "text_opacity",
  "edge_style",
  "edge_color",
  "edge_opacity",
  "edge_width",
  "bg_color",
  "bg_opacity",
]);

const clamp = (value: unknown, min: number, max: number, fallback: number, precision = 2): number => {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  const clamped = Math.min(max, Math.max(min, num));
  const factor = 10 ** precision;
  return Math.round(clamped * factor) / factor;
};

export function normalizeHexColor(value: unknown, fallback: string): string {
  const raw = typeof value === "string" ? value.trim() : "";
  if (HEX_COLOR_RE.test(raw)) return raw.toUpperCase();
  if (/^[0-9a-f]{6}$/i.test(raw)) return `#${raw.toUpperCase()}`;
  return fallback;
}

export function normalizeSongSubtitleStyle(
  value: unknown,
  fallback: SongSubtitleStyleSettings,
): SongSubtitleStyleSettings {
  const raw = value && typeof value === "object" ? (value as Partial<SongSubtitleStyleSettings>) : {};
  const position: SongSubtitlePosition = SONG_POSITION_IDS.has(raw.position as SongSubtitlePosition)
    ? (raw.position as SongSubtitlePosition)
    : fallback.position;
  return {
    position,
    offset_x: clamp(raw.offset_x, -40, 40, fallback.offset_x, 0),
    line_spacing: clamp(raw.line_spacing, 0.9, 2.2, fallback.line_spacing, 2),
    text_color: normalizeHexColor(raw.text_color, fallback.text_color),
    edge_color: normalizeHexColor(raw.edge_color, fallback.edge_color),
    edge_width: clamp(raw.edge_width, 0.5, 4, fallback.edge_width, 1),
    size_scale: clamp(raw.size_scale, 0.6, 1.5, fallback.size_scale, 2),
    italic: raw.italic !== undefined ? Boolean(raw.italic) : fallback.italic,
    italic_translation: raw.italic_translation !== undefined ? Boolean(raw.italic_translation) : fallback.italic_translation,
    fade: raw.fade !== undefined ? Boolean(raw.fade) : fallback.fade,
    bg_color: normalizeHexColor(raw.bg_color, fallback.bg_color),
    bg_opacity: clamp(raw.bg_opacity, 0, 0.85, fallback.bg_opacity, 2),
  };
}

export function resolveSongStyle(
  style: SubtitleStyleSettings,
  key: SongSubtitleTrackKey,
): SongSubtitleStyleSettings {
  return normalizeSongSubtitleStyle(style[key], DEFAULT_SONG_STYLES[key]);
}

export function updateSongStyleField(
  current: SubtitleStyleSettings,
  key: SongSubtitleTrackKey,
  patch: Partial<SongSubtitleStyleSettings>,
): SubtitleStyleSettings {
  const existing = resolveSongStyle(current, key);
  const nextSong = normalizeSongSubtitleStyle({ ...existing, ...patch }, DEFAULT_SONG_STYLES[key]);
  return normalizeSubtitleStyle({
    ...current,
    [key]: nextSong,
  });
}

export function resetSongStyle(
  current: SubtitleStyleSettings,
  key: SongSubtitleTrackKey,
): SubtitleStyleSettings {
  return normalizeSubtitleStyle({
    ...current,
    [key]: { ...DEFAULT_SONG_STYLES[key] },
  });
}

export function normalizeSubtitleStyle(value: unknown): SubtitleStyleSettings {
  const raw = value && typeof value === "object" ? (value as Partial<SubtitleStyleSettings>) : {};
  const preset = PRESET_IDS.has(raw.preset as SubtitleStylePresetId)
    ? (raw.preset as SubtitleStylePresetId)
    : DEFAULT_SUBTITLE_STYLE.preset;
  const fontPreset = FONT_PRESET_IDS.has(raw.font_preset as SubtitleFontPresetId)
    ? (raw.font_preset as SubtitleFontPresetId)
    : DEFAULT_SUBTITLE_STYLE.font_preset;
  const rawFontId = String(raw.font_id || "").trim();
  const fontId = FONT_ID_RE.test(rawFontId) ? rawFontId : DEFAULT_SUBTITLE_STYLE.font_id;
  const fontWeight = WEIGHT_IDS.has(raw.font_weight as SubtitleFontWeight)
    ? (raw.font_weight as SubtitleFontWeight)
    : DEFAULT_SUBTITLE_STYLE.font_weight;
  const edgeStyle = EDGE_IDS.has(raw.edge_style as SubtitleEdgeStyle)
    ? (raw.edge_style as SubtitleEdgeStyle)
    : DEFAULT_SUBTITLE_STYLE.edge_style;
  return {
    preset,
    font_preset: fontPreset,
    font_id: fontId,
    size_percent: clamp(raw.size_percent, 55, 200, DEFAULT_SUBTITLE_STYLE.size_percent, 0),
    line_percent: clamp(raw.line_percent, 10, 95, DEFAULT_SUBTITLE_STYLE.line_percent, 0),
    offset_x: clamp(raw.offset_x, -40, 40, DEFAULT_SUBTITLE_STYLE.offset_x, 0),
    font_weight: fontWeight,
    italic: raw.italic !== undefined ? Boolean(raw.italic) : DEFAULT_SUBTITLE_STYLE.italic,
    text_color: normalizeHexColor(raw.text_color, DEFAULT_SUBTITLE_STYLE.text_color),
    text_opacity: clamp(raw.text_opacity, 0.35, 1, DEFAULT_SUBTITLE_STYLE.text_opacity, 2),
    edge_style: edgeStyle,
    edge_color: normalizeHexColor(raw.edge_color, DEFAULT_SUBTITLE_STYLE.edge_color),
    edge_opacity: clamp(raw.edge_opacity, 0, 1, DEFAULT_SUBTITLE_STYLE.edge_opacity, 2),
    edge_width: clamp(raw.edge_width, 0.5, 4, DEFAULT_SUBTITLE_STYLE.edge_width, 1),
    bg_color: normalizeHexColor(raw.bg_color, DEFAULT_SUBTITLE_STYLE.bg_color),
    bg_opacity: clamp(raw.bg_opacity, 0, 0.9, DEFAULT_SUBTITLE_STYLE.bg_opacity, 2),
    letter_spacing: clamp(raw.letter_spacing, -0.05, 0.25, DEFAULT_SUBTITLE_STYLE.letter_spacing, 2),
    line_height: clamp(raw.line_height, 1.1, 1.8, DEFAULT_SUBTITLE_STYLE.line_height, 2),
    op_style: normalizeSongSubtitleStyle(raw.op_style, DEFAULT_OP_STYLE),
    ed_style: normalizeSongSubtitleStyle(raw.ed_style, DEFAULT_ED_STYLE),
    lyric_style: normalizeSongSubtitleStyle(raw.lyric_style, DEFAULT_LYRIC_STYLE),
  };
}

export function applySubtitlePreset(
  current: SubtitleStyleSettings,
  presetId: Exclude<SubtitleStylePresetId, "custom">,
): SubtitleStyleSettings {
  const def = SUBTITLE_STYLE_PRESETS.find((item) => item.id === presetId) || SUBTITLE_STYLE_PRESETS[0];
  return normalizeSubtitleStyle({
    ...current,
    ...def.patch,
    preset: def.id,
  });
}

export function updateSubtitleStyleField(
  current: SubtitleStyleSettings,
  patch: Partial<SubtitleStyleSettings>,
): SubtitleStyleSettings {
  const touchesVisual = Object.keys(patch).some((key) => VISUAL_STYLE_KEYS.has(key as keyof SubtitleStyleSettings));
  const nextPreset: SubtitleStylePresetId = patch.preset
    ? patch.preset
    : touchesVisual
      ? "custom"
      : current.preset;
  return normalizeSubtitleStyle({
    ...current,
    ...patch,
    preset: nextPreset,
  });
}

export function hexToRgba(hex: string, alpha: number): string {
  const clean = normalizeHexColor(hex, "#FFFFFF").slice(1);
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  const a = Math.min(1, Math.max(0, Math.round(alpha * 100) / 100));
  return `rgba(${r}, ${g}, ${b}, ${a})`;
}

export function subtitleTextShadow(style: SubtitleStyleSettings): string {
  if (style.edge_style === "none" || style.edge_opacity <= 0.01) return "none";
  const edge = hexToRgba(style.edge_color, style.edge_opacity);
  const w = Math.max(0.5, Math.min(4, style.edge_width));
  const diag = Math.round(w * 0.72 * 10) / 10;
  if (style.edge_style === "shadow") {
    const blur = Math.round(w * 2.2 * 10) / 10;
    const drop = Math.round(w * 0.9 * 10) / 10;
    return `0 ${drop}px ${blur}px ${edge}, 0 1px ${Math.max(2, Math.round(w * 1.4))}px ${edge}`;
  }
  if (style.edge_style === "raised") {
    const hi = `rgba(255, 255, 255, ${Math.min(0.45, Math.round(style.edge_opacity * 0.45 * 100) / 100)})`;
    return `-1px -1px 0 ${hi}, ${w}px ${w}px ${Math.round(w * 1.4 * 10) / 10}px ${edge}`;
  }
  if (style.edge_style === "depressed") {
    const hi = `rgba(255, 255, 255, ${Math.min(0.4, Math.round(style.edge_opacity * 0.4 * 100) / 100)})`;
    return `-${w}px -${w}px ${Math.round(w * 1.2 * 10) / 10}px ${edge}, 1px 1px 0 ${hi}`;
  }
  // outline: 8-direction ring + subtle ambient drop for crisp cinema subtitle readability
  const softDrop = hexToRgba(style.edge_color, Math.min(1, style.edge_opacity * 0.7));
  return [
    `${w}px 0 0 ${edge}`,
    `-${w}px 0 0 ${edge}`,
    `0 ${w}px 0 ${edge}`,
    `0 -${w}px 0 ${edge}`,
    `${diag}px ${diag}px 0 ${edge}`,
    `-${diag}px ${diag}px 0 ${edge}`,
    `${diag}px -${diag}px 0 ${edge}`,
    `-${diag}px -${diag}px 0 ${edge}`,
    `0 ${Math.round((w + 1) * 10) / 10}px ${Math.round(w * 2 * 10) / 10}px ${softDrop}`,
  ].join(", ");
}

export function subtitleFontStack(style: SubtitleStyleSettings, customFontFamily?: string): string {
  const base = SUBTITLE_FONT_PRESETS.find((item) => item.id === style.font_preset)?.stack
    || SUBTITLE_FONT_PRESETS[0].stack;
  const cleanCustom = String(customFontFamily || "").replace(/["'\\;]/g, "").trim();
  return cleanCustom ? `"${cleanCustom}", ${base}` : base;
}

export function subtitleStyleCssVars(
  style: SubtitleStyleSettings,
  customFontFamily?: string,
): Record<string, string> {
  const weightCss = SUBTITLE_WEIGHT_OPTIONS.find((item) => item.id === style.font_weight)?.css || "500";
  const bg = style.bg_opacity <= 0.005 ? "transparent" : hexToRgba(style.bg_color, style.bg_opacity);
  const op = resolveSongStyle(style, "op_style");
  const ed = resolveSongStyle(style, "ed_style");
  const lyric = resolveSongStyle(style, "lyric_style");
  const roleVars = (prefix: string, song: SongSubtitleStyleSettings): Record<string, string> => {
    const synth: SubtitleStyleSettings = {
      ...style,
      text_color: song.text_color,
      text_opacity: 1,
      edge_style: "outline",
      edge_color: song.edge_color,
      edge_opacity: 0.96,
      edge_width: song.edge_width,
      bg_color: song.bg_color,
      bg_opacity: song.bg_opacity,
    };
    const roleBg = song.bg_opacity <= 0.005 ? "transparent" : hexToRgba(song.bg_color, song.bg_opacity);
    return {
      [`--subtitle-${prefix}-color`]: hexToRgba(song.text_color, 1),
      [`--subtitle-${prefix}-bg`]: roleBg,
      [`--subtitle-${prefix}-shadow`]: subtitleTextShadow(synth),
      [`--subtitle-${prefix}-size`]: `${Math.round(style.size_percent * song.size_scale)}%`,
      [`--subtitle-${prefix}-line-height`]: `${song.line_spacing}`,
      [`--subtitle-${prefix}-src-style`]: song.italic ? "oblique 12deg" : "normal",
      [`--subtitle-${prefix}-zh-style`]: song.italic_translation ? "oblique 12deg" : "normal",
    };
  };
  return {
    "--subtitle-size": `${style.size_percent}%`,
    "--subtitle-font-family": subtitleFontStack(style, customFontFamily),
    "--subtitle-font-weight": weightCss,
    "--subtitle-font-style": style.italic ? "oblique 12deg" : "normal",
    "--subtitle-color": hexToRgba(style.text_color, style.text_opacity),
    "--subtitle-bg": bg,
    "--subtitle-text-shadow": subtitleTextShadow(style),
    "--subtitle-letter-spacing": `${style.letter_spacing}em`,
    "--subtitle-line-height": `${style.line_height}`,
    ...roleVars("op", op),
    ...roleVars("ed", ed),
    ...roleVars("lyric", lyric),
  };
}

export function songStyleCssVars(
  song: SongSubtitleStyleSettings,
  baseStyle: SubtitleStyleSettings,
  customFontFamily?: string,
): Record<string, string> {
  const synth: SubtitleStyleSettings = {
    ...baseStyle,
    text_color: song.text_color,
    text_opacity: 1,
    edge_style: "outline",
    edge_color: song.edge_color,
    edge_opacity: 0.96,
    edge_width: song.edge_width,
    bg_color: song.bg_color,
    bg_opacity: song.bg_opacity,
  };
  return {
    "--song-font-family": subtitleFontStack(baseStyle, customFontFamily),
    "--song-color": hexToRgba(song.text_color, 1),
    "--song-bg": song.bg_opacity <= 0.005 ? "transparent" : hexToRgba(song.bg_color, song.bg_opacity),
    "--song-text-shadow": subtitleTextShadow(synth),
    "--song-letter-spacing": "0.08em",
    "--song-line-height": `${song.line_spacing}`,
    "--song-line-gap": `${Math.max(0, Math.round((song.line_spacing - 1) * 14))}px`,
  };
}

const injectedSubtitleFonts = new Map<string, string>();

export function ensureSubtitleFontFace(font: DanmakuFontEntry | undefined): string | undefined {
  if (!font?.id || !font?.url) return undefined;
  const existing = injectedSubtitleFonts.get(font.id);
  if (existing) return existing;
  const familyName = `AniSubtitleFont_${font.id.replace(/[^a-zA-Z0-9_-]/g, "")}`;
  if (typeof document !== "undefined") {
    const styleId = `ani-subtitle-font-${font.id}`;
    if (!document.getElementById(styleId)) {
      const styleEl = document.createElement("style");
      styleEl.id = styleId;
      styleEl.textContent = `@font-face { font-family: "${familyName}"; src: url("${font.url}"); font-display: swap; }`;
      document.head.appendChild(styleEl);
    }
  }
  injectedSubtitleFonts.set(font.id, familyName);
  return familyName;
}

export function songSubtitleLayoutVersion(style: SubtitleStyleSettings): string {
  const parts = (["op_style", "ed_style", "lyric_style"] as const).map((key) => {
    const s = resolveSongStyle(style, key);
    return `${s.position}:${s.offset_x}:${s.line_spacing}:${s.size_scale}:${s.italic ? 1 : 0}:${s.italic_translation ? 1 : 0}`;
  });
  const joined = parts.join("|");
  let hash = 2166136261;
  for (let i = 0; i < joined.length; i += 1) {
    hash ^= joined.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(36);
}

const LOCAL_STYLE_KEY = "aniplayer:subtitle-style:v1";
const LOCAL_OFFSET_KEY = "aniplayer:subtitle-offset:v1";

export function loadLocalSubtitleStyle(): SubtitleStyleSettings | null {
  try {
    const raw = window.localStorage.getItem(LOCAL_STYLE_KEY);
    if (!raw) return null;
    return normalizeSubtitleStyle(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function saveLocalSubtitleStyle(style: SubtitleStyleSettings): void {
  try {
    window.localStorage.setItem(LOCAL_STYLE_KEY, JSON.stringify(normalizeSubtitleStyle(style)));
  } catch {
    // 忽略隐私模式/存储满异常
  }
}

export function loadLocalSubtitleOffset(): number {
  try {
    const raw = window.localStorage.getItem(LOCAL_OFFSET_KEY);
    if (raw === null) return 0;
    return clamp(raw, -5, 5, 0, 1);
  } catch {
    return 0;
  }
}

export function saveLocalSubtitleOffset(offset: number): void {
  try {
    window.localStorage.setItem(LOCAL_OFFSET_KEY, String(clamp(offset, -5, 5, 0, 1)));
  } catch {
    // 忽略
  }
}
