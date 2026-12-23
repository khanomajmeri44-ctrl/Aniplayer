import { describe, expect, it } from "vitest";
import { DEFAULT_VIDEO_COLOR, composeVideoFilter, isDefaultVideoColor, normalizeVideoColor, videoColorFilterFragment } from "./videoColor";

describe("视频色彩纯逻辑", () => {
  it("夹取与非法输入回默认", () => {
    expect(normalizeVideoColor({ saturation: 999, brightness: -5, contrast: "x" })).toEqual({ saturation: 200, brightness: 0, contrast: 100 });
    expect(normalizeVideoColor(null)).toEqual(DEFAULT_VIDEO_COLOR);
  });

  it("filter 片段: 100% 为恒等(值为 1)", () => {
    expect(videoColorFilterFragment(DEFAULT_VIDEO_COLOR)).toBe("saturate(1) brightness(1) contrast(1)");
    expect(videoColorFilterFragment({ saturation: 150, brightness: 80, contrast: 120 }))
      .toBe("saturate(1.5) brightness(0.8) contrast(1.2)");
  });

  it("与手势亮度合成: 非 1 亮度前置, 默认面板不影响手势链", () => {
    expect(composeVideoFilter(0.6, DEFAULT_VIDEO_COLOR)).toBe("brightness(0.6) saturate(1) brightness(1) contrast(1)");
    expect(composeVideoFilter(1, { saturation: 150, brightness: 100, contrast: 100 })).toBe("saturate(1.5) brightness(1) contrast(1)");
    expect(composeVideoFilter(null, DEFAULT_VIDEO_COLOR)).toBe("saturate(1) brightness(1) contrast(1)");
  });

  it("默认判定", () => {
    expect(isDefaultVideoColor(DEFAULT_VIDEO_COLOR)).toBe(true);
    expect(isDefaultVideoColor({ ...DEFAULT_VIDEO_COLOR, contrast: 101 })).toBe(false);
  });
});
