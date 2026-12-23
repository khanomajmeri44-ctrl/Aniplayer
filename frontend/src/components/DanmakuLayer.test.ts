import { describe, expect, it } from "vitest";
import { DEFAULT_DANMAKU_FONT_STACK } from "../lib/danmakuFont";
import { toEngineComments } from "./DanmakuLayer";

describe("danmaku timeline adapter", () => {
  it("converts absolute times to a non-zero HLS source timeline", () => {
    const result = toEngineComments([
      { cid: 1, time: 90, mode: "rtl", color: "#ffffff", text: "before" },
      { cid: 2, time: 125.5, mode: "top", color: "#12abef", text: "after" },
    ], 120);
    expect(result).toHaveLength(1);
    expect(result[0]).toMatchObject({ text: "after", mode: "top", time: 5.5, style: { color: "#12abef" } });
  });

  it("keeps the complete timeline for direct playback", () => {
    const result = toEngineComments([{ cid: 3, time: 4, mode: "bottom", color: "#000000", text: "hello" }], 0);
    expect(result[0]).toMatchObject({ time: 4, mode: "bottom", text: "hello" });
    expect(result[0].style.fontFamily).toBe(DEFAULT_DANMAKU_FONT_STACK);
  });

  it("filters comment types and applies display sizing", () => {
    const result = toEngineComments(
      [
        { cid: 5, time: 8, mode: "rtl", color: "#ffffff", text: "scrolling" },
        { cid: 6, time: 8, mode: "top", color: "#ffffff", text: "fixed" },
        { cid: 7, time: 8, mode: "bottom", color: "#ff0000", text: "colored" },
      ],
      0,
      { show_scrolling: false, show_fixed: true, show_colored: false, font_scale: 1.25, scale_with_screen: false },
    );
    expect(result.map((item) => item.text)).toEqual(["fixed"]);
    expect(result[0].style.fontSize).toBe("30px");
  });

  it("supports sparse density and a selected catalog font", () => {
    const comments = Array.from({ length: 10 }, (_, index) => ({
      cid: 100 + index,
      time: 8.1,
      mode: "rtl" as const,
      color: "#ffffff",
      text: `item-${index}`,
    }));
    const result = toEngineComments(
      comments,
      0,
      { density: "sparse", font_id: "0123456789abcdef" },
      {
        id: "0123456789abcdef",
        family: "Example Font",
        name: "Example.ttf",
        format: "ttf",
        source: "uploaded",
        url: "/static/fonts/Example.ttf",
      },
    );
    expect(result).toHaveLength(6);
    expect(result[0].style.fontFamily).toContain("ABDanmaku-0123456789abcdef");
    expect(result[0].style.fontFamily).toContain(DEFAULT_DANMAKU_FONT_STACK);
  });
});
