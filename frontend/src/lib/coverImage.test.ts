import { describe, expect, it } from "vitest";
import type { BangumiItem } from "../types";
import { coverOf, nextImageFallback } from "./coverImage";

const HERO = "/static/monitor-hero.png";

function item(cover?: string, subject?: Record<string, unknown>): BangumiItem {
  return {
    id: 1,
    title: "fixture",
    status: "ok",
    ...(cover !== undefined ? { cover } : {}),
    ...(subject ? { bangumi_tv: { subject } } : {}),
  } as BangumiItem;
}

describe("coverOf resolution ladder", () => {
  it("prefers the backend-proxied cover over the raw Bangumi images", () => {
    const row = item("/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcover%2Fl%2F7c%2F53%2F282118.jpg",
      { images: { large: "https://lain.bgm.tv/pic/cover/l/7c/53/282118.jpg" } });
    expect(coverOf(row)).toContain("/api/v1/media/image?purpose=mikan");
  });

  it("walks subject images from large down, ending at subject.image and the placeholder", () => {
    expect(coverOf(item(undefined, { images: { large: "https://x/l.jpg", common: "https://x/c.jpg" } }))).toBe("https://x/l.jpg");
    expect(coverOf(item(undefined, { images: { common: "https://x/c.jpg", medium: "https://x/m.jpg" } }))).toBe("https://x/c.jpg");
    expect(coverOf(item(undefined, { images: { medium: "https://x/m.jpg" } }))).toBe("https://x/m.jpg");
    expect(coverOf(item(undefined, { image: "https://x/i.jpg" }))).toBe("https://x/i.jpg");
  });

  it("ends at the bundled placeholder when nothing else exists", () => {
    expect(coverOf(item())).toBe(HERO);
    expect(coverOf(item(undefined, {}))).toBe(HERO);
    expect(coverOf(item(undefined, { images: {} }))).toBe(HERO);
    // 空串 cover 视同缺失, 不能把空 src 交给 <img>。
    expect(coverOf(item(""))).toBe(HERO);
  });
});

describe("nextImageFallback error ladder", () => {
  it("retries a broken remote thumb with the item cover", () => {
    expect(nextImageFallback("https://lain.bgm.tv/pic/cover/l/7c/53/282118.jpg", "/api/v1/media/image?purpose=mikan&url=x", HERO))
      .toBe("/api/v1/media/image?purpose=mikan&url=x");
  });

  it("goes straight to the placeholder when the item cover itself is broken", () => {
    expect(nextImageFallback("/api/v1/media/image?purpose=mikan&url=x", "/api/v1/media/image?purpose=mikan&url=x", HERO)).toBe(HERO);
  });

  it("stops after the placeholder also fails instead of retrying forever", () => {
    // 占位图再失败必须返回 null 终态: 重新赋同一个 src 会再次触发 onError,
    // 形成无限网络重试循环(占位图 404 时整页卡片狂刷请求)。
    expect(nextImageFallback(`https://host${HERO}`, `https://host${HERO}`, HERO)).toBeNull();
    expect(nextImageFallback(`https://host${HERO}`, "", HERO)).toBeNull();
  });
});
