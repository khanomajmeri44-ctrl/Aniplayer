export const PLAYER_SEEK_STEP = 3;
export const PLAYER_VOLUME_STEP = 0.05;
export const PLAYER_HOLD_RATE = 2.5;
export const PLAYER_HOLD_DELAY = 450;
// 原生 MP4 直连源的长按快进用「周期跳秒」代替 playbackRate: 2.5 倍速会把
// 出网需求抬到 2.5× 码率, 缓冲排空后必然进入「正在缓冲」(生产截图 2026-11-02)。
// 跳秒模式每个 tick 向前跳固定秒数并丢弃尾部请求, 带宽需求回到 ~1×。
export const PLAYER_HOLD_TICK_MS = 500;
export const PLAYER_HOLD_SKIP_SECONDS = 1.25;

export function isNativeMediaSource(video: HTMLMediaElement): boolean {
  const src = video.currentSrc || video.src || "";
  return src !== "" && !src.startsWith("blob:") && !src.startsWith("mediastream:");
}

export function shortcutSeekTarget(current: number, duration: number, delta: number): number {
  const safeCurrent = Number.isFinite(current) ? current : 0;
  const safeDuration = Number.isFinite(duration) && duration > 0 ? duration : Number.POSITIVE_INFINITY;
  return Math.min(safeDuration, Math.max(0, safeCurrent + delta));
}

export function queuedShortcutSeekTarget(
  pending: number | null,
  current: number,
  duration: number,
  delta: number,
): number {
  return shortcutSeekTarget(pending !== null && Number.isFinite(pending) ? pending : current, duration, delta);
}

export function shortcutVolume(current: number, delta: number): number {
  const safeCurrent = Number.isFinite(current) ? current : 0;
  return Math.min(1, Math.max(0, Math.round((safeCurrent + delta) * 100) / 100));
}

export function isShortcutInput(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  // button 不排除：点击播放器按钮后焦点留在按钮上，空格会触发浏览器原生
  // 「激活焦点按钮」（反复全屏）而不是暂停；播放器惯例是快捷键压过按钮
  // （键盘用户用 Enter 仍可激活按钮，未受影响）。
  return target.isContentEditable || Boolean(target.closest("input, textarea, select, [contenteditable='true']"));
}
