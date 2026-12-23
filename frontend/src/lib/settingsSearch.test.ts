import { describe, expect, it } from "vitest";
import { tNow } from "../i18n";
import { searchSettings, SETTINGS_SEARCH_ENTRIES, SETTINGS_TAB_LABELS } from "./settingsSearch";

const anchors = () => SETTINGS_SEARCH_ENTRIES.map((entry) => entry.anchor);
// title/hint/tab 标签已 i18n 键化：断言前经 tNow 解析（测试默认 zh-Hans，值与键化前逐字节一致）。
const titles = (query: string, tabs?: Parameters<typeof searchSettings>[1]) => searchSettings(query, tabs).map((entry) => tNow(entry.title));

describe("settings search index", () => {
  it("keeps every entry addressable and labelled", () => {
    expect(new Set(anchors()).size).toBe(anchors().length);
    expect(SETTINGS_SEARCH_ENTRIES.every((entry) => entry.anchor && entry.title && entry.hint && entry.keywords.length > 0)).toBe(true);
    expect(Object.keys(SETTINGS_TAB_LABELS)).toHaveLength(11);
  });

  it("keeps media scan/scrape maintenance under the media tab", () => {
    expect(tNow(SETTINGS_TAB_LABELS.media)).toBe("媒体");
    expect(titles("刮削")).toContain("扫描与刮削");
    expect(titles("扫描")[0]).toBe("扫描与刮削");
    expect(SETTINGS_SEARCH_ENTRIES.find((entry) => entry.anchor === "media-roots")?.tab).toBe("media");
    expect(SETTINGS_SEARCH_ENTRIES.find((entry) => entry.anchor === "media-maintenance")?.tab).toBe("media");
  });

  it("finds merged subtitle settings by name and aliases", () => {
    expect(titles("字幕字体")).toContain("字幕字体与字体库");
    expect(titles("自动字幕")).toContain("AI 自动字幕");
    expect(titles("asr")[0]).toBe("AI 自动字幕");
    expect(titles("字体 上传")).toContain("字幕字体与字体库");
  });

  it("matches English aliases and multi-token queries", () => {
    expect(titles("qb")[0]).toBe("qBittorrent 下载器连接");
    expect(titles("smtp")[0]).toBe("服务端邮箱 SMTP");
    expect(titles("openlist")).toContain("OpenList 与夸克网盘");
    expect(titles("tmdb token")).toContain("TMDB 元数据");
  });

  it("omits obsolete settings from the search index", () => {
    expect(titles("来源顺序", ["metadata"])).toEqual([]);
    expect(titles("username", ["danmaku"])).toEqual([]);
  });

  it("finds Beta settings without exposing administrator-only controls", () => {
    const adminResults = searchSettings("beta", undefined, true).map((entry) => entry.anchor);
    expect(adminResults).toEqual(expect.arrayContaining([
      "personal-language", "ai-frame-identify", "ai-file-approval", "ai-download-delete-approval",
      "subtitles-elevenlabs", "subtitles-hardsub", "services-hardware", "services-proxy-subscription",
      "services-pikpak", "push-xiaomi", "push-oppo", "push-vivo",
    ]));
    expect(adminResults).not.toContain("subtitles-aisubs");
    expect(searchSettings("测试版", ["services"]).map((entry) => entry.anchor)).toEqual(["services-pikpak"]);
    expect(searchSettings("备份", ["services"])).toEqual([]);
  });

  it("respects the allowed tab set", () => {
    expect(titles("字幕", ["profile"])).toEqual([]);
    expect(titles("字幕", ["subtitles"]).every((title) => title.includes("字幕"))).toBe(true);
    expect(titles("邀请码", ["profile", "personal"])).toEqual([]);
    expect(searchSettings("用户", ["profile", "personal"]).every((entry) => entry.tab === "profile" || entry.tab === "personal")).toBe(true);
  });

  it("returns nothing for empty or unrelated queries", () => {
    expect(searchSettings("   ")).toEqual([]);
    expect(searchSettings("绝对不存在的设置项")).toEqual([]);
  });

  it("lets only administrators find the GPU device selection and CPU fallback entry", () => {
    expect(searchSettings("GPU", ["services"])).toEqual([]);
    const results = searchSettings("GPU", ["services"], true);
    expect(results.map((entry) => ({ tab: entry.tab, anchor: entry.anchor }))).toEqual([{ tab: "services", anchor: "services-hardware" }]);
    expect(searchSettings("硬件 解码", ["services"], true)[0]?.anchor).toBe("services-hardware");
  });

  it("ranks strong title matches first and still returns related entries", () => {
    expect(titles("字幕字体")[0]).toBe("字幕字体与字体库");
    const mail = titles("邮箱");
    expect(mail[0]).toBe("服务端邮箱 SMTP");
    expect(mail).toContain("邮箱绑定");
  });
});

it("searches the viewer's own style, login and administrator tools with their actual access rules", () => {
  expect(searchSettings("字幕样式", ["personal"])[0]?.anchor).toBe("personal-subtitle-style");
  expect(searchSettings("二维码", ["profile"])[0]?.anchor).toBe("profile-qr");
  expect(searchSettings("MCP", ["ai"])).toEqual([]);
  expect(searchSettings("MCP", ["ai"], true)[0]?.anchor).toBe("ai-mcp");
  expect(searchSettings("识曲", ["personal"])).toEqual([]);
  expect(searchSettings("识曲", ["personal"], false, true)[0]?.anchor).toBe("personal-song-badge");
});

it.each([
  ["自动补全缺失集数", "services-downloads"],
  ["单用户并行任务上限", "subtitles-aisubs-advanced"],
  ["慢速判定时间", "services-qbqueue"],
  ["简洁片库卡片", "personal-theme"],
  ["自动滚动下载", "services-pikpak"],
  ["目录布局", "media-roots"],
])("resolves the actual field label %s even when its group title is different", (text, expectedAnchor) => {
  expect(searchSettings(text)[0]?.anchor).toBe(expectedAnchor);
});
