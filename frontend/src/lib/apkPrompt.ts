/** 安卓手机浏览器「每日首次访问提示下载 App」的判定与频控。
 * WebView(安卓 App 内置浏览器)UA 带 wv) 标记, 视为已有客户端不弹。 */

export function isAndroidBrowserUA(ua: string): boolean {
  if (!/\bAndroid\b/i.test(ua)) return false;
  if (/\bwv\b/i.test(ua)) return false;
  return true;
}

export function promptDayKey(date: Date): string {
  return [`aniplayer-apk-prompt`, date.getFullYear(), date.getMonth() + 1, date.getDate()].join(":");
}

export function hasPromptedToday(store: Storage | null, now: Date = new Date()): boolean {
  if (!store) return true; // 存储不可用(隐私模式): 不弹, 避免每次访问都打扰。
  try {
    return store.getItem(promptDayKey(now)) === "1";
  } catch {
    return true;
  }
}

export function markPromptedToday(store: Storage | null, now: Date = new Date()): void {
  if (!store) return;
  try {
    store.setItem(promptDayKey(now), "1");
  } catch {
    // 忽略: 无存储时该用户每次访问都会被询问, 可接受。
  }
}
