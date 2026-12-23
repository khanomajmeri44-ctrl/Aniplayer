// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import WatchPage from "./WatchPage";
import type { CatalogPayload, Preferences, ProductionStaffPayload, VoiceCastPayload } from "../types";
import { writeLocalCache } from "../lib/localCache";
import { PlayerMetrics, playerMetrics } from "../lib/playerMetrics";

const catalog: CatalogPayload = { ok: true, items: [{
  id: 77, title: "真实作品", raw_title: "Original title", cover: "/cover.jpg",
  status: "ok", episode_statuses: [], group_name: "字幕组",
  bangumi_tv: { subject: { id: 77, summary: "作品简介", rating: { score: 8 } } },
}] };
const cast: VoiceCastPayload = { ok: true, state: "ready", subject_id: 77,
  items: [{ id: 2, name: "声优甲", avatar: "/actor.jpg", roles: [{ id: 3, name: "角色甲", avatar: "/role.jpg" }] }] };
const staff: ProductionStaffPayload = { ok: true, state: "ready", subject_id: 77,
  items: [{ id: 4, name: "导演甲", avatar: "/staff.jpg", credits: [{ relation: "导演" }] }] };
const progress = { ok: true, items: { "77:1:0": { bangumi_id: 77, episode: 1, file: 0, position: 60, duration: 1200, updated_at: 100 } } };
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
let holdPageRequests: boolean;
let failPeople: boolean;
let warmingPeople: boolean;
let holdHistory: boolean;
const requests: Array<{ path: string; signal?: AbortSignal | null }> = [];
const response = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  localStorage.clear();
  holdPageRequests = false;
  failPeople = false;
  warmingPeople = false;
  holdHistory = false;
  requests.length = 0;
  vi.spyOn(navigator, "sendBeacon").mockReturnValue(true);
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const path = String(input);
    requests.push({ path, signal: init?.signal });
    // Transport is controlled; all actual page/query/rendering code stays real.
    if (path.includes("/video/meta") || holdPageRequests || (holdHistory && path === "/api/v1/watch-progress")) return new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    });
    if (path.endsWith("/cast")) return Promise.resolve(failPeople ? response({ error: "cast unavailable" }, 503) : response(warmingPeople ? { ...cast, state: "warming", items: [] } : cast));
    if (path.endsWith("/staff")) return Promise.resolve(failPeople ? response({ error: "staff unavailable" }, 503) : response(warmingPeople ? { ...staff, state: "warming", items: [] } : staff));
    if (path.endsWith("/episodes")) return Promise.resolve(response({ ok: true, cover: "/cover.jpg", installment_label: "正片", series_entries: [], items: [
      { episode: 1, file: 0, name: "第一集", status: "complete", playable: true },
      { episode: 2, file: 0, name: "第二集", status: "complete", playable: true },
    ] }));
    if (path === "/api/v1/catalog") return Promise.resolve(response(catalog));
    if (path === "/api/v1/watch-progress") return Promise.resolve(response(progress));
    if (path.startsWith("/api/v1/danmaku?")) return Promise.resolve(response({
      ok: true, state: "ready", count: 1, episode_id: 9, comments: [{ cid: 1, time: 1, mode: "rtl", color: "#fff", text: "真实弹幕" }],
    }));
    if (path.includes("/watch-progress/item")) return Promise.resolve(response({ ok: true, item: progress.items["77:1:0"] }));
    return Promise.resolve(response({ ok: true, items: [], subtitles: [], preferences: {}, item: null }));
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

async function mount(userId = "account-a", preferences: Preferences = {}) {
  await act(async () => {
    root.render(createElement(QueryClientProvider, { client },
      createElement(MemoryRouter, { initialEntries: ["/watch?bangumi_id=77&episode=1&file=0"] },
        createElement(WatchPage, { user: { id: userId, username: "test", role: "user", enabled: true, is_admin: false, permissions: ["monitor.view"] }, preferences, onPreferences: () => undefined }))));
    await Promise.resolve();
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(30); });
}

