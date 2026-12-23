// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, expect, it, vi } from "vitest";
import DetailPage from "./DetailPage";
import type { User } from "../types";

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

const MAGNET = "magnet:?xt=urn:btih:abc123&dn=test";
const catalogItem = {
  id: 7, title: "测试番剧", library_key: "test-key", group_name: "组A",
  summary: { landed_count: 1, expected_count: 2 },
  bangumi_tv: { aired_count: 2, expected_count: 2 },
  fansub_distribution: [],
  episode_statuses: [
    { episode: 1, status: "complete", playable: true, torrent_links: [{ magnet: MAGNET }], qb_tasks: [] },
    { episode: 2, status: "missing", playable: false, qb_tasks: [] },
  ],
  special_episode_statuses: [],
};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let writeText: ReturnType<typeof vi.fn>;

const interact = (action: () => void) => act(async () => { action(); await Promise.resolve(); });
const flush = async () => {
  for (let round = 0; round < 8; round += 1) {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 15)); });
  }
};
const menuButton = (text: string) => {
  const item = [...document.querySelectorAll<HTMLButtonElement>(".episode-context-menu button")].find((entry) => entry.textContent?.includes(text));
  if (!item) throw new Error(`missing menu item: ${text}`);
  return item;
};
const rightClickCard = async (index: number) => {
  const card = document.querySelectorAll(".episode-media-card")[index];
  expect(card).toBeTruthy();
  await interact(() => card.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 60, clientY: 60 })));
};
const admin = { id: "u1", role: "user", is_admin: true, permissions: ["download.replace", "upload.submit", "subscription.duplicate"] } as unknown as User;

const renderPage = async (user: User = admin) => {
  await interact(() => root.render(createElement(QueryClientProvider, { client },
    createElement(MemoryRouter, { initialEntries: ["/library/7"] },
      createElement(Routes, null, createElement(Route, { path: "/library/:id", element: createElement(DetailPage, { user, preferences: {}, onPreferences: () => undefined }) }))))));
  await flush();
};

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(globalThis.navigator, "clipboard", { value: { writeText }, configurable: true });
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.startsWith("/api/v1/catalog")) return Promise.resolve(json({ ok: true, items: [catalogItem] }));
    if (url.startsWith("/api/v1/library/7/episodes")) return Promise.resolve(json({ ok: true, items: [
      { episode: 1, status: "complete", name: "第1集", playable: true, file: 0 },
      { episode: 2, status: "missing", name: "第2集", playable: false, file: 0 },
    ] }));
    if (url.startsWith("/api/v1/watch-progress")) return Promise.resolve(json({ ok: true, items: {} }));
    if (url.startsWith("/api/settings")) return Promise.resolve(json({ ok: true }));
    if (url.startsWith("/api/replacement/options")) return Promise.resolve(json({ ok: true, groups: [{ id: 1, name: "组B" }], default_filters: [] }));
    if (url === "/api/replacement/download") return Promise.resolve(json({ ok: true, submitted: [{ episode: 1, group_name: "组B", title: "t" }] }));
    return Promise.resolve(json({ ok: true }));
  });
});

const cleanup = async () => { await interact(() => root.unmount()); host.remove(); };

