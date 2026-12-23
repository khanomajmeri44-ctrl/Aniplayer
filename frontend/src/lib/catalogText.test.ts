import { afterEach, describe, expect, it } from "vitest";
import type { EpisodeState } from "../types";
import { DEFAULT_LOCALE, i18nStore, tNow } from "../i18n";
import {
  coarseEpisodeStatusText,
  episodeName,
  episodeStatusText,
  episodeTooltipText,
  installmentLabel,
  retryUnavailableReason,
  seriesEntryLabel,
  seriesEntryLabels,
  sourceLabel,
  stageText,
} from "./catalogText";

const t = tNow;

afterEach(() => {
  // 复位语言状态，避免用例间串扰（与 i18n/index.test.ts 同款）。
  i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
});

describe("catalogText 状态渲染（B2 目录码）", () => {
  it("细粒度码优先，旧后端回退中文 status_text，再回退粗粒度键与原值", () => {
    expect(episodeStatusText({ status: "complete", status_code: "fetching_metadata", status_text: "获取元数据" }, t)).toBe("获取元数据");
    i18nStore.setLocale("en", { persist: false });
    expect(episodeStatusText({ status: "downloading", status_code: "waiting_seeds", status_text: "等待种子" }, t)).toBe("Waiting for seeds");
    expect(episodeStatusText({ status: "missing", status_text: "缺失" }, t)).toBe("缺失");
    expect(episodeStatusText({ status: "ok" as unknown as EpisodeState }, t)).toBe("On disk");
    expect(coarseEpisodeStatusText("partial", t)).toBe("Partially on disk");
    expect(episodeStatusText({ status: "weird-state" as unknown as EpisodeState }, t)).toBe("weird-state");
  });

  it("stage 中立码渲染，未知/空返回 null（旧后端回退 stage_label 由调用方处理）", () => {
    expect(stageText("complete", t)).toBe("可播放");
    expect(stageText("error", t)).toBe("qB 任务异常");
    i18nStore.setLocale("ja", { persist: false });
    expect(stageText("metadata", t)).toBe("トレントのメタデータを取得しています");
    expect(stageText("", t)).toBeNull();
    expect(stageText("weird", t)).toBeNull();
  });
});

describe("catalogText tooltip/原因渲染", () => {
  const row = {
    episode: 2,
    display_episode: 3,
    status: "missing" as const,
    status_code: "missing",
    tooltip: "第 3 集\n状态: 缺失\n本地目录和 qB 均未发现这一集",
    tooltip_lines: [{ key: "catalog.tooltip.notFoundAnywhere" }],
  };

  it("前两行由行内字段渲染，其余按键渲染并随语言切换", () => {
    expect(episodeTooltipText(row, t)).toBe("第 3 集\n状态: 缺失\n本地目录和 qB 均未发现这一集");
    i18nStore.setLocale("ja", { persist: false });
    const rendered = episodeTooltipText(row, t);
    expect(rendered).toContain("第 3 話");
    expect(rendered).toContain("状態: 欠落");
    expect(rendered).toContain("ローカルディレクトリにも qB にもこの話は見つかりませんでした");
  });

  it("带参数的行插值；未知键整段回退中文 tooltip；旧后端无 tooltip_lines 回退原文", () => {
    const withParams = {
      ...row,
      tooltip: "第 3 集\n状态: 缺失\nmissingFiles: 2 个任务",
      tooltip_lines: [{ key: "catalog.tooltip.missingFiles", params: { count: 2 } }],
    };
    expect(episodeTooltipText(withParams, t)).toContain("missingFiles: 2 个任务");
    i18nStore.setLocale("en", { persist: false });
    expect(episodeTooltipText(withParams, t)).toContain("missingFiles: 2 tasks");
    const unknownKey = {
      ...row,
      tooltip_lines: [{ key: "catalog.tooltip.fromTheFuture" }],
    };
    expect(episodeTooltipText(unknownKey, t)).toBe(row.tooltip);
    const legacy = { ...row, tooltip_lines: undefined };
    expect(episodeTooltipText(legacy, t)).toBe(row.tooltip);
  });

  it("重下不可用原因按码渲染，旧后端回退中文原文", () => {
    i18nStore.setLocale("zh-Hant", { persist: false });
    expect(retryUnavailableReason({ retry_unavailable_reason: "这一集已完成，不需要重新下载", retry_unavailable_reason_code: "already_complete" }, t)).toBe("這一集已完成，不需要重新下載");
    expect(retryUnavailableReason({ retry_unavailable_reason: "当前来源缺少可提交到 qB 的链接" }, t)).toBe("当前来源缺少可提交到 qB 的链接");
  });
});