afterEach(async () => {
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear();
  host.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("shows episode choices and people while video metadata is still pending", async () => {
  await mount();
  expect(host.querySelector(".watch-episode-grid")?.textContent).toContain("2");
  expect(host.querySelector(".production-staff")?.textContent).toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("声优甲");
  expect(host.querySelector(".watch-episode-grid i")?.getAttribute("style")).toContain("5%");
  expect(host.querySelector("video")?.getAttribute("src")).toBeNull();
});

it("does not report a decoded paused preview as the actual playback first frame", async () => {
  let rendered!: VideoFrameRequestCallback;
  Object.defineProperty(HTMLVideoElement.prototype, "requestVideoFrameCallback", { configurable: true, value: (callback: VideoFrameRequestCallback) => { rendered = callback; return 1; } });
  try {
    window.__aniplayerMetrics = new PlayerMetrics();
    await mount();
    const video = host.querySelector("video")!;
    expect(video.paused).toBe(true);
    await act(async () => { rendered(100, { mediaTime: 0 } as VideoFrameCallbackMetadata); await Promise.resolve(); });
    expect(playerMetrics().firstFrameMs()).toBeNull();
  } finally { Reflect.deleteProperty(HTMLVideoElement.prototype, "requestVideoFrameCallback"); }
});

it("counts actual resumed frames and requires a complete thirty-second observed run", async () => {
  let rendered!: VideoFrameRequestCallback;
  Object.defineProperty(HTMLVideoElement.prototype, "requestVideoFrameCallback", { configurable: true, value: (callback: VideoFrameRequestCallback) => { rendered = callback; return 1; } });
  try {
    window.__aniplayerMetrics = new PlayerMetrics();
    await mount();
    const video = host.querySelector("video")!;
    Object.defineProperty(video, "paused", { configurable: true, value: false });
    const emit = async (mediaTime: number) => { await act(async () => { rendered(performance.now(), { mediaTime } as VideoFrameCallbackMetadata); await Promise.resolve(); }); };
    await emit(120);
    expect(playerMetrics().firstFrameMs()).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(40); });
    await emit(120.04);
    expect(playerMetrics().firstFrameMs()).toBe(70);
    expect(playerMetrics().summary().continuousPlaybackMs).toBeNull();
    for (let i = 1; i <= 29; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      await emit(120.04 + i);
    }
    expect(playerMetrics().summary().continuousPlaybackMs).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    await emit(150.04);
    expect(playerMetrics().summary().continuousPlaybackMs).not.toBeNull();
    // A changed autoplay/room query can restart startup on the same video.
    // Its frame observer stays mounted but the new session needs new proof.
    playerMetrics().beginSession("/watch?bangumi_id=77&episode=1&autoplay=1");
    await emit(150.04);
    for (let i = 1; i <= 30; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      await emit(150.04 + i);
    }
    expect(playerMetrics().summary().continuousPlaybackMs).not.toBeNull();
  } finally { Reflect.deleteProperty(HTMLVideoElement.prototype, "requestVideoFrameCallback"); }
});

it("renders cached title, synopsis and eager images independently of media preparation", async () => {
  client.setQueryData(["catalog", "account-a"], catalog);
  await mount();
  expect(host.querySelector(".watch-header strong")?.textContent).toBe("真实作品");
  expect(host.querySelector(".watch-meta h1")?.textContent).toBe("真实作品");
  expect(host.querySelector(".watch-synopsis")?.textContent).toContain("作品简介");
  expect(host.querySelector(".watch-meta-cover")?.getAttribute("src")).toBe("/cover.jpg");
  const images = Array.from(host.querySelectorAll(".watch-meta img, .watch-side img"));
  expect(images.length).toBeGreaterThanOrEqual(4);
  expect(images.every(image => image.getAttribute("loading") !== "lazy")).toBe(true);
});

it("keeps independent content usable when both people requests fail", async () => {
  failPeople = true;
  await mount();
  expect(host.querySelector(".watch-episode-grid")?.textContent).toContain("2");
  expect(host.querySelector(".watch-meta h1")?.textContent).toBe("真实作品");
  expect(host.querySelector(".production-staff")?.textContent).toContain("重试");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("重试");
});

it("reopens saved episode and people data before a slow network responds", async () => {
  await mount();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear();
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  root = createRoot(host);
  holdPageRequests = true;
  await mount();
  expect(host.querySelector(".watch-episode-grid")?.textContent).toContain("2");
  expect(host.querySelector(".production-staff")?.textContent).toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("声优甲");
});

it("cancels page transports on exit without waiting for the startup fallback", async () => {
  holdPageRequests = true;
  await mount();
  const pageReads = requests.filter(r => /\/library\/77\/(cast|staff|episodes)$/.test(r.path));
  expect(pageReads.length).toBe(3);
  await act(async () => { root.unmount(); await Promise.resolve(); });
  expect(pageReads.every(r => r.signal?.aborted)).toBe(true);
  root = createRoot(host);
});

it("reveals newly warmed people without waiting for video or user retry", async () => {
  warmingPeople = true;
  await mount();
  warmingPeople = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
  expect(host.querySelector(".production-staff")?.textContent).toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("声优甲");
});