it("右键已落盘剧集弹出六项菜单; 详细信息打开剧集弹窗", async () => {
  try {
    await renderPage();
    await rightClickCard(0);
    const labels = [...document.querySelectorAll(".episode-context-menu button b")].map((node) => node.textContent);
    expect(labels).toEqual(["详细信息", "追加源", "云端替换源", "本地替换源", "复制播放链接", "复制磁链"]);
    await interact(() => menuButton("详细信息").click());
    await flush();
    expect(document.querySelector(".episode-context-menu")).toBeNull();
    expect(document.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("第 1 集");
  } finally { await cleanup(); }
});

it("剧集卡和弹窗共用实时进度，100% 仍待确认时不会导航到播放器", async () => {
  let stage = "downloading";
  let advancingRatio = 0.4;
  const version = { ...catalogItem, episode_statuses: [
    { episode: 2, status: "downloading", status_code: "queued", status_text: "排队中", playable: false, progress: 0, qb_tasks: [], download_card: { group: "旧组", downloading: true, forecast: null } },
  ] };
  const fallback = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string | URL) => {
    const url = String(input);
    if (url.startsWith("/api/v1/catalog")) return Promise.resolve(json({ ok: true, items: [version] }));
    if (url.startsWith("/api/v1/library/7/episode-downloads")) {
      const ratio = stage === "missing" ? 0 : stage === "downloading" ? advancingRatio : 1;
      return Promise.resolve(json({ ok: true, episodes: { "tv:2": {
        status: stage === "awaiting_media" ? "complete" : stage === "moving" ? "downloading" : stage,
        fansub_group: stage === "downloading" ? "新字幕组" : "",
        speed_available: stage !== "moving",
        playable: stage === "complete", stage: stage === "missing" ? "" : stage, source: "live",
        progress: { ratio, percent: Math.round(ratio * 1000) / 10, total_size: 100, completed_size: ratio * 100, download_speed: 2048 },
        qb_tasks: stage === "missing" ? [] : [
          { name: "EP02 无修版.mkv", state: stage === "moving" ? "moving" : "uploading", progress: ratio },
          { name: "EP02 TV版.mkv", state: "queuedDL", progress: 0 },
        ],
      } } }));
    }
    return fallback(input);
  });
  try {
    await renderPage();
    expect(document.querySelector(".episode-download-badge")?.textContent).toBe("下载 40%");
    advancingRatio = 0.9999;
    await act(async () => { await client.invalidateQueries({ queryKey: ["episode-download", 7] }); });
    await flush();
    expect(document.querySelector(".episode-download-badge")?.textContent).toBe("下载 99%");
    const card = document.querySelector<HTMLButtonElement>(".episode-media-card");
    expect(card?.hasAttribute("data-middle-href")).toBe(false);
    await rightClickCard(0);
    expect(menuButton("复制播放链接").disabled).toBe(true);
    await interact(() => menuButton("详细信息").click());
    await flush();
    const dialog = document.querySelector('[role="dialog"]');
    expect(dialog?.querySelector(".fansub-head")?.textContent).toBe("新字幕组下载中");
    expect(dialog?.textContent).toContain("2.0 KB/s");
    expect(dialog?.textContent).toContain("99.9%");
    expect(dialog?.textContent).not.toContain("100.0%");
    stage = "awaiting_media";
    await act(async () => { await client.invalidateQueries({ queryKey: ["episode-download", 7] }); });
    await flush();
    expect(document.querySelector(".episode-download-badge")?.textContent).toContain("等待确认可播放文件");
    expect(document.querySelector(".episode-source-badge")?.textContent).toBe("已下载1个源");
    expect(card?.hasAttribute("data-middle-href")).toBe(false);
    expect(dialog?.textContent).toContain("100.0%");
    expect(dialog?.querySelector(".fansub-head")).toBeNull();
    expect(dialog?.textContent).toContain("等待媒体库确认");
    expect(dialog?.textContent).not.toContain("通常一分钟");
    stage = "moving";
    await act(async () => { await client.invalidateQueries({ queryKey: ["episode-download", 7] }); });
    await flush();
    expect(document.querySelector(".episode-download-badge")?.textContent).toBe("正在整理文件 · 100%");
    expect(document.querySelector(".episode-source-badge")?.textContent).toBe("正在整理文件");
    expect(dialog?.querySelector(".episode-download-metrics span:nth-child(2) b")?.textContent).toBe("—");
    expect(dialog?.querySelector(".episode-source-row")?.textContent).toContain("正在整理文件 · 100%");
    stage = "missing";
    await act(async () => { await client.invalidateQueries({ queryKey: ["episode-download", 7] }); });
    await flush();
    expect(document.querySelector(".episode-download-badge")).toBeNull();
    expect(dialog?.querySelector(".episode-state-badge")?.textContent).toBe("缺失");
    stage = "complete";
    await act(async () => { await client.invalidateQueries({ queryKey: ["episode-download", 7] }); });
    await flush();
    expect(card?.getAttribute("data-middle-href")).toContain("episode=2");
    expect(dialog?.querySelector("button.primary")?.textContent).toBe("播放");
  } finally { await cleanup(); }
});

