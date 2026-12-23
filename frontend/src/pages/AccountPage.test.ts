import { describe, expect, it } from "vitest";
import { compactSettings, pikpakOffloadStatusLabel, settingsFormDirty } from "./AccountPage";

describe("settings payload", () => {
  it("does not send the font catalog or retired subtitle font_family when saving subtitle credentials", () => {
    const payload = compactSettings("subtitles", {
      opensubtitles_enabled: true,
      opensubtitles_api_key: "secret",
      font_family: "AutoBangumi CJK",
      fonts: Array.from({ length: 5000 }, (_, index) => ({ id: index })),
    });
    expect(payload).toEqual({
      opensubtitles_enabled: true,
      opensubtitles_api_key: "secret",
    });
    expect(JSON.stringify(payload).length).toBeLessThan(1024);
  });

  it("sends per-language AI subtitle fonts without the catalog", () => {
    expect(compactSettings("aisubs", {
      enabled: true,
      font_family: "默认字体",
      fonts: { zh: "中文专用", ja: "日文专用" },
      subtitles: { fonts: Array.from({ length: 5000 }, (_, index) => ({ id: index })) },
    })).toEqual({
      enabled: true,
      font_family: "默认字体",
      fonts: { zh: "中文专用", ja: "日文专用" },
    });
  });

  it("never replays retired scheduling or qB queue policy through services save", () => {
    expect(compactSettings("services", {
      qb_url: "http://qb",
      stalled_download_scheduler_enabled: true,
      stalled_download_timeout_hours: 8,
      stalled_download_scheduler_status: { status: "yielding", managed_paused: 4 },
      queueing_enabled: false,
      dont_count_slow_torrents: true,
      slow_torrent_dl_rate_threshold: 2,
      slow_torrent_ul_rate_threshold: 3,
      slow_torrent_inactive_timer: 60,
      post_seed_transcode_enabled: false,
      post_seed_transcode_ratio: 1.4,
    })).toEqual({
      qb_url: "http://qb",
      post_seed_transcode_enabled: false,
      post_seed_transcode_ratio: 1.4,
    });
  });

  it("sends OpenList integration fields and drops derived status flags", () => {
    expect(compactSettings("services", {
      quark_openlist_base: "http://127.0.0.1:5244",
      quark_openlist_admin_username: "chief",
      quark_openlist_admin_password: "secret",
      quark_openlist_admin_password_set: true,
      quark_tv_refresh_token: "should-not-roundtrip",
    })).toEqual({
      quark_openlist_base: "http://127.0.0.1:5244",
      quark_openlist_admin_username: "chief",
      quark_openlist_admin_password: "secret",
    });
  });

  it("sends pikpak offload controls but never credentials or cached status", () => {
    expect(compactSettings("services", {
      pikpak_enabled: true,
      pikpak_rolling_enabled: false,
      pikpak_stalled_hours: 36,
      pikpak_daily_traffic_gb: 50,
      pikpak_username: "u@example.com",
      pikpak_password: "should-not-roundtrip",
      pikpak_refresh_token: "should-not-roundtrip",
      pikpak_refresh_token_set: true,
      pikpak_offload_status: { status: "active", tracked: 2 },
    })).toEqual({
      pikpak_enabled: true,
      pikpak_rolling_enabled: false,
      pikpak_stalled_hours: 36,
      pikpak_daily_traffic_gb: 50,
    });
    expect(pikpakOffloadStatusLabel("active")).toBe("自动救种中");
    expect(pikpakOffloadStatusLabel("proxy_off")).toBe("应用代理未启用，已暂停");
    expect(pikpakOffloadStatusLabel("quota_exhausted")).toBe("今日 PikPak 流量限额已用完，明天自动恢复");
  });

  it("marks the form dirty only after the first snapshot and any divergence", () => {
    const data = { ai: { enabled: true }, services: { qb_url: "http://q" } };
    const snapshot = JSON.stringify(data);
    // 首次加载前没有快照：不视为脏。
    expect(settingsFormDirty({}, "")).toBe(false);
    // 与快照一致：干净。
    expect(settingsFormDirty(data, snapshot)).toBe(false);
    // 任何字段变化：脏。
    expect(settingsFormDirty({ ...data, services: { qb_url: "http://changed" } }, snapshot)).toBe(true);
    expect(settingsFormDirty(null, snapshot)).toBe(true);
  });

  it("section-scoped dirty ignores server drift in non-saved sections", () => {
    const compact = (section: string, value: Record<string, any>) => {
      const fields: Record<string, string[]> = { ai: ["enabled"], danmaku: ["enabled", "version"] };
      const allowed = fields[section] || [];
      return Object.fromEntries(allowed.filter((key) => key in value).map((key) => [key, value[key]]));
    };
    // 服务端响应把未保存区块 (danmaku) 规范化/新增字段, form 仍是旧 GET 值——
    // 整文档比较曾产生永远消不掉的假脏 (生产截图实证)。
    const saved = JSON.stringify({ ai: { enabled: true }, danmaku: { enabled: true, version: 3, user_token: "masked" } });
    const staleForm = { ai: { enabled: true }, danmaku: { enabled: true } };
    expect(settingsFormDirty(staleForm, saved, ["ai"], compact)).toBe(false);
    // 已保存区块内的真实编辑仍然判脏。
    expect(settingsFormDirty({ ...staleForm, ai: { enabled: false } }, saved, ["ai"], compact)).toBe(true);
    // compactSettings 剥离的非保存载荷键 (废弃键/掩码差异) 不算脏。
    const savedWithLegacy = JSON.stringify({ ai: { enabled: true }, danmaku: { enabled: true, username: "legacy", user_token: "masked" } });
    expect(settingsFormDirty({ ...staleForm, danmaku: { enabled: true } }, savedWithLegacy, ["ai", "danmaku"], compact)).toBe(false);
    // 无快照仍不脏。
    expect(settingsFormDirty(staleForm, "", ["ai"], compact)).toBe(false);
  });
});
