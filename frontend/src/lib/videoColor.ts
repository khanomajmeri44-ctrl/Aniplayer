// 视频色彩调整 (2026-11-04 右键菜单): 纯逻辑——设置形状、夹取、CSS filter
// 合成与按账号持久化。DOM 应用留在 WatchPage 接线处。

export type VideoColorSettings = {
  /** 0–200, 100 = 不调整。 */
  saturation: number;
  brightness: number;
  contrast: number;
};

export const DEFAULT_VIDEO_COLOR: VideoColorSettings = { saturation: 100, brightness: 100, contrast: 100 };

const clampPercent = (value: unknown): number => {
  const num = Number(value);
  if (!Number.isFinite(num)) return 100;
  return Math.max(0, Math.min(200, Math.round(num)));
};

export function normalizeVideoColor(raw: unknown): VideoColorSettings {
  const source = raw && typeof raw === "object" ? raw as Record<string, unknown> : {};
  return {
    saturation: clampPercent(source.saturation),
    brightness: clampPercent(source.brightness),
    contrast: clampPercent(source.contrast),
  };
}

export function isDefaultVideoColor(settings: VideoColorSettings): boolean {
  return settings.saturation === 100 && settings.brightness === 100 && settings.contrast === 100;
}

/** 面板 filter 片段(100 → 恒等项也保留, 形状稳定便于 diff/测试)。 */
export function videoColorFilterFragment(settings: VideoColorSettings): string {
  return `saturate(${settings.saturation / 100}) brightness(${settings.brightness / 100}) contrast(${settings.contrast / 100})`;
}

/** 与移动端手势亮度(0–1 系数)合成为最终 video.style.filter。 */
export function composeVideoFilter(gestureBrightness: number | null | undefined, settings: VideoColorSettings): string {
  const parts: string[] = [];
  const brightness = Number(gestureBrightness ?? 1);
  if (Number.isFinite(brightness) && brightness !== 1) parts.push(`brightness(${brightness})`);
  parts.push(videoColorFilterFragment(settings));
  return parts.join(" ");
}

const colorStorageKey = (accountId: string) => `ab-player-color:${accountId}`;

export function loadVideoColor(accountId: string): VideoColorSettings {
  if (typeof localStorage === "undefined" || !accountId) return { ...DEFAULT_VIDEO_COLOR };
  try {
    return normalizeVideoColor(JSON.parse(localStorage.getItem(colorStorageKey(accountId)) || "null"));
  } catch {
    return { ...DEFAULT_VIDEO_COLOR };
  }
}

export function saveVideoColor(accountId: string, settings: VideoColorSettings): void {
  if (typeof localStorage === "undefined" || !accountId) return;
  try {
    localStorage.setItem(colorStorageKey(accountId), JSON.stringify(settings));
  } catch {
    // 隐私模式/配额: 静默放弃持久化, 本会话内仍生效。
  }
}
