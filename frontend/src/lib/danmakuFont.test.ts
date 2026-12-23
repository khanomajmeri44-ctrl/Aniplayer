import { describe, expect, it } from "vitest";
import {
  DEFAULT_DANMAKU_FONT_STACK,
  customDanmakuFontFamily,
  danmakuFontFamily,
  resolveDanmakuFontChoices,
} from "./danmakuFont";

describe("danmaku font catalog", () => {
  it("exposes all uploaded and system fonts with uploaded first and friendly labels", () => {
    const fonts = [
      { id: "sys-yahei", family: "msyh", name: "msyh.ttc", format: "ttc", source: "system" as const },
      { id: "sys-deng", family: "Deng", name: "Deng.ttf", format: "ttf", source: "system" as const },
      { id: "up-shs", family: "思源黑体 CN Medium", name: "思源黑体 CN Medium.otf", format: "otf", source: "uploaded" as const },
      { id: "sys-noto", family: "Noto Sans CJK SC", name: "NotoSansCJK.otf", format: "otf", source: "system" as const },
      { id: "up-shs", family: "Duplicate", name: "Duplicate.otf", format: "otf", source: "uploaded" as const },
    ];

    const choices = resolveDanmakuFontChoices(fonts);
    expect(choices.map((item) => [item.id, item.label, item.source])).toEqual([
      ["up-shs", "思源黑体 CN Medium", "uploaded"],
      ["sys-deng", "等线", "system"],
      ["sys-yahei", "微软雅黑", "system"],
      ["sys-noto", "Noto Sans CJK SC", "system"],
    ]);
    expect(choices[2].searchText).toContain("msyh");
    expect(choices[2].searchText).toContain("微软雅黑");
  });

  it("builds safe font-family stacks with default fallback", () => {
    expect(customDanmakuFontFamily(undefined)).toBeNull();
    expect(danmakuFontFamily(undefined)).toBe(DEFAULT_DANMAKU_FONT_STACK);
    expect(danmakuFontFamily({ id: "0123456789abcdef" })).toBe(
      `"ABDanmaku-0123456789abcdef", ${DEFAULT_DANMAKU_FONT_STACK}`,
    );
  });
});