it("keeps saved people visible if their background refresh fails", async () => {
  await mount();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear();
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  root = createRoot(host);
  vi.setSystemTime(Date.now() + 2 * 24 * 60 * 60_000);
  failPeople = true;
  await mount();
  expect(host.querySelector(".production-staff")?.textContent).toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("声优甲");
});

it("keeps saved people visible while the server warms refreshed metadata", async () => {
  await mount();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear();
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  root = createRoot(host);
  vi.setSystemTime(Date.now() + 2 * 24 * 60 * 60_000);
  warmingPeople = true;
  await mount();
  expect(host.querySelector(".production-staff")?.textContent).toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).toContain("声优甲");
  expect(host.querySelector('[data-page-region="cast"]')?.getAttribute("data-load-state")).toBe("loading");
});

it("does not restore another account's saved episode or people data", async () => {
  await mount();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  client.clear();
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  root = createRoot(host);
  holdPageRequests = true;
  await mount("account-b");
  expect(host.querySelector(".production-staff")?.textContent).not.toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).not.toContain("声优甲");
  expect(host.querySelector(".watch-episode-grid")?.textContent).toBe("");
});

it("isolates another account even when the existing QueryClient is retained", async () => {
  await mount();
  await act(async () => { root.unmount(); await Promise.resolve(); });
  root = createRoot(host);
  holdPageRequests = true;
  await mount("account-b");
  expect(host.querySelector(".production-staff")?.textContent).not.toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).not.toContain("声优甲");
  expect(host.querySelector(".watch-episode-grid")?.textContent).toBe("");
});

it("ignores incompatible stored nested people and episode rows", async () => {
  writeLocalCache("watch-page-cast", "account-a:77", { ...cast, items: [{ ...cast.items[0], roles: [null] }] });
  writeLocalCache("watch-page-staff", "account-a:77", { ...staff, items: [{ ...staff.items[0], credits: [null] }] });
  writeLocalCache("watch-page-episodes", "account-a:77", { ok: true, items: [{ episode: 1, name: "不完整缓存" }] });
  holdPageRequests = true;
  await mount();
  expect(host.querySelector(".watch-episode-grid")?.textContent).toBe("");
  expect(host.querySelector(".production-staff")?.textContent).not.toContain("导演甲");
  expect(host.querySelector('[aria-label="本作声优"]')?.textContent).not.toContain("声优甲");
});

it("reports content and images separately instead of counting unresolved images as complete", async () => {
  await mount();
  const page = host.querySelector<HTMLElement>(".watch-page")!;
  expect(page.dataset.pageContentReadyMs).toBeDefined();
  expect(page.dataset.pageCompleteMs).toBeUndefined();
  const images = Array.from(host.querySelectorAll<HTMLImageElement>(".watch-meta img, .watch-side img"));
  images.forEach(image => Object.defineProperties(image, {
    complete: { configurable: true, value: true },
    naturalWidth: { configurable: true, value: 100 },
  }));
  await act(async () => {
    images.forEach(image => image.dispatchEvent(new Event("load")));
    await vi.advanceTimersByTimeAsync(40);
  });
  expect(page.dataset.pageCompleteMs).toBeDefined();
});

it("does not count episode progress as loaded while its actual history is pending", async () => {
  holdHistory = true;
  await mount();
  expect(host.querySelector(".watch-episode-grid")?.textContent).toContain("2");
  expect(host.querySelector<HTMLElement>(".watch-page")?.dataset.pageContentReadyMs).toBeUndefined();
});

it("rechecks replacement images before reporting the second frame as complete", async () => {
  let frameId = 0;
  const frames = new Map<number, FrameRequestCallback>();
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(callback => {
    frames.set(++frameId, callback);
    return frameId;
  });
  vi.spyOn(window, "cancelAnimationFrame").mockImplementation(id => { frames.delete(id); });
  const drawFrame = async () => act(async () => {
    const callbacks = [...frames.values()];
    frames.clear();
    callbacks.forEach(callback => callback(performance.now()));
    await Promise.resolve();
  });
  await mount();
  const page = host.querySelector<HTMLElement>(".watch-page")!;
  const images = Array.from(host.querySelectorAll<HTMLImageElement>(".watch-meta img, .watch-side img"));
  images.forEach(image => Object.defineProperties(image, {
    complete: { configurable: true, value: true },
    naturalWidth: { configurable: true, value: 100 },
  }));
  act(() => { images.forEach(image => image.dispatchEvent(new Event("load"))); });
  await drawFrame();
  expect(page.dataset.pageImagesReadyMs).toBeDefined();
  expect(page.dataset.pageCompleteMs).toBeUndefined();
  const replacement = images[0].cloneNode() as HTMLImageElement;
  Object.defineProperties(replacement, {
    complete: { configurable: true, value: false },
    naturalWidth: { configurable: true, value: 0 },
  });
  images[0].replaceWith(replacement);
  await drawFrame();
  expect(page.dataset.pageCompleteMs).toBeUndefined();
  Object.defineProperties(replacement, {
    complete: { configurable: true, value: true },
    naturalWidth: { configurable: true, value: 100 },
  });
  act(() => { replacement.dispatchEvent(new Event("load")); });
  await drawFrame();
  await drawFrame();
  expect(page.dataset.pageCompleteMs).toBeDefined();
});