it("云端替换源/本地替换源/追加源分别打开对应弹窗", async () => {
  try {
    await renderPage();
    await rightClickCard(0);
    await interact(() => menuButton("云端替换源").click());
    await flush();
    expect(document.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("云端换源 · 第 1 集");
    await interact(() => root.unmount());
    root = createRoot(host);
    await renderPage();
    await rightClickCard(0);
    await interact(() => menuButton("本地替换源").click());
    await flush();
    expect(document.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("本地换源 · 第 1 集");
    await interact(() => root.unmount());
    root = createRoot(host);
    await renderPage();
    await rightClickCard(0);
    await interact(() => menuButton("追加源").click());
    await flush();
    expect(document.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("追加源 · 第 1 集");
  } finally { await cleanup(); }
});

it("复制播放链接与复制磁链写入剪贴板并给出提示", async () => {
  try {
    await renderPage();
    await rightClickCard(0);
    await interact(() => menuButton("复制播放链接").click());
    await flush();
    expect(writeText).toHaveBeenCalledWith(new URL("/watch?bangumi_id=7&episode=1&file=0&autoplay=1", window.location.origin).href);
    expect(document.querySelector(".episode-copy-toast")?.textContent).toContain("播放链接已复制");
    await rightClickCard(0);
    await interact(() => menuButton("复制磁链").click());
    await flush();
    expect(writeText).toHaveBeenCalledWith(MAGNET);
    expect(document.querySelector(".episode-copy-toast")?.textContent).toContain("磁力链接已复制");
  } finally { await cleanup(); }
});

it("缺失集右键: 复制播放链接禁用, 复制磁链无来源时禁用", async () => {
  try {
    await renderPage();
    await rightClickCard(1);
    expect(menuButton("复制播放链接").disabled).toBe(true);
    expect(menuButton("复制磁链").disabled).toBe(true);
    expect(menuButton("详细信息").disabled).toBe(false);
  } finally { await cleanup(); }
});

it("访客右键不弹菜单", async () => {
  try {
    await renderPage({ id: "g1", role: "guest", is_admin: false, permissions: [] } as unknown as User);
    await rightClickCard(0);
    expect(document.querySelector(".episode-context-menu")).toBeNull();
  } finally { await cleanup(); }
});

it("第 0 集和多集合并文件各占一张卡，待归季文件单独切换", async () => {
  const original = globalThis.fetch;
  const rows = [
    { episode: 0 }, { episode: 1, episode_end: 3 }, { episode: 25, outside_season: true },
  ].map((r) => ({ ...r, status: "complete", playable: true, file: 0, qb_tasks: [] }));
  vi.stubGlobal("fetch", (input: string | URL) => {
    if (String(input).startsWith("/api/v1/catalog")) return Promise.resolve(json({ ok: true, items: [{ ...catalogItem, episode_statuses: rows }] }));
    if (String(input).startsWith("/api/v1/library/7/episodes")) return Promise.resolve(json({ ok: true, items: rows }));
    return original(input);
  });
  try {
    await renderPage();
    const cards = () => [...host.querySelectorAll(".episode-media-card")];
    expect(cards()).toHaveLength(2);
    expect(cards()[0].getAttribute("data-middle-href")).toContain("episode=0&");
    expect(cards()[1].textContent).toContain("第 1–3 集");
    expect(cards()[1].getAttribute("data-middle-href")).toContain("episode=1&");
    const tab = host.querySelector<HTMLButtonElement>('[aria-label="集号范围"] button:last-child');
    await interact(() => tab!.click());
    expect(cards()).toHaveLength(1);
    expect(cards()[0].getAttribute("data-middle-href")).toContain("episode=25&");
  } finally { await cleanup(); }
});
