import { describe, expect, it } from "vitest";
import { hasPromptedToday, isAndroidBrowserUA, markPromptedToday, promptDayKey } from "./apkPrompt";

const CHROME_ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36";
const APP_WEBVIEW = "Mozilla/5.0 (Linux; Android 14; Pixel 8; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0.0.0 Mobile Safari/537.36";
const DESKTOP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";

describe("apk prompt gating", () => {
  it("prompts only real Android browsers, not desktop or the app WebView", () => {
    expect(isAndroidBrowserUA(CHROME_ANDROID)).toBe(true);
    expect(isAndroidBrowserUA(APP_WEBVIEW)).toBe(false);
    expect(isAndroidBrowserUA(DESKTOP)).toBe(false);
  });

  it("asks once per day via the storage marker", () => {
    const memory = new Map<string, string>();
    const storage: Storage = {
      get length() { return memory.size; },
      clear: () => memory.clear(),
      getItem: (key) => memory.get(key) ?? null,
      key: (index) => [...memory.keys()][index] ?? null,
      removeItem: (key) => memory.delete(key),
      setItem: (key, value) => void memory.set(key, value),
    };
    const now = new Date(2026, 8, 29, 23, 30);
    expect(hasPromptedToday(storage, now)).toBe(false);
    markPromptedToday(storage, now);
    expect(hasPromptedToday(storage, now)).toBe(true);
    // 第二天重新询问。
    expect(hasPromptedToday(storage, new Date(2026, 8, 30, 8, 0))).toBe(false);
    // 无存储(隐私模式): 永不弹, 但标记函数不抛错。
    expect(hasPromptedToday(null, now)).toBe(true);
    expect(() => markPromptedToday(null, now)).not.toThrow();
    expect(promptDayKey(now)).toContain("aniplayer-apk-prompt");
  });
});
