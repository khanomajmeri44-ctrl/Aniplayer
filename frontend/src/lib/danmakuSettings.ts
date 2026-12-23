import type { DanmakuSettings } from "../types";

export const DEFAULT_DANMAKU_SETTINGS: DanmakuSettings = {
  show_scrolling: true,
  show_fixed: true,
  show_colored: true,
  scale_with_screen: true,
  display_area: 0.8,
  density: "normal",
  opacity: 0.8,
  font_scale: 1,
  speed: 1,
  font_id: "",
};

const clamp = (value: unknown, minimum: number, maximum: number, fallback: number) => {
  const number = Number(value);
  return Number.isFinite(number) ? Math.min(maximum, Math.max(minimum, number)) : fallback;
};

export function normalizeDanmakuSettings(value: unknown): DanmakuSettings {
  const raw = value && typeof value === "object" ? value as Partial<DanmakuSettings> : {};
  const density = ["sparse", "normal", "more", "dense"].includes(String(raw.density))
    ? raw.density as DanmakuSettings["density"]
    : DEFAULT_DANMAKU_SETTINGS.density;
  const fontId = /^[a-f0-9]{16,24}$/i.test(String(raw.font_id || ""))
    ? String(raw.font_id).toLowerCase()
    : DEFAULT_DANMAKU_SETTINGS.font_id;
  return {
    show_scrolling: raw.show_scrolling !== false,
    show_fixed: raw.show_fixed !== false,
    show_colored: raw.show_colored !== false,
    scale_with_screen: raw.scale_with_screen !== false,
    display_area: clamp(raw.display_area, 0.25, 1, DEFAULT_DANMAKU_SETTINGS.display_area),
    density,
    opacity: clamp(raw.opacity, 0.2, 1, DEFAULT_DANMAKU_SETTINGS.opacity),
    font_scale: clamp(raw.font_scale, 0.6, 1.6, DEFAULT_DANMAKU_SETTINGS.font_scale),
    speed: clamp(raw.speed, 0.5, 2, DEFAULT_DANMAKU_SETTINGS.speed),
    font_id: fontId,
  };
}
