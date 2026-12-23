// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from "vitest";
import { BUILT_IN_FONT_IDS, UI_FONTS, fontOptions, customFontOption, ensureUiFontFace, isKnownUiFontId, resetUiFontFacesForTests, uiFontPreviewStack } from "./uiFonts";

const licensedFonts = fontOptions(new Set([
  "/static/fonts/msyh.ttc", "/static/fonts/Deng.ttf",
  ...["dengxian", "yahei", "childfun", "xiaolai", "yozai"].map((id) => `/static/fonts/ui/previews/${id}.woff2`),
]));

describe("ui font registry", () => {
  it("ships the requested default font set", () => {
    expect(UI_FONTS.map((font) => font.id)).toEqual([
      "default", "dengxian", "rounded", "yahei", "fangsong", "childfun", "xiaolai", "yozai",
    ]);
    // 三个开源字体随站分发。
    for (const id of ["childfun", "xiaolai", "yozai"]) {
      expect(UI_FONTS.find((font) => font.id === id)?.src?.startsWith("/static/fonts/ui/")).toBe(true);
    }
  });

  it("keeps system stacks without requesting absent webfonts or previews", () => {
    const local = fontOptions(new Set(["/static/fonts/ui/ChildFunSans.ttf"]));
    for (const font of local) {
      expect(font.previewSrc).toBeUndefined();
      if (font.id !== "childfun") expect(font.src).toBeUndefined();
    }
    expect(local.find((font) => font.id === "yahei")?.stack).toContain("Microsoft YaHei");
    expect(local.find((font) => font.id === "childfun")?.src).toBe("/static/fonts/ui/ChildFunSans.ttf");
    const full = fontOptions(new Set(["/static/fonts/Deng.ttf", "/static/fonts/ui/previews/yahei.woff2"]));
    expect(full.find((font) => font.id === "dengxian")?.src).toBe("/static/fonts/Deng.ttf");
    expect(full.find((font) => font.id === "yahei")?.src).toBeUndefined();
    expect(full.find((font) => font.id === "yahei")?.previewSrc).toBe("/static/fonts/ui/previews/yahei.woff2");
  });

  it("ships preview subsets so system fonts preview without local install", () => {
    for (const id of ["dengxian", "yahei", "childfun", "xiaolai", "yozai"]) {
      expect(licensedFonts.find((font) => font.id === id)?.previewSrc?.startsWith("/static/fonts/ui/previews/")).toBe(true);
    }
    // 等线附带全量 webfont(选中等线在无此系统字体的机器上也能生效)。
    expect(licensedFonts.find((font) => font.id === "dengxian")?.src).toBe("/static/fonts/Deng.ttf");
    const deng = licensedFonts.find((font) => font.id === "dengxian")!;
    expect(uiFontPreviewStack(deng).startsWith('"UIFont-Preview-dengxian"')).toBe(true);
    expect(uiFontPreviewStack(UI_FONTS[0])).toBe(UI_FONTS[0].stack);
  });

  it("maps uploaded entries to options and validates ids", () => {
    const option = customFontOption({ id: "My_Font", family: "UIFont-My_Font", name: "My_Font", format: "ttf", url: "/static/fonts/ui/My_Font.ttf" });
    expect(option.stack.startsWith('"UIFont-My_Font"')).toBe(true);
    expect(option.format).toBe("truetype");
    expect(isKnownUiFontId("yozai")).toBe(true);
    expect(isKnownUiFontId("nope")).toBe(false);
    expect(isKnownUiFontId("My_Font", [{ id: "My_Font", family: "UIFont-My_Font", name: "My_Font", format: "ttf", url: "/x" }])).toBe(true);
    expect(BUILT_IN_FONT_IDS.size).toBe(UI_FONTS.length);
  });

  it("wires the bundled yahei collection so it applies without a local install", () => {
    // 回归：微软雅黑此前只有本地字体栈，macOS 等无此系统字体的设备上选中后
    // 整站不变（预览 woff2 却正常，看起来像「部分字体无法应用」）。
    const yahei = licensedFonts.find((font) => font.id === "yahei")!;
    expect(yahei.src).toBe("/static/fonts/msyh.ttc");
    expect(yahei.format).toBe("collection");
    expect(yahei.localName).toBe("Microsoft YaHei");
  });

  it("injects local()-first @font-face for entries with a local name", () => {
    const yahei = licensedFonts.find((font) => font.id === "yahei")!;
    ensureUiFontFace(yahei);
    const injected = document.getElementById("ui-font-faces")?.textContent || "";
    expect(injected).toContain('font-family: "Microsoft YaHei"');
    // 本地优先：已装用户零下载，未装用户回落随站 TTC（实测 Chromium 可加载）。
    expect(injected).toContain('local("Microsoft YaHei")');
    expect(injected).toContain('url("/static/fonts/msyh.ttc") format("collection")');
  });

  it("injects url-only @font-face for webfont-only entries", () => {
    const childfun = UI_FONTS.find((font) => font.id === "childfun")!;
    ensureUiFontFace(childfun);
    const injected = document.getElementById("ui-font-faces")?.textContent || "";
    expect(injected).toContain('font-family: "UIFont-ChildFunSans"');
    expect(injected).not.toContain("local(");
    expect(injected).toContain('url("/static/fonts/ui/ChildFunSans.ttf") format("truetype")');
  });

  beforeEach(() => {
    resetUiFontFacesForTests();
    document.getElementById("ui-font-faces")?.remove();
  });
});