describe("catalogText 篇章/集名/来源标签", () => {
  it("installmentLabel: tv 带弧段 / tv 季号 / 泛称 kind", () => {
    expect(installmentLabel("tv", 2, "夺还篇", t)).toBe("第 2 季 夺还篇");
    expect(installmentLabel("tv", 3, "", t)).toBe("第 3 季");
    expect(installmentLabel("movie", undefined, "", t)).toBe("剧场版");
    i18nStore.setLocale("en", { persist: false });
    expect(installmentLabel("tv", 3, "", t)).toBe("Season 3");
    expect(installmentLabel("recap", 1, "", t)).toBe("Recap");
  });

  it("seriesEntryLabels: 同 kind+season 重复时追加条目标题消歧(通用规则)", () => {
    const entries = [
      { id: 1000000289, title: "天降之物", season: 1, kind: "tv" as const, arc: "", label: "第 1 季", landed_count: 14, expected_count: 14 },
      { id: 1000000290, title: "天降之物f", season: 1, kind: "tv" as const, arc: "", label: "第 1 季", landed_count: 12, expected_count: 12 },
      { id: 1000000292, title: "天降之物 计时的悲伤女神", season: 1, kind: "movie" as const, arc: "", label: "剧场版", landed_count: 1, expected_count: 1 },
      { id: 1000000291, title: "天降之物Final 永远的我的鸟笼", season: 1, kind: "movie" as const, arc: "", label: "剧场版", landed_count: 1, expected_count: 1 },
    ];
    const labels = seriesEntryLabels(entries, t);
    expect(labels[0]).toBe("第 1 季 · 天降之物");
    expect(labels[1]).toBe("第 1 季 · 天降之物f");
    expect(labels[2]).toContain("剧场版 · ");
    expect(labels[3]).toContain("剧场版 · ");
    // 无重复时保持原标签
    const single = seriesEntryLabels([entries[0]], t);
    expect(single[0]).toBe("第 1 季");
  });
  it("seriesEntryLabel: 携带 arc 字段(新后端)按码渲染，旧行回退 label 原样", () => {
    expect(seriesEntryLabel({ kind: "tv", season: 2, arc: "夺还篇", label: "第 2 季 夺还篇" }, t)).toBe("第 2 季 夺还篇");
    i18nStore.setLocale("en", { persist: false });
    expect(seriesEntryLabel({ kind: "tv", season: 2, arc: "夺还篇", label: "第 2 季 夺还篇" }, t)).toBe("Season 2 夺还篇");
    // 旧后端行无 arc 字段: 即使有 kind/season 也按 label 原样，防丢弧段。
    expect(seriesEntryLabel({ kind: "tv", season: 2, label: "第 2 季 夺还篇" }, t)).toBe("第 2 季 夺还篇");
  });

  it("episodeName: name_fallback 兜底按语言渲染，正常名直通，空行返回空串", () => {
    expect(episodeName({ episode: 5, name: "重逢" }, t)).toBe("重逢");
    expect(episodeName({ episode: 5, display_episode: 5, name: "第 5 集", name_fallback: "tv" }, t)).toBe("第 5 集");
    expect(episodeName({ episode: 2, display_episode: 2.5, name: "SP 2.5", name_fallback: "sp" }, t)).toBe("SP 2.5");
    i18nStore.setLocale("en", { persist: false });
    expect(episodeName({ episode: 5, display_episode: 5, name: "第 5 集", name_fallback: "tv" }, t)).toBe("Episode 5");
    expect(episodeName(undefined, t)).toBe("");
  });

  it("sourceLabel/groupName: 本地媒体按码或空值兜底渲染", () => {
    expect(sourceLabel("本地媒体", "local_media", t)).toBe("本地媒体");
    expect(sourceLabel(undefined, undefined, t)).toBe("本地媒体");
    expect(sourceLabel("媒体根目录 A", null, t)).toBe("媒体根目录 A");
    i18nStore.setLocale("en", { persist: false });
    expect(sourceLabel("本地媒体", "local_media", t)).toBe("Local media");
    i18nStore.setLocale("zh-Hant", { persist: false });
    expect(sourceLabel("本地媒体", "local_media", t)).toBe("本機媒體");
  });
});
