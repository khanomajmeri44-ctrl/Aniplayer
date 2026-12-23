import { describe, expect, it, vi } from "vitest";

vi.mock("pinyin-pro", () => { throw new Error("chunk unavailable"); });

import { loadPinyinConverter, pinyinLoadAllowed, recordPinyinLoadFailure, resetPinyinCacheForTests } from "./titleSearch";

describe("pinyin chunk failure cooldown", () => {
  it("stops retrying a failed dynamic import for the cooldown window", async () => {
    resetPinyinCacheForTests();
    expect(pinyinLoadAllowed()).toBe(true);
    await expect(loadPinyinConverter()).resolves.toBeNull();
    expect(pinyinLoadAllowed()).toBe(false);
    resetPinyinCacheForTests();
    expect(pinyinLoadAllowed()).toBe(true);
  });

  it("allows a retry after thirty seconds", () => {
    resetPinyinCacheForTests();
    recordPinyinLoadFailure(1_000);
    expect(pinyinLoadAllowed(30_999)).toBe(false);
    expect(pinyinLoadAllowed(31_000)).toBe(true);
  });
});
