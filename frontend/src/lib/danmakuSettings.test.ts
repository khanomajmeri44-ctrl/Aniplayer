import { describe, expect, it } from "vitest";
import { DEFAULT_DANMAKU_SETTINGS, normalizeDanmakuSettings } from "./danmakuSettings";

describe("danmaku display settings", () => {
  it("uses safe defaults for missing settings", () => {
    expect(normalizeDanmakuSettings(null)).toEqual(DEFAULT_DANMAKU_SETTINGS);
  });

  it("clamps numeric values and rejects unknown density values", () => {
    expect(normalizeDanmakuSettings({
      display_area: 4,
      opacity: -2,
      font_scale: 8,
      speed: 0,
      density: "unknown",
    })).toMatchObject({
      display_area: 1,
      opacity: 0.2,
      font_scale: 1.6,
      speed: 0.5,
      density: "normal",
    });
  });

  it("accepts sparse density and a catalog font id", () => {
    expect(normalizeDanmakuSettings({
      density: "sparse",
      font_id: "0123456789abcdef",
    })).toMatchObject({
      density: "sparse",
      font_id: "0123456789abcdef",
    });
    expect(normalizeDanmakuSettings({ font_id: "../../server-font" }).font_id).toBe("");
  });
});
