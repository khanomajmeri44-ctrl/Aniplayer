// @vitest-environment happy-dom
// 全量覆盖批（2026-12-16）渲染回归：抽查跨域组件在四语切换下的实时重渲染。
// 轻组件直渲（不拉数据），覆盖 watch/detail 两域的键化接线与 zh-Hans 逐字节不变量。
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { loadAppCatalog } from "./catalogs";
import { DEFAULT_LOCALE, UI_LOCALES, i18nStore, tNow } from "./index";
import { WatchPlaybackError } from "../pages/watch/WatchPlaybackError";
import { TorrentFileChoice, type TorrentManifest } from "../pages/TorrentFileChoice";
import { timelineKindLabel } from "../components/TimelineSongMarkers";
import type { PlaybackFailure } from "../pages/watch/playbackFailure";

let root: Root;
let host: HTMLDivElement;

function render(element: React.ReactElement): void {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => { root.render(element); });
}

beforeAll(async () => { await Promise.all(UI_LOCALES.map(loadAppCatalog)); });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
});

afterEach(() => {
  act(() => { root?.unmount(); });
  host?.remove();
  i18nStore.setLocale(DEFAULT_LOCALE, { persist: false });
  vi.unstubAllGlobals();
});

const SOURCE_FAILURE: PlaybackFailure = "片源不可用";

const MANIFESTS: TorrentManifest[] = [
  { episode: 1, token: "t1", unavailable: false, files: [{ path: "[Group] Show - 01 [1080p].mkv", size: 1024 * 1024 }, { path: "[Group] Show - 01 [720p].mkv", size: 512 * 1024 }] },
  { episode: 2, token: "t2", unavailable: false, files: [{ path: "[Group] Show - 02 [1080p].mkv", size: 1024 * 1024 }, { path: "[Group] Show - 02 [720p].mkv", size: 512 * 1024 }] },
  { episode: 3, token: "t3", unavailable: true, files: [] },
];

describe("全量覆盖批四语渲染回归", () => {
  it("播放错误面板：切语即时重渲染，zh-Hans 值与原文案逐字节一致", () => {
    render(createElement(WatchPlaybackError, {
      error: SOURCE_FAILURE, online: true, guest: false, onSource: () => {}, onRetry: () => {},
    }));
    expect(host.textContent).toContain("切换播放来源");
    expect(host.textContent).toContain("从当前进度重试");
    act(() => { i18nStore.setLocale("en"); });
    expect(host.textContent).toContain("Switch source");
    expect(host.textContent).toContain("Retry from current position");
    act(() => { i18nStore.setLocale("ja"); });
    expect(host.textContent).toContain("再生ソースを切り替え");
    act(() => { i18nStore.setLocale("zh-Hant"); });
    expect(host.textContent).toContain("切換播放來源");
  });

  it("种子文件选择：混合表达式文案键化后逐字节保持，切语生效", () => {
    render(createElement(TorrentFileChoice, {
      manifests: MANIFESTS, selected: [], showEpisode: (ep: number) => `第 ${ep} 集`, choose: () => {},
    }));
    expect(host.textContent).toContain("先为 第 1 集选择版本。其余集会预选同版本，未匹配的集请手动选择。");
    expect(host.textContent).toContain("第 1 集下载哪个视频文件？");
    expect(host.textContent).toContain("第 3 集暂时无法读取种子文件列表。继续提交会按种子默认设置下载这些集。");
    act(() => { i18nStore.setLocale("en"); });
    expect(host.textContent).toContain("Which video file should be downloaded for 第 1 集?");
  });

  it("时间线段落标签：渲染期按当前语言解析（tNow 路径）", () => {
    expect(timelineKindLabel("lyric")).toBe("剧中曲");
    expect(timelineKindLabel("op")).toBe("OP");
    i18nStore.setLocale("en");
    expect(timelineKindLabel("lyric")).toBe("Insert song");
    i18nStore.setLocale("ja");
    expect(timelineKindLabel("lyric")).toBe("劇中曲");
  });

  it("网络错误文案走目录键（api.error.network）", () => {
    i18nStore.setLocale("en");
    expect(tNow("api.error.network", { reason: "Failed to fetch" })).toBe("Could not reach the server (Failed to fetch). Check your network and try again.");
  });
});