it("prepares danmaku alongside page information while video metadata is pending", async () => {
  await mount();
  expect(host.querySelector(".danmaku-layer")?.classList.contains("enabled")).toBe(true);
  expect(requests.some(request => request.path.startsWith("/api/v1/danmaku?") && request.path.includes("episode=1"))).toBe(true);
});

it("applies a disabled danmaku preference without waiting for video metadata", async () => {
  await mount();
  await mount("account-a", { danmaku_enabled: false });
  expect(host.querySelector(".danmaku-layer")?.classList.contains("enabled")).toBe(false);
  expect(requests.find(request => request.path.startsWith("/api/v1/danmaku?"))?.signal?.aborted).toBe(true);
});

it("keeps an extracting subtitle outside native media readiness until its VTT body is complete", async () => {
  const originalFetch = globalThis.fetch;
  let complete!: (value: Response) => void;
  const pending = new Promise<Response>(resolve => { complete = resolve; });
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:prepared-subtitle");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const path = String(input);
    if (path.includes("/video/meta")) return Promise.resolve(response({ ok: true, title: "真实作品", episode: 1,
      duration: 1200, file: { index: 0, height: 1080, compatibility_required: false }, files: [] }));
    if (path.startsWith("/api/subtitles?")) return Promise.resolve(response({ ok: true,
      subtitles: [{ id: "stream-2", name: "简体中文", language: "简体中文", render_mode: "track", usable: true, related: true }] }));
    if (path.startsWith("/api/subtitles/vtt?")) return pending;
    return originalFetch(input, init);
  });
  await mount();
  const video = host.querySelector("video")!;
  expect(video.getAttribute("src")).toContain("/api/video");
  expect(video.querySelector("track")).toBeNull();
  await act(async () => {
    complete(new Response("WEBVTT\n\n00:00.000 --> 00:10.000\n完整字幕\n", { headers: { "Content-Type": "text/vtt" } }));
    await Promise.resolve();
  });
  expect(video.querySelector("track")?.getAttribute("src")).toBe("blob:prepared-subtitle");
  expect(video.getAttribute("src")).toContain("/api/video");
});

it("does not restart media when automatic subtitle fallback selects a burn-capable subtitle", async () => {
  const originalFetch = globalThis.fetch;
  let failFirst!: (response: Response) => void;
  const first = new Promise<Response>(resolve => { failFirst = resolve; });
  const starts: unknown[] = [];
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:fallback-subtitle");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const path = String(input);
    if (path.includes('/transcode/start')) starts.push(init?.body);
    if (path.includes("/video/meta")) return Promise.resolve(response({ ok: true, title: "真实作品", episode: 1,
      duration: 1200, file: { index: 0, height: 1080, compatibility_required: false }, files: [] }));
    if (path.startsWith("/api/subtitles?")) return Promise.resolve(response({ ok: true, subtitles: [
      { id: "stream-2", language: "简体中文", render_mode: "track", usable: true, related: true },
      { id: "stream-4", language: "Japanese", render_mode: "burn", usable: true, related: true },
    ] }));
    if (path.startsWith("/api/subtitles/vtt?")) return path.includes('subtitle=stream-2') ? first
      : Promise.resolve(new Response("WEBVTT\n\n00:00.000 --> 00:10.000\nFallback cue\n", { headers: { "Content-Type": "text/vtt" } }));
    return originalFetch(input, init);
  });
  await mount();
  const video = host.querySelector("video")!;
  const source = video.getAttribute('src');
  const pause = vi.spyOn(video, 'pause');
  await act(async () => { failFirst(response({ error: 'subtitle extraction deadline' }, 500)); await Promise.resolve(); });
  expect(starts).toEqual([]);
  expect(pause).not.toHaveBeenCalled();
  expect(video.getAttribute('src')).toBe(source);
  expect(video.querySelector('track')?.getAttribute('src')).toBe('blob:fallback-subtitle');
});
