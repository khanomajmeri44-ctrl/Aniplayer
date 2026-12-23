import { describe, expect, it } from "vitest";
import type { MikanCard } from "../types";
import { imageOf } from "./DiscoverPage";

const card = (extra: Partial<MikanCard>): MikanCard => ({ id: 1, title: "作品", ...extra });

describe("imageOf cover variants", () => {
  it("routes remote covers through the sized media-image endpoint", () => {
    const src = imageOf(card({ cover_remote: "https://lain.bgm.tv/pic/cover/large/abc.jpg" }), 384);
    expect(src).toBe(`/api/v1/media/image?purpose=mikan&url=${encodeURIComponent("https://lain.bgm.tv/pic/cover/large/abc.jpg")}&size=384`);
  });

  it("appends the size to an already-proxied cover route", () => {
    const src = imageOf(card({ cover: "/api/v1/media/image?purpose=mikan&url=x" }), 192);
    expect(src).toBe("/api/v1/media/image?purpose=mikan&url=x&size=192");
  });

  it("prefers the variant route over the oversized static original", () => {
    // mikan-cover 静态缓存是原图（单张可达数 MB）：有 remote 时不得再回到静态大图。
    const src = imageOf(card({ cover: "/static/mikan-cover/abc.jpg", cover_remote: "https://mikanani.me/images/a.webp" }), 384);
    expect(src).toContain("/api/v1/media/image?purpose=mikan&url=");
    expect(src).not.toContain("/static/mikan-cover");
  });

  it("keeps the legacy chain unsized when no remote url exists and the value is not a route", () => {
    expect(imageOf(card({ image_local: "/static/monitor-hero.png" }), 384)).toBe("/static/monitor-hero.png");
    expect(imageOf(card({}))).toBe("/static/monitor-hero.png");
  });

  it("returns the bare url without a size request", () => {
    expect(imageOf(card({ cover_remote: "https://lain.bgm.tv/pic/cover/a.jpg" }))).not.toContain("size=");
  });
});
