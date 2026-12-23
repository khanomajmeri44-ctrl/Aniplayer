// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LibraryPage from "./LibraryPage";
import type { BangumiItem, WatchProgress } from "../types";

// .35 迁移后封面裂图回归: 渲染真实 LibraryPage, 用 DOM error 事件驱动
// 真实 onError 处理器, 断言 失败封面 → 占位图 的梯子在占位图也缺失时
// 停在终态, 不重新赋同一个 src(那会触发无限网络重试循环)。

const HERO = "/static/monitor-hero.png";
const PROXIED = "/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fcover%2Fl%2F7c%2F53%2F282118.jpg";
const SUBJECT = "https://lain.bgm.tv/pic/cover/l/30/1b/543360.jpg";

function catalogItem(id: number, extra: Partial<BangumiItem>): BangumiItem {
  return { id, title: `番剧${id}`, status: "ok", episode_statuses: [], ...extra };
}

let catalogItems: BangumiItem[];
let progressItems: Record<string, WatchProgress>;

let root: Root;
let host: HTMLDivElement;
let queryClient: QueryClient;

const jsonResponse = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  catalogItems = [
    catalogItem(1, { cover: PROXIED }),
    catalogItem(2, { bangumi_tv: { subject: { images: { large: SUBJECT } } } }),
    catalogItem(3, { cover: HERO }),
  ];
  progressItems = {};
  vi.stubGlobal("fetch", (input: string) => {
    if (String(input).includes("/api/v1/watch-progress")) return Promise.resolve(jsonResponse({ ok: true, items: progressItems }));
    return Promise.resolve(jsonResponse({ ok: true, version: 1, items: catalogItems, totals: {}, errors: [] }));
  });
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  host = document.createElement("div");
  document.body.appendChild(host);
});

afterEach(() => {
  act(() => root?.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

async function renderLibrary() {
  act(() => {
    root = createRoot(host);
    root.render(createElement(MemoryRouter, { initialEntries: ["/library"] },
      createElement(QueryClientProvider, { client: queryClient },
        createElement(LibraryPage, { userId: "u1", preferences: { status_filter: "all" }, onPreferences: () => {} }))));
  });
  // react-query 的解析跨多轮微任务, 固定两次 act 不稳定, 轮询到卡片出现为止。
  await waitFor(() => (coverImgs().length === catalogItems.length ? coverImgs() : undefined));
}

async function waitFor<T>(probe: () => T | undefined, timeoutMs = 2_000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = probe();
    if (value !== undefined) return value;
    if (Date.now() > deadline) throw new Error("waitFor timeout: condition not met");
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
  }
}

function coverImgs(): HTMLImageElement[] {
  return Array.from(host.querySelectorAll<HTMLImageElement>(".anime-cover img"));
}

function dispatchError(img: HTMLImageElement) {
  act(() => { img.dispatchEvent(new Event("error")); });
}

describe("library card cover rendering and fallback", () => {
  it("renders the backend-proxied cover, then the subject image, then the placeholder", async () => {
    await renderLibrary();
    const srcs = coverImgs().map((img) => img.getAttribute("src"));
    expect(srcs).toEqual([PROXIED, SUBJECT, HERO]);
  });

  it("falls back to the placeholder once and stops there on repeated failures", async () => {
    await renderLibrary();
    const [proxied, subject] = coverImgs();
    dispatchError(proxied);
    expect(proxied.getAttribute("src")).toBe(HERO);
    const afterFirst = proxied.getAttribute("src");
    dispatchError(proxied);
    dispatchError(proxied);
    // 占位图本身缺失(404)时 src 必须保持不变: 重新赋同一个 src 会再次触发
    // onError, 没有终态守卫就是无限请求循环。
    expect(proxied.getAttribute("src")).toBe(afterFirst);

    dispatchError(subject);
    expect(subject.getAttribute("src")).toBe(HERO);
    dispatchError(subject);
    expect(subject.getAttribute("src")).toBe(HERO);
  });

  it("never reassigns the src of a card whose cover is already the placeholder", async () => {
    await renderLibrary();
    const imgs = coverImgs();
    const placeholderCard = imgs[imgs.length - 1];
    expect(placeholderCard.getAttribute("src")).toBe(HERO);
    dispatchError(placeholderCard);
    dispatchError(placeholderCard);
    expect(placeholderCard.getAttribute("src")).toBe(HERO);
  });
});

describe("resume shelf cover fallback", () => {
  it("falls back to the placeholder and stops on repeated failures", async () => {
    progressItems = { "1:2:0": { bangumi_id: 1, episode: 2, file: 0, position: 100, duration: 1400, updated_at: 10 } };
    await renderLibrary();
    const resumeImg = await waitFor(() => host.querySelector<HTMLElement>(".resume-cover img") as HTMLImageElement | undefined);
    expect(resumeImg.getAttribute("src")).toBe(PROXIED);
    dispatchError(resumeImg);
    expect(resumeImg.getAttribute("src")).toBe(HERO);
    dispatchError(resumeImg);
    expect(resumeImg.getAttribute("src")).toBe(HERO);
  });
});
